"""Star map and jump freighters, for pilots who haul to Jita or Amarr in a jump freighter (#427).

A jump freighter doesn't take 40 gates out of null-sec: it jumps from cyno to cyno to a low-sec system near the
trade hub and takes the last few gates in. Working that out needs three things, all loaded in the background and
kept, so a plan computes the route offline:

* the star map: every k-space system's position and security, and the stargates between them (Fuzzwork's SDE dump,
  ``mapSolarSystems`` + ``mapSolarSystemJumps``), refreshed at most once a day with HTTP validators;
* each jump freighter's jump range, isotope type and isotopes per light year: the SDE's dogma attributes, as ESI's
  type endpoint serves them (`SHIPS` holds the values they had when this was written, used until the first load);
* what those isotopes cost in Jita: the cheapest sell order at Jita 4-4, refreshed every few hours.

`route` is pure over the stored map: the fewest-minutes trip from a drop-off by cyno jumps to a system a few gates
from the hub, then the gates in. A jump freighter can't jump into or out of high-sec, Pochven or the Jove regions.
"""
from __future__ import annotations

import csv
import heapq
import io
import logging
import math
import time
from collections import deque
from typing import Dict, List, Optional, Tuple

import httpx

from astracore import db
from astracore.core.releases import user_agent
from astracore.esi import public
from astracore.esi.client import ESIClient, ESIError
from .sde_loader import FUZZWORK
from .universe import KSPACE_REGIONS, display_security

MAP_KEY = "jump_map_v1"
SHIPS_KEY = "jump_freighters_v1"
FUEL_KEY = "isotope_prices_v1"
TABLES = ("mapSolarSystems", "mapSolarSystemJumps")
CHECK_EVERY = 24 * 3600
RETRY_EVERY = 3600
FUEL_MAX_AGE = 6 * 3600
MIN_SYSTEMS = 5000               # a k-space list shorter than this is a broken download
LY_M = 9_460_730_472_580_800     # metres in a light year, as EVE measures jump range
# No cyno can be lit (and no jump drive used) in high-sec, Pochven or the Jove regions.
NO_JUMP_REGIONS = frozenset({10000070, 10000004, 10000017, 10000019})
HIGHSEC = 0.5                    # displayed security from which a system counts as high-sec
GATE_LEG_MAX = 15                # gates searched from the hub for the system the last jump lands in

# Jump freighters by hull: jump range (light years, before skills), the isotope they burn and how many per light year
# (before skills), from the SDE's dogma attributes 867 / 866 / 868, and the Jump Freighters skill's fuel bonus per
# level (1312, percent). These are the values when this was written; `ships()` returns the loaded ones.
SHIPS: Dict[str, dict] = {
    "Anshar": {"type_id": 28848, "range_ly": 5.0, "fuel_type_id": 17887, "fuel_per_ly": 9400.0, "fuel_bonus": -10.0},
    "Ark": {"type_id": 28850, "range_ly": 5.0, "fuel_type_id": 16274, "fuel_per_ly": 8800.0, "fuel_bonus": -10.0},
    "Nomad": {"type_id": 28846, "range_ly": 5.0, "fuel_type_id": 17889, "fuel_per_ly": 8200.0, "fuel_bonus": -10.0},
    "Rhea": {"type_id": 28844, "range_ly": 5.0, "fuel_type_id": 17888, "fuel_per_ly": 10000.0, "fuel_bonus": -10.0},
}
FUELS = {16274: "Helium Isotopes", 17887: "Oxygen Isotopes", 17888: "Nitrogen Isotopes", 17889: "Hydrogen Isotopes"}
ATTR_RANGE, ATTR_FUEL_TYPE, ATTR_FUEL_PER_LY, ATTR_FUEL_BONUS = 867, 866, 868, 1312
JITA_REGION, JITA_STATION = 10000002, 60003760
log = logging.getLogger("astracore")
_memo: Optional[dict] = None


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=60, headers={"User-Agent": user_agent()})


# ---- the star map -----------------------------------------------------------------------------------------

