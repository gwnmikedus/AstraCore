"""Where a home sells from, and a short list of other bases the pilot may compare with real plans.

The guided Home step shows `reach` once a home is entered. "Compare bases" plans each row of
`candidates` with the pilot's answers so far (the same what-if solve as every other question).
This module never changes the home: the pilot chooses.
"""
from __future__ import annotations

from typing import List, Optional

from . import selling
from ..intel import area as area_mod
from ..settings import Settings
from ..static_data import carrier, markets

MAX_BASES = 6           # the guided comparison shows at most this many cards (at most routes.WHATIF_OPTIONS)
MAX_AREA_BASES = 2      # top-scoring systems near home, after the home and courier pickups


def _hub_label(station: str) -> str:
    return carrier.MARKET_HUBS.get(station, {}).get("label", station)


def reach(home: str, area: Optional[dict]) -> dict:
    """The markets a home reaches: the regional home market, the nearest courier pickup and the trade hubs.

    Courier distance comes from `selling.courier_origin`, so the panel and the plans agree on it."""
    origin, jumps = selling.courier_origin(home, area)
    coverage = selling.coverage(home, area)
    hubs = [_hub_label(dest) for dest in carrier.HUB_STATIONS if origin and carrier.route(origin, dest)]
    at_hub = home in selling.HUB_SYSTEMS.values()
    return {
        "home": home,
        "home_market": {"label": markets.home_label(), "local": bool(coverage["local"]),
                        "buyback": bool(coverage["buyback"])},
        "courier": ({"system": origin, "jumps": jumps, "provider": carrier.pickup_name(origin), "hubs": hubs}
                    if origin and hubs and not at_hub else None),
        "trade_hub": {"at_hub": at_hub, "name": home if at_hub else None,
                      "by_courier": bool(hubs) and not at_hub},
    }


def _ranked(area: Optional[dict], settings: Settings, overrides: dict) -> List[dict]:
    """Systems as bases of their own: the planets in reach (the pilot's travel answer) score each one.

    Unlike `areas.candidates`, bases that reach the same planets stay separate rows: in a small pocket
    every system reaches the same space, but each is a different home with its own courier distance."""
    if not area or not area.get("systems"):
        return []
    systems = {int(k): v for k, v in area["systems"].items()}
    scores = {sid: area_mod.system_score(row, overrides) for sid, row in systems.items()}
    ranked = []
    for sid, row in systems.items():
        reach = area_mod.jumps_from(area, sid)
        best = sorted((scores[key] for key in systems if reach.get(key, 999) <= settings.max_jumps), reverse=True)
        ranked.append((sum(best[:settings.max_systems or len(best)]), scores[sid], row))
    ranked.sort(key=lambda item: (-item[0], -item[1], item[2]["name"]))
    return [row for _, _, row in ranked]


def candidates(home: str, area: Optional[dict], settings: Settings, overrides: Optional[dict] = None) -> List[dict]:
    """The current home, then courier pickups (nearest known first), then the best-scoring nearby systems.

    A shortlist to plan, not an estimate: only the real plans compare them. Names are unique."""
    out = [{"system": home, "kind": "home"}]
    seen = {home.casefold()}
    dist = {}
    if area:
        start = area_mod.system_by_name(area, home)
        if start:
            dist = area_mod.jumps_from(area, start["system_id"])
    pickups = []
    nearest, nearest_jumps = selling.courier_origin(home, area)   # includes pickups beyond the loaded area
    for name in carrier.courier_origins():
        if name.casefold() in seen:
            continue
        found = area_mod.system_by_name(area, name) if area else None
        jumps = dist.get(found["system_id"]) if found else None
        if jumps is None and name == nearest:
            jumps = nearest_jumps
        pickups.append({"system": name, "kind": "courier", "provider": carrier.pickup_name(name), "jumps": jumps})
    pickups.sort(key=lambda row: (row["jumps"] is None, row["jumps"] or 0))
    nearby = [{"system": row["name"], "kind": "area", "jumps": dist.get(row["system_id"])}
              for row in _ranked(area, settings, overrides or {})
              if row["name"].casefold() not in seen
              and all(p["system"].casefold() != row["name"].casefold() for p in pickups)][:MAX_AREA_BASES]
    room = MAX_BASES - 1 - len(nearby)
    for row in pickups[:room] + nearby:
        seen.add(row["system"].casefold())
        out.append(row)
    return out
