"""Resolve a free-text area (alliance / region / constellation / systems) into
systems with planets and a gate graph, using only ESI."""
from __future__ import annotations

from collections import Counter, deque
from time import time
from typing import Dict, List, Optional, Tuple

from astracore import db
from astracore.esi import public
from astracore.esi.client import ESIClient, ESIError
from ..static_data.pi_rules import PLANET_TYPES
from . import richness

AREA_KEY = "area_v1:"


async def _alliance_tickers(esi: ESIClient, owner_ids: List[int], force: bool) -> Tuple[dict, bool]:
    index = db.kv_get("area_alliance_tickers")
    if not force and index and index["owners"] == owner_ids and time() - index["at"] < 3600:
        return index["tickers"], False

    async def alliance(aid):
        try:
            return aid, await esi.get(f"/alliances/{aid}/", ttl=3600, stale_ok=True)
        except ESIError:
            return aid, None

    alliances = await public.many(alliance(aid) for aid in owner_ids)
    incomplete = any(row is None for _, row in alliances)
    tickers = {row["ticker"].casefold(): {"id": aid, "name": row["name"]}
               for aid, row in alliances if row and row.get("ticker")}
    if not incomplete:
        db.kv_set("area_alliance_tickers", {"at": time(), "owners": owner_ids, "tickers": tickers})
    return tickers, incomplete


async def _system_ids_for(esi: ESIClient, query: str, force: bool) -> Tuple[List[int], List[str], List[dict]]:
    tokens = list(dict.fromkeys(t.strip() for t in query.split(",") if t.strip()))
    ids = await public.resolve_names(esi, tokens)
    supported = ("alliances", "regions", "constellations", "systems")
    resolved = {row["name"].casefold(): (kind, row) for kind in supported for row in ids.get(kind, [])}
    missing = [t for t in tokens if t.casefold() not in resolved]
    sov = await public.sov_systems(esi, force=force) if missing or ids.get("alliances") else {}
    incomplete = False
    if missing:
        # Only sov-holding alliances can add systems; cache their ticker index across area searches.
        tickers, incomplete = await _alliance_tickers(esi, sorted({a for a in sov.values() if a}), force)
        for token in missing:
            if token.casefold() in tickers:
                resolved[token.casefold()] = ("alliances", tickers[token.casefold()])
    matches = []
    for token in tokens:
        match = resolved.get(token.casefold())
        if match is None:
            matches.append({"input": token, "kind": "missing", "name": "", "system_ids": [],
                            **({"incomplete": True} if incomplete else {})})
            continue
        kind, row = match
        if kind == "alliances":
            systems = [sid for sid, aid in sov.items() if aid == row["id"]]
        elif kind == "regions":
            region = await public.region(esi, row["id"])
            cons = await public.many(public.constellation(esi, cid) for cid in region["constellations"])
            systems = [sid for con in cons for sid in con["systems"]]
        elif kind == "constellations":
            systems = (await public.constellation(esi, row["id"]))["systems"]
        else:
            systems = [row["id"]]
        matches.append({"input": token, "kind": kind, "name": row["name"], "system_ids": sorted(set(systems))})
    found = [(f"not found: {m['input']}" if m["kind"] == "missing" else
              f"{m['kind'].rstrip('s')} {m['name']} ({len(m['system_ids'])} systems)") for m in matches]
    return sorted({sid for match in matches for sid in match["system_ids"]}), found, matches


