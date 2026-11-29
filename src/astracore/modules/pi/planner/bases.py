"""Where a home sells from, and the options for "Where should I run PI?" that the pilot compares as real plans.

The guided Home step shows `reach` once a home is entered. "Compare where to run PI" plans each option of
`decision` with the pilot's answers so far (the same what-if solve as every other question).
This module never changes the home: the pilot chooses.
"""
from __future__ import annotations

from typing import List, Optional, Tuple

from . import selling
from ..intel import area as area_mod
from ..settings import Settings
from ..static_data import carrier, markets


def _hub_label(station: str) -> str:
    return carrier.MARKET_HUBS.get(station, {}).get("label", station)


def reach(home: str, area: Optional[dict], settings: Optional[Settings] = None, plan: Optional[dict] = None) -> dict:
    """The markets a home reaches: the regional home market, the nearest courier pickup and the trade hubs.

    Courier distance comes from `selling.courier_origin`, so the panel and the plans agree on it."""
    origin, jumps = selling.courier_origin(home, area, settings, plan)
    coverage = selling.coverage(home, area, settings, plan)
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


def _ranked(area: Optional[dict], settings: Settings, overrides: dict) -> List[Tuple[float, dict]]:
    """Systems as bases of their own, best first, with their score: the planets in reach (the pilot's
    travel answer) score each one.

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
    return [(total, row) for total, _, row in ranked]


# ---- "Where should I run PI?" (#393) -------------------------------------------------------------
# The Home step's decision: a few named options, each planned with the pilot's answers so far through
# /api/whatif (same solve as every other question). This part only says what each option is and what it
# means without planning: jumps from home, markets from there, customs-office access, whether it's a move.
# Income, time, haul and how sure the income is come from the plans; guide.js weighs them and recommends.

WIDER_JUMPS = 6          # the guided travel range's widest answer (intel.space.HOME_MAX_JUMPS)
HIGH_SEC = 0.45


def access(system: Optional[dict], home: Optional[dict]) -> dict:
    """What we can say about using planets there without the pilot checking in EVE. The planner can't
    read customs offices it doesn't own, so this is about who to ask, never a tax figure."""
    if not system:
        return {"level": "unknown", "text": "Outside the space checked from your home: check who owns "
                                            "the customs offices and whether you may use them."}
    sec = float(system.get("security") or 0)
    holder = system.get("sov_alliance") or ""
    if sec >= HIGH_SEC:
        return {"level": "open", "text": "High-sec: customs offices are open to everyone, at their owner’s tax."}
    if sec > 0:
        return {"level": "check", "text": "Low-sec: customs offices are player-owned; tax and access depend on the owner."}
    if holder and home and holder == (home.get("sov_alliance") or ""):
        return {"level": "same", "text": f"Same sovereignty as your home ({holder}): customs-office access is "
                                         "usually the same; check the tax."}
    if holder:
        return {"level": "check", "text": f"Held by {holder}: check that you may use its customs offices "
                                          "and what they charge."}
    return {"level": "check", "text": "Null-sec without sovereignty: customs offices belong to whoever "
                                      "placed them; check access and tax."}


def _option(oid: str, system: str, area: Optional[dict], home_row: Optional[dict], dist: dict,
            max_jumps: int, max_systems: int, jumps: Optional[int] = None, settings: Optional[Settings] = None,
            **extra) -> dict:
    """One option. `jumps` from home is only used when the system lies outside the loaded area."""
    row = area_mod.system_by_name(area, system) if area else None
    if row:
        jumps = dist.get(row["system_id"], jumps)
    return {"id": oid, "system": system, "jumps_from_home": jumps, "moves": oid not in ("stay", "wider"),
            "max_jumps": max_jumps, "max_systems": max_systems,
            "patch": {"home_system": system, "hub_system": system, "auto_area": False,
                      "max_jumps": max_jumps, "max_systems": max_systems},
            "reach": reach(system, area, settings), "access": access(row, home_row), **extra}


def decision(home: str, area: Optional[dict], settings: Settings, overrides: Optional[dict] = None) -> dict:
    """The options for "Where should I run PI?", in this order, each at most once:

    * stay: the current home with the pilot's travel range;
    * best_area: the best-scoring system in the space around home as the new home, same range
      (left out when the home already scores best, or when it is the courier pickup: see below);
    * courier: the nearest courier pickup as the new home, same range (left out at a pickup);
    * wider: the current home, colonies up to WIDER_JUMPS out (left out when the range already is that).

    `notes` say why an option is missing, so the panel can say "your home already scores best"."""
    max_jumps = max(0, min(WIDER_JUMPS, int(settings.max_jumps or 0)))
    max_systems = max(0, int(settings.max_systems or 0))
    home_row = area_mod.system_by_name(area, home) if area else None
    dist = area_mod.jumps_from(area, home_row["system_id"]) if home_row else {}
    options = [_option("stay", home, area, home_row, dist, max_jumps, max_systems, settings=settings)]
    notes = []

    pickup, pickup_jumps = selling.courier_origin(home, area, settings)
    if pickup and pickup.casefold() == home.casefold():
        notes.append("home_is_pickup")
        pickup = None

    ranked = _ranked(area, settings, overrides or {})
    home_score = next((total for total, row in ranked if home_row and row["system_id"] == home_row["system_id"]), None)
    best = ranked[0][1] if ranked else None
    if best and home_score is not None and home_score >= ranked[0][0]:
        notes.append("home_scores_best")     # a tie is no reason to move
        best = None
    best_is_pickup = bool(best and pickup and best["name"].casefold() == pickup.casefold())
    if best and not best_is_pickup:
        options.append(_option("best_area", best["name"], area, home_row, dist, max_jumps, max_systems, settings=settings))
    if pickup:
        options.append(_option("courier", pickup, area, home_row, dist, max_jumps, max_systems, settings=settings,
                               jumps=pickup_jumps, provider=carrier.pickup_name(pickup), best_area=best_is_pickup))
    if max_jumps < WIDER_JUMPS or max_systems:
        options.append(_option("wider", home, area, home_row, dist, WIDER_JUMPS, 0, settings=settings))
    return {"options": options, "notes": notes, "poco_tax_pct": settings.poco_tax_pct}
