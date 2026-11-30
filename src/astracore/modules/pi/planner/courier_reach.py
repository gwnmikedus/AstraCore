"""The nearest courier pickup by real gate distance, also when it lies outside the loaded area.

A pilot's area is usually a few constellations around home. When the courier's pickup (e.g. Humpback's
R-ARKN) is further out, the area graph can't see it and the pilot would get no courier at all. ESI's
route endpoint gives the shortest gate route between any two systems; the answer is static universe
data, so it is looked up once per drop-off and pickup (`ensure`, async) and kept, and the planner reads it
without network access (`cached`). Pickups differ per profile (a pilot's own couriers, #428), so the answer
is kept per pickup: a pickup another profile doesn't use is simply not considered, never asked again.

Within MAX_STAGE_JUMPS the pilot stages the goods at the pickup (and collects bought inputs there),
then the courier takes over.
"""
from __future__ import annotations

import logging
import time
from typing import List, Optional, Tuple

from astracore import db
from astracore.esi import public
from astracore.esi.client import ESIClient, ESIError
from ..static_data import carrier

MAX_STAGE_JUMPS = 15
KEY = "pi_courier_reach_v1:"
RETRY_AFTER = 15 * 60   # after ESI failed, plans don't ask again for this long (each try can take ~16 s offline)
log = logging.getLogger("astracore")


def _key(dropoff: str) -> str:
    return KEY + dropoff.strip().casefold()


def _checked(row: dict) -> List[str]:
    """Pickups already looked up for this drop-off (reachable or not)."""
    return list(row.get("checked") or row.get("pickups") or [])


def cached(dropoff: str) -> Tuple[Optional[str], int]:
    """(pickup, jumps) found for this drop-off by `ensure` among today's pickups, or (None, 0). Only pickups
    that were looked up count: a courier added since is considered once `ensure` has checked it."""
    if not dropoff:
        return None, 0
    row = db.kv_get(_key(dropoff)) or {}
    pickups = [p for p in carrier.courier_origins() if p in _checked(row)]
    jumps = row.get("jumps") or {}
    reachable = [(p, jumps[p]) for p in pickups if isinstance(jumps.get(p), int) and jumps[p] <= MAX_STAGE_JUMPS]
    return min(reachable, key=lambda pj: pj[1]) if reachable else (None, 0)


async def _system_ids(esi: ESIClient, names: List[str]) -> dict:
    found = await public.resolve_names(esi, names)
    return {row["name"].casefold(): row["id"] for row in found.get("systems", [])}


async def ensure(esi: ESIClient, dropoff: str, area: Optional[dict] = None) -> Tuple[Optional[str], int]:
    """Look up the gate distance from `dropoff` to every active courier pickup not checked yet (once per
    pickup; kept). An ESI failure is noted (`failed_at`): plans ask again after RETRY_AFTER, not every time."""
    dropoff = (dropoff or "").strip()
    pickups = carrier.courier_origins()
    if not dropoff or not pickups or dropoff in pickups:
        return cached(dropoff)
    row = db.kv_get(_key(dropoff)) or {}
    checked = _checked(row)
    pickups = [p for p in pickups if p not in checked]
    if not pickups or time.time() - float(row.get("failed_at") or 0) < RETRY_AFTER:
        return cached(dropoff)
    try:
        ids = {}
        if area:
            ids = {s["name"].casefold(): s["system_id"] for s in area["systems"].values()}
        missing = [n for n in [dropoff, *pickups] if n.casefold() not in ids]
        if missing:
            ids.update(await _system_ids(esi, missing))
        start = ids.get(dropoff.casefold())
        if start is None:
            return None, 0
        jumps = dict(row.get("jumps") or {})
        for name in pickups:
            target = ids.get(name.casefold())
            if target is None:
                continue
            path = await public.route(esi, start, target)
            if path:
                jumps[name] = len(path) - 1
    except ESIError as error:
        log.info("courier reach for %s not checked: %s", dropoff, error)
        db.kv_set(_key(dropoff), {**row, "failed_at": time.time()})   # asked again after RETRY_AFTER
        return cached(dropoff)
    db.kv_set(_key(dropoff), {"checked": checked + pickups, "jumps": jumps, "at": time.time()})   # no failed_at
    return cached(dropoff)