def build(systems_csv: str, jumps_csv: str) -> dict:
    """``{"systems": [[id, name, x, y, z, security, region_id], ...], "gates": [[a, b], ...]}`` for k-space,
    positions in light years (rounded to 0.001 LY) and the security EVE displays."""
    systems, ids = [], set()
    for row in csv.DictReader(io.StringIO(systems_csv.lstrip("﻿"))):
        rid = int(row["regionID"])
        if rid not in KSPACE_REGIONS:
            continue
        sid = int(row["solarSystemID"])
        ids.add(sid)
        systems.append([sid, row["solarSystemName"], *(round(float(row[k]) / LY_M, 3) for k in "xyz"),
                        display_security(float(row["security"])), rid])
    if len(systems) < MIN_SYSTEMS:
        raise ValueError("star map is too short")
    gates = set()
    for row in csv.DictReader(io.StringIO(jumps_csv.lstrip("﻿"))):
        a, b = int(row["fromSolarSystemID"]), int(row["toSolarSystemID"])
        if a in ids and b in ids and a != b:
            gates.add((min(a, b), max(a, b)))
    if not gates:
        raise ValueError("stargate list is empty")
    return {"systems": systems, "gates": sorted(list(g) for g in gates)}


def _index(raw: dict) -> dict:
    by_id = {s[0]: s for s in raw.get("systems") or []}
    adj: Dict[int, List[int]] = {}
    for a, b in raw.get("gates") or []:
        adj.setdefault(a, []).append(b)
        adj.setdefault(b, []).append(a)
    return {"by_id": by_id, "by_name": {s[1].casefold(): s[0] for s in by_id.values()}, "adj": adj, "grids": {},
            "routes": {}}


def loaded(raw: Optional[dict] = None) -> Optional[dict]:
    """The indexed star map (None until it is loaded). `raw` = a map from `build`, for tests."""
    global _memo
    if raw is not None:
        return _index(raw)
    if _memo is None:
        try:
            stored = db.kv_get(MAP_KEY) or {}
        except Exception:   # no database (pure calculations in tests): no map
            stored = {}
        if not stored.get("systems"):
            return None
        _memo = _index(stored)
    return _memo


def jumpable(system: list) -> bool:
    """A cyno can be lit here: low- or null-sec k-space outside Pochven and the Jove regions."""
    return system[5] < HIGHSEC and system[6] not in NO_JUMP_REGIONS


def lowsec(system: list) -> bool:
    """Where the last jump lands: a low-sec system (0.1 to 0.4) a jump freighter can jump to."""
    return 0.0 < system[5] < HIGHSEC and jumpable(system)


def gate_distances(m: dict, start: int, limit: int) -> Dict[int, int]:
    """Gate jumps from `start` to every system within `limit` gates."""
    out, queue = {start: 0}, deque([start])
    while queue:
        cur = queue.popleft()
        if out[cur] >= limit:
            continue
        for nxt in m["adj"].get(cur, ()):
            if nxt not in out:
                out[nxt] = out[cur] + 1
                queue.append(nxt)
    return out


def _grid(m: dict, reach: float) -> Dict[Tuple[int, int, int], List[list]]:
    """Jumpable systems bucketed in cubes of `reach` light years, so neighbours come from 27 cubes."""
    key = round(reach, 3)
    if key not in m["grids"]:
        grid: Dict[Tuple[int, int, int], List[list]] = {}
        for system in m["by_id"].values():
            if jumpable(system):
                grid.setdefault(tuple(math.floor(c / reach) for c in system[2:5]), []).append(system)
        m["grids"][key] = grid
    return m["grids"][key]


def ly(a: list, b: list) -> float:
    return math.dist(a[2:5], b[2:5])


