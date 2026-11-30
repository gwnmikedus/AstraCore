"""A small, deterministic shortlist of nearby areas for the real planner to compare."""
from __future__ import annotations

from . import compare
from ..intel import area as area_mod
from ..settings import hour_value
from ..static_data import carrier

MAX_AREAS = 5
COMPARE_SECONDS = 30.0   # stop starting new candidates; a running solve keeps its own safety limit


def candidates(area, settings, overrides):
    """Rank distinct reachable areas by planet scores, respecting the pilot's travel answer.

    This is a shortlist, not an income estimate. Only the real plans decide the winner.
    Keep a courier pickup when it serves the same planets as another possible drop-off.
    """
    systems = {int(k): v for k, v in area["systems"].items()}
    scores = {sid: area_mod.system_score(row, overrides) for sid, row in systems.items()}
    pickups = set(carrier.courier_origins())
    ranked = []
    for sid, hub in systems.items():
        if settings.home_system and hub["name"].casefold() != settings.home_system.strip().casefold():
            continue
        distances = area_mod.jumps_from(area, sid)
        reachable = {key: row for key, row in systems.items()
                     if distances.get(key, 999) <= settings.max_jumps}
        best = sorted((scores[key] for key in reachable), reverse=True)
        limit = settings.max_systems or len(best)
        ranked.append({"hub": hub, "systems": reachable, "score": sum(best[:limit]),
                       "courier": hub["name"] in pickups})
    ranked.sort(key=lambda row: (-row["score"], -row["courier"], row["hub"]["name"]))
    out, seen = [], set()
    for row in ranked:
        # Different drop-offs have different courier costs even with the same planets.
        signature = (tuple(sorted(row["systems"])), row["hub"]["name"] if row["courier"] else row["hub"].get("region", ""))
        if signature in seen:
            continue
        seen.add(signature)
        out.append(row)
        if len(out) == MAX_AREAS:
            break
    return out


def utility(result, settings):
    """Net income less the trips it takes, at the goal's ISK per hour (#497: restarts and logins fit in any login,
    so only trips are weighed, as in the solve)."""
    facts = compare.plan_facts(result, settings)
    minutes = facts["minutes_on_trips"] or 0
    return result["totals"]["isk_per_day"] - minutes / 60 / 7 * hour_value(settings)
