"""Gate distance from a drop-off to Jita and Amarr, for pilots who haul to the trade hub themselves (#389).

A self-haul round trip from highsec next to Jita takes minutes; from nullsec (40+ jumps) it takes hours.
ESI's route endpoint gives the shortest gate route; the gate network is static, so it is looked up once per
drop-off (`ensure`, async, before the solve) and kept. The planner reads it without network access
(`cached`); a drop-off that was never looked up has no known distance and the trip falls back to an
estimate (planner/haul.py).
"""
from __future__ import annotations

import logging
import time
from typing import Dict, Optional

from astracore import db
from astracore.esi import public
from astracore.esi.client import ESIClient, ESIError

KEY = "pi_hub_jumps_v1:"
# Solar-system IDs of the trade hubs (static universe data), by the keys the selling channels use.
HUB_SYSTEM_IDS = {"jita": 30000142, "amarr": 30002187}
HUB_NAMES = {"jita": "Jita", "amarr": "Amarr"}
log = logging.getLogger("astracore")


def _key(dropoff: str) -> str:
    return KEY + dropoff.strip().casefold()


def cached(dropoff: str) -> Dict[str, Optional[int]]:
    """Jumps from `dropoff` to each hub ({"jita": n, "amarr": n}); None where it isn't known (yet)."""
    out: Dict[str, Optional[int]] = {k: None for k in HUB_SYSTEM_IDS}
    dropoff = (dropoff or "").strip()
    if not dropoff:
        return out
    for key, name in HUB_NAMES.items():
        if dropoff.casefold() == name.casefold():
            out[key] = 0
    try:
        row = db.kv_get(_key(dropoff)) or {}
    except Exception:   # no database (pure calculations in tests): nothing known
        row = {}
    for key, jumps in (row.get("jumps") or {}).items():
        if key in out and isinstance(jumps, int) and out[key] is None:
            out[key] = jumps
    return out


async def ensure(esi: ESIClient, dropoff: str, area: Optional[dict] = None) -> Dict[str, Optional[int]]:
    """Look up the gate distance from `dropoff` to Jita and Amarr (once; kept). ESI failures leave nothing
    stored, so the next plan tries again."""
    dropoff = (dropoff or "").strip()
    known = cached(dropoff)
    if not dropoff or all(v is not None for v in known.values()):
        return known
    try:
        start = None
        if area:
            start = next((s["system_id"] for s in area["systems"].values()
                          if s["name"].casefold() == dropoff.casefold()), None)
        if start is None:
            found = await public.resolve_names(esi, [dropoff])
            start = next((r["id"] for r in found.get("systems", []) if r["name"].casefold() == dropoff.casefold()),
                         None)
        if start is None:
            return known
        jumps = {}
        for key, target in HUB_SYSTEM_IDS.items():
            path = await public.route(esi, start, target)
            if path:
                jumps[key] = len(path) - 1
    except ESIError as error:
        log.info("trade-hub distance for %s not checked: %s", dropoff, error)
        return known
    if jumps:
        db.kv_set(_key(dropoff), {"jumps": jumps, "at": time.time()})
    return cached(dropoff)