def route(m: Optional[dict], dropoff: str, hub_id: int, reach: float, min_per_jump: float,
          min_per_gate: float) -> Optional[dict]:
    """The quickest jump freighter trip from `dropoff` to the hub system `hub_id`, one way.

    Cyno jumps of at most `reach` light years through low- and null-sec, to the low-sec system with the fewest
    `min_per_jump` × jumps + `min_per_gate` × gates to the hub, then the gates in. Among trips as quick, the one
    with the fewest light years (the least fuel). None when the map isn't loaded, the drop-off isn't on it or no
    jump trip is possible from there (a high-sec drop-off: the jump freighter takes the gates)."""
    if not m or reach <= 0:
        return None
    start = m["by_name"].get((dropoff or "").strip().casefold())
    if start is None or hub_id not in m["by_id"] or not jumpable(m["by_id"][start]):
        return None
    memo = (start, hub_id, round(reach, 3), min_per_jump, min_per_gate)
    if memo in m["routes"]:
        return m["routes"][memo]
    gates_in = {sid: g for sid, g in gate_distances(m, hub_id, GATE_LEG_MAX).items() if lowsec(m["by_id"][sid])}
    grid = _grid(m, reach)
    best: Dict[int, Tuple[int, float]] = {start: (0, 0.0)}
    prev: Dict[int, int] = {}
    heap = [(0, 0.0, start)]
    found = None   # (minutes, ly, system id)
    while heap:
        jumps, dist, cur = heapq.heappop(heap)
        if best.get(cur) != (jumps, dist):
            continue
        if found and jumps * min_per_jump > found[0]:
            break
        if cur in gates_in:
            minutes = jumps * min_per_jump + gates_in[cur] * min_per_gate
            if not found or (minutes, dist) < found[:2]:
                found = (minutes, dist, cur)
        here = m["by_id"][cur]
        cx, cy, cz = (math.floor(c / reach) for c in here[2:5])
        for dx in (-1, 0, 1):
            for dy in (-1, 0, 1):
                for dz in (-1, 0, 1):
                    for nxt in grid.get((cx + dx, cy + dy, cz + dz), ()):
                        step = ly(here, nxt)
                        if step > reach or nxt[0] == cur:
                            continue
                        cand = (jumps + 1, dist + step)
                        if nxt[0] not in best or cand < best[nxt[0]]:
                            best[nxt[0]] = cand
                            prev[nxt[0]] = cur
                            heapq.heappush(heap, (cand[0], cand[1], nxt[0]))
    out = None
    if found:
        path, cur = [found[2]], found[2]
        while cur != start:
            cur = prev[cur]
            path.append(cur)
        path.reverse()
        out = {"cyno_jumps": len(path) - 1, "ly": round(found[1], 2), "gate_jumps": gates_in[found[2]],
               "via": m["by_id"][found[2]][1], "path": [m["by_id"][s][1] for s in path]}
    m["routes"][memo] = out
    return out


def system_id(m: Optional[dict], name: str) -> Optional[int]:
    return m["by_name"].get((name or "").strip().casefold()) if m else None


def _due(source: dict, now: float, every: float = CHECK_EVERY) -> bool:
    wait = RETRY_EVERY if source.get("error") else every
    return now - source.get("attempted_at", 0) >= wait


async def refresh_map(force: bool = False) -> None:
    """Fetch the star map if it is missing or due. Failures keep the last map and retry after an hour."""
    global _memo
    previous = db.kv_get(MAP_KEY) or {}
    source = previous.get("source") or {}
    now = time.time()
    if previous.get("systems") and not force and not _due(source, now):
        return
    try:
        tables, texts = {}, {}
        conditional = bool(previous.get("systems")) and not force
        async with _client() as client:
            for name in TABLES:
                old = (source.get("tables") or {}).get(name) or {}
                headers = {}
                if conditional and old.get("etag"):
                    headers["If-None-Match"] = old["etag"]
                if conditional and old.get("last_modified"):
                    headers["If-Modified-Since"] = old["last_modified"]
                response = await client.get(FUZZWORK.format(name), headers=headers)
                if response.status_code == 304 and headers:
                    tables[name] = old
                    continue
                response.raise_for_status()
                texts[name] = response.text
                tables[name] = {"etag": response.headers.get("etag"),
                                "last_modified": response.headers.get("last-modified")}
            for name in TABLES:            # one table changed: the map is rebuilt from both
                if texts and name not in texts:
                    response = await client.get(FUZZWORK.format(name))
                    response.raise_for_status()
                    texts[name] = response.text
        built = build(texts["mapSolarSystems"], texts["mapSolarSystemJumps"]) if texts else previous
        db.kv_set(MAP_KEY, {"systems": built["systems"], "gates": built["gates"], "source": {
            "url": FUZZWORK, "tables": tables, "attempted_at": now, "checked_at": now, "error": None}})
        _memo = None
    except (httpx.HTTPError, ValueError, KeyError, csv.Error) as exc:
        log.warning("star map refresh failed; jump freighter trips keep the last map: %s", exc)
        db.kv_set(MAP_KEY, {**previous, "source": {**source, "attempted_at": now, "error": str(exc)}})


