"""Coalition markets: courier destinations other than Jita and Amarr where products can be sold (#272).

A courier provider's routes (static_data/carrier.py) can end somewhere that is neither a trade hub nor one of
its own pickups, for example Humpback's weekly runs from the Dracarys home to the Imperium markets in UALX-3,
C-J6MT and HY-RWO. Every such destination of an *active* provider is a coalition market here, so another
provider's destinations work the same way without a code change. A destination in a home region is the home
market already (static_data/markets.py) and is left out.

What can be priced from public data (checked against ESI on 29 November 2026): these markets are player
structures, and EVE's public region order books leave structure orders out *except ranged buy orders* (range
solar system, a number of jumps or region). Those are exactly the buyers a product delivered to the system can
fill, so selling into them needs no extra scope. A structure's sell orders and its station-range buy orders are
only readable with ``esi-markets.structure_markets.v1`` and docking access; buying at a coalition market needs
those and is not offered yet (follow-up to #272).

Docking access to the market structure is checked per character with the scope the planner already has
(``esi-universe.read_structures.v1``): ESI answers 403 without docking access. It stays explicitly "unknown"
until a character sync has asked, and a market is only left out when every character was refused.
"""
from __future__ import annotations

import re
import time
from dataclasses import dataclass
from typing import Dict, Iterable, List, Optional

from astracore import db
from . import carrier, markets as home

# System -> (system id, region, region id), from EVE's public universe data (ESI) on 29 November 2026.
# Destinations not listed here are looked up through ESI once (`resolve`) and kept in SYSTEMS_KEY.
KNOWN_SYSTEMS = {
    "UALX-3": (30004807, "Tenerifis", 10000061),
    "C-J6MT": (30000772, "Insmother", 10000009),
    "HY-RWO": (30001159, "Catch", 10000014),
    "N-HK93": (30002492, "Geminate", 10000029),
}
SYSTEMS_KEY = "coalition_market_systems_v1"
STRUCTURES_KEY = "coalition_market_structures_v1"   # market key -> the structure its visible buyers sit in
ACCESS_KEY = "coalition_market_access_v1"           # character id -> structure id -> {"access", "at"}
# Channel and book keys are "<key>_buy": a key never contains "_" and never shadows a market AstraCore
# already has.
RESERVED = {"jita", "amarr", "home", "local", "buyback"}


@dataclass(frozen=True)
class Market:
    key: str            # book and channel prefix ("ualx3" -> books["ualx3_buy"], channel "ualx3_buy")
    system: str         # where the courier delivers ("UALX-3")
    system_id: int
    region: str
    region_id: int

    @property
    def label(self) -> str:
        return self.system


def key_for(system: str) -> str:
    key = re.sub(r"[^a-z0-9]", "", system.lower())
    return f"m{key}" if key in RESERVED or not key else key


def _pickups(routes: List[dict]) -> set:
    out = {p for prov in carrier.known_providers() for p in prov.pickup_regions}
    out.update(r["origin"] for r in routes if r["dest"] in carrier.HUB_STATIONS)
    return out


def destination_systems(routes: Optional[List[dict]] = None) -> List[str]:
    """Every system an active provider delivers to that is neither a trade hub nor a pickup, in route order."""
    routes = carrier.routes_cached() if routes is None else routes
    pickups = _pickups(routes)
    out: List[str] = []
    for r in routes:
        d = r["dest"]
        if d not in carrier.HUB_STATIONS and d not in pickups and d not in out:
            out.append(d)
    return out


_resolved_cache: Dict[str, object] = {"at": 0.0, "value": {}}
CACHE_SECONDS = 60   # channel values ask for every product: read the stored lookups at most once a minute


def systems() -> Dict[str, tuple]:
    if time.time() - float(_resolved_cache["at"]) > CACHE_SECONDS:
        _resolved_cache.update(at=time.time(), value={k: tuple(v) for k, v in (db.kv_get(SYSTEMS_KEY) or {}).items()})
    return {**_resolved_cache["value"], **KNOWN_SYSTEMS}


def coalition_markets(routes: Optional[List[dict]] = None, known: Optional[Dict[str, tuple]] = None) -> List[Market]:
    """The coalition markets the active providers deliver to, outside the home regions."""
    known = systems() if known is None else known
    out = []
    for name in destination_systems(routes):
        loc = known.get(name)
        if not loc or home.is_home_region(loc[1]):
            continue
        out.append(Market(key_for(name), name, int(loc[0]), loc[1], int(loc[2])))
    return out


def shared_routes() -> List[dict]:
    """Routes of the active built-in providers only: what the shared order books are fetched for. A pilot's own
    courier rates (carrier.use_own) are per request and never decide what everyone's books hold."""
    return [r for p in carrier.PROVIDERS if p.active for r in carrier.provider_routes(p)]