async def resolve(esi: ESIClient, query: str, force: bool = False) -> dict:
    system_ids, found, matches = await _system_ids_for(esi, query, force)
    systems_raw = await public.many(public.system(esi, s) for s in system_ids)
    planet_ids = [p["planet_id"] for s in systems_raw for p in s.get("planets", [])]
    planets_raw = await public.many(public.planet(esi, p) for p in planet_ids)
    planet_by_id = {p["planet_id"]: p for p in planets_raw}
    gate_ids = [g for s in systems_raw for g in s.get("stargates", [])]
    gates_raw = await public.many(public.stargate(esi, g) for g in gate_ids)
    con_ids = {s["constellation_id"] for s in systems_raw}
    cons = await public.many(public.constellation(esi, c) for c in con_ids)
    con_region = {c["constellation_id"]: c["region_id"] for c in cons}
    sov = await public.sov_systems(esi, force=force)
    owner_ids = {sov[s] for s in system_ids if sov.get(s)}
    con_names = await public.ids_to_names(
        esi, set(con_ids) | set(con_region.values()) | owner_ids) if con_ids else {}

    in_area = set(system_ids)
    neighbours: Dict[int, set] = {s: set() for s in system_ids}
    outside_names: Dict[int, set] = {s: set() for s in system_ids}
    for g in gates_raw:
        a, b = g["system_id"], g["destination"]["system_id"]
        if a in in_area and b in in_area:
            neighbours[a].add(b)
            neighbours[b].add(a)
        elif a in in_area:
            outside_names[a].add(b)

    systems = {}
    for s in systems_raw:
        planets = []
        for p in s.get("planets", []):
            pr = planet_by_id.get(p["planet_id"])
            if not pr:
                continue
            ptype = PLANET_TYPES.get(pr["type_id"], "Unknown")
            planets.append({"planet_id": pr["planet_id"], "name": pr["name"], "type": ptype,
                            "type_id": pr["type_id"]})
        systems[str(s["system_id"])] = {
            "system_id": s["system_id"],
            "name": s["name"],
            "security": round(s.get("security_status", 0.0), 2),
            "constellation_id": s["constellation_id"],
            "constellation": con_names.get(s["constellation_id"], ""),
            "region_id": con_region.get(s["constellation_id"]),
            "region": con_names.get(con_region.get(s["constellation_id"]), ""),
            "sov_alliance_id": sov.get(s["system_id"]),
            "sov_alliance": con_names.get(sov.get(s["system_id"]), "") if sov.get(s["system_id"]) else "",
            "planets": planets,
            "neighbours": sorted(neighbours[s["system_id"]]),
            "exits": len(outside_names[s["system_id"]]),
        }
    area = {"query": query, "found": found, "matches": matches, "systems": systems}
    db.kv_set(AREA_KEY + query.lower(), area)
    return area


def cached(query: str) -> Optional[dict]:
    return db.kv_get(AREA_KEY + query.lower())


def jumps_from(area: dict, start_id: int) -> Dict[int, int]:
    dist = {start_id: 0}
    q = deque([start_id])
    systems = area["systems"]
    while q:
        cur = q.popleft()
        for n in systems[str(cur)]["neighbours"]:
            if n not in dist:
                dist[n] = dist[cur] + 1
                q.append(n)
    return dist


def system_by_name(area: dict, name: str) -> Optional[dict]:
    for s in area["systems"].values():
        if s["name"].lower() == name.strip().lower():
            return s
    return None


def system_score(sys: dict, overrides: Optional[dict] = None) -> float:
    """How good a system is for PI: richness-weighted planets + type diversity."""
    pts = 0.0
    for p in sys["planets"]:
        if p["type"] in ("Shattered", "Unknown"):
            continue
        pts += richness.richness(p["planet_id"], sys["security"], overrides)
    diversity = len({p["type"] for p in sys["planets"] if p["type"] not in ("Shattered", "Unknown")})
    return pts + 1.5 * diversity


def suggest_hub(area: dict, overrides: Optional[dict] = None, radius: int = 1) -> Optional[dict]:
    best, best_score = None, -1.0
    for s in area["systems"].values():
        dist = jumps_from(area, s["system_id"])
        score = sum(system_score(area["systems"][str(o)], overrides) / (1 + d)
                    for o, d in dist.items() if d <= radius)
        if score > best_score:
            best, best_score = s, score
    return best


def type_counts(sys: dict) -> Dict[str, int]:
    return dict(Counter(p["type"] for p in sys["planets"]))