# ---- jump freighters and their fuel -----------------------------------------------------------------------

def ships() -> Dict[str, dict]:
    """Each hull's jump range and fuel use: from the SDE once loaded (`"sde": True`), else `SHIPS`."""
    try:
        stored = (db.kv_get(SHIPS_KEY) or {}).get("ships") or {}
    except Exception:
        stored = {}
    return {name: {**base, **stored.get(name, {}), "sde": name in stored} for name, base in SHIPS.items()}


def _from_dogma(info: dict) -> Optional[dict]:
    attrs = {a.get("attribute_id"): a.get("value") for a in info.get("dogma_attributes") or []}
    if not attrs.get(ATTR_RANGE) or not attrs.get(ATTR_FUEL_PER_LY) or not attrs.get(ATTR_FUEL_TYPE):
        return None
    return {"range_ly": float(attrs[ATTR_RANGE]), "fuel_type_id": int(attrs[ATTR_FUEL_TYPE]),
            "fuel_per_ly": float(attrs[ATTR_FUEL_PER_LY]), "fuel_bonus": float(attrs.get(ATTR_FUEL_BONUS) or 0.0)}


async def refresh_ships(esi: ESIClient) -> None:
    """Read each jump freighter's dogma attributes once a day; failures keep the last values."""
    previous = db.kv_get(SHIPS_KEY) or {}
    now = time.time()
    if previous.get("ships") and not _due(previous, now):
        return
    found = dict(previous.get("ships") or {})
    error = None
    for name, base in SHIPS.items():
        try:
            got = _from_dogma(await public.type_info(esi, base["type_id"]))
        except ESIError as exc:
            got, error = None, str(exc)
        if got:
            found[name] = got
    db.kv_set(SHIPS_KEY, {"ships": found, "attempted_at": now, "error": error})


def fuel_prices() -> Dict[int, float]:
    """Isotope type id -> cheapest Jita 4-4 sell price (only types whose price is known)."""
    try:
        stored = db.kv_get(FUEL_KEY) or {}
    except Exception:
        stored = {}
    return {int(k): float(v) for k, v in (stored.get("prices") or {}).items() if v}


async def refresh_fuel(esi: ESIClient) -> None:
    """The cheapest sell price of each isotope at Jita 4-4, every few hours; failures keep the last prices."""
    previous = db.kv_get(FUEL_KEY) or {}
    now = time.time()
    if previous.get("prices") and not _due(previous, now, FUEL_MAX_AGE):
        return
    prices = dict(previous.get("prices") or {})
    error = None
    for type_id in FUELS:
        orders = await public.region_orders(esi, JITA_REGION, type_id)
        if orders is None:
            error = "order book didn't load"
            continue
        sells = [o["price"] for o in orders if not o.get("is_buy_order") and o.get("location_id") == JITA_STATION]
        if sells:
            prices[str(type_id)] = min(sells)
    db.kv_set(FUEL_KEY, {"prices": prices, "attempted_at": now, "error": error})


async def ensure(esi: ESIClient) -> None:
    """Load whatever a jump freighter trip needs and isn't there (or is due). Never raises: without it the
    trip stays a labelled estimate."""
    for step in (refresh_map(), refresh_ships(esi), refresh_fuel(esi)):
        try:
            await step
        except Exception:  # noqa: BLE001 - an optional estimate must never fail a plan
            log.exception("jump freighter data")