def unresolved(routes: Optional[List[dict]] = None) -> List[str]:
    """Destinations whose system AstraCore can't place yet (no region: their market can't be priced)."""
    known = systems()
    return [s for s in destination_systems(routes) if s not in known]


def market(key: str, routes: Optional[List[dict]] = None) -> Optional[Market]:
    return next((m for m in coalition_markets(routes) if m.key == key), None)


def channel_market(channel: str, routes: Optional[List[dict]] = None) -> Optional[Market]:
    """The coalition market a channel ("ualx3_buy") sells in, None for any other channel."""
    key = (channel or "").split("_", 1)[0]
    if not key or key in RESERVED:
        return None
    return market(key, routes)


async def resolve(esi, routes: Optional[List[dict]] = None) -> None:
    """Look up the region of every destination AstraCore doesn't know yet (public ESI), once."""
    from astracore.esi import public
    from astracore.esi.client import ESIError
    todo = unresolved(routes)
    if not todo:
        return
    try:
        found = await public.resolve_names(esi, todo)
    except ESIError:
        return
    stored = dict(db.kv_get(SYSTEMS_KEY) or {})
    for row in found.get("systems") or []:
        try:
            sysinfo = await public.system(esi, row["id"])
            con = await public.constellation(esi, sysinfo["constellation_id"])
            reg = await public.region(esi, con["region_id"])
        except (ESIError, KeyError):
            continue
        stored[row["name"]] = [row["id"], reg["name"], con["region_id"]]
    db.kv_set(SYSTEMS_KEY, stored)
    _resolved_cache["at"] = 0.0


# --------------------------------------------------------------------------- the market structure
def record_structures(found: Dict[str, dict]) -> None:
    """Remember, per market key, the structure its visible buyers sit in ({"structure_id", "orders"}:
    structure_id None and 0 orders when no buy order is visible in the system)."""
    stored = dict(db.kv_get(STRUCTURES_KEY) or {})
    stored.update(found)
    db.kv_set(STRUCTURES_KEY, stored)


def structures() -> Dict[str, dict]:
    return dict(db.kv_get(STRUCTURES_KEY) or {})


def structure_ids(routes: Optional[List[dict]] = None) -> List[int]:
    found = structures()
    return [int(found[m.key]["structure_id"]) for m in coalition_markets(routes)
            if (found.get(m.key) or {}).get("structure_id")]


# --------------------------------------------------------------------------- docking access
def record_access(character_id: int, statuses: Dict[int, str]) -> None:
    """A character's docking access per market structure: "ok", "denied" (ESI said 403) or "unresolved"."""
    stored = dict(db.kv_get(ACCESS_KEY) or {})
    now = time.time()
    mine = dict(stored.get(str(character_id)) or {})
    for sid, a in statuses.items():
        if a in ("ok", "denied") or str(sid) not in mine:   # no answer this time doesn't undo the last one
            mine[str(sid)] = {"access": a, "at": now}
    stored[str(character_id)] = mine
    db.kv_set(ACCESS_KEY, stored)


def forget_character(character_id: int) -> None:
    stored = dict(db.kv_get(ACCESS_KEY) or {})
    if stored.pop(str(character_id), None) is not None:
        db.kv_set(ACCESS_KEY, stored)


def access(chars: Iterable[dict], routes: Optional[List[dict]] = None) -> Dict[str, str]:
    """Market key -> "ok" (a character can dock at its market structure), "denied" (every character was
    refused) or "unknown" (not asked yet, no answer, or the structure isn't known)."""
    stored = db.kv_get(ACCESS_KEY) or {}
    found = structures()
    ids = [str(c.get("character_id")) for c in chars]
    out = {}
    for m in coalition_markets(routes):
        sid = str((found.get(m.key) or {}).get("structure_id") or "")
        answers = [((stored.get(cid) or {}).get(sid) or {}).get("access") for cid in ids] if sid else []
        if "ok" in answers:
            out[m.key] = "ok"
        elif answers and all(a == "denied" for a in answers):
            out[m.key] = "denied"
        else:
            out[m.key] = "unknown"
    return out


def overview(chars: Optional[Iterable[dict]] = None) -> List[dict]:
    """The coalition markets for the reference page: where, how many buy orders public ESI showed in their
    market structure (None = not read yet) and, for a signed-in pilot, docking access."""
    found = structures()
    status = access(chars, shared_routes()) if chars is not None else {}
    return [{"market": m, "orders": (found.get(m.key) or {}).get("orders"), "access": status.get(m.key)}
            for m in coalition_markets(shared_routes())]


def without_denied(books: Dict[int, dict], status: Dict[str, str]) -> Dict[int, dict]:
    """`books` without the coalition markets none of the pilot's characters can dock at."""
    denied = tuple(f"{k}_" for k, a in status.items() if a == "denied")
    if not denied:
        return books
    return {t: {k: v for k, v in b.items() if not k.startswith(denied)} for t, b in books.items()}
