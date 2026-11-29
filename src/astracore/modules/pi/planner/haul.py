"""Your own trip to Jita or Amarr: how much a self-hauled plan moves per trip, and what the trip costs you.

A self-haul plan sells products you fly to the trade hub yourself and may bring bought inputs back. The
planner doesn't charge that journey in the solve, so a plan with "Buy whatever pays" can turn into hauling
other people's P1-P3 by the freighter load (#379). This puts the journey in view:

* volume per trip: products out and bought inputs in over one batch (`ship_every_days`), each leg against
  `TRIP_CAPACITY_M3`, about one freighter load, so a plan that needs several loads per trip says so;
* trip time: `TRIP_MINUTES` per round trip, valued at the same hour as the planner's upkeep weights
  (settings.hour_value / time_weights), so it reads like the rest of the time estimate;
* bought inputs dominate: when inputs cost at least `INPUTS_DOMINATE_SHARE` of what the products sell for,
  the plan is mostly reselling, not the pilot's own PI.

Pure functions over a plan result, so cached and saved plans without these fields still work.
"""
from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any, Optional

from ..settings import hour_value

TRIP_CAPACITY_M3 = 350_000      # about one freighter load per leg; more means several trips per batch
TRIP_MINUTES = 60               # one round trip to the trade hub and back, docking and selling included
INPUTS_DOMINATE_SHARE = 0.5     # inputs cost this share of product sales or more: mostly reselling


def _self(channel: str) -> bool:
    return (channel or "").endswith("_self")


def _days(settings: Any) -> float:
    value = settings.get("ship_every_days") if isinstance(settings, dict) else getattr(settings, "ship_every_days", 7)
    try:
        return max(1.0, float(value or 7))
    except (TypeError, ValueError):
        return 7.0


def _hour(settings: Any) -> float:
    """settings.hour_value for a Settings object or a saved plan's settings dict (missing = goal default)."""
    if settings is None:
        return 0.0
    if isinstance(settings, dict):
        settings = SimpleNamespace(hour_isk=settings.get("hour_isk", -1), effort=int(settings.get("effort", 50) or 0))
    return hour_value(settings)


def trip(res: dict, settings: Any) -> Optional[dict]:
    """The self-haul trip of a solved plan, or None when nothing is hauled yourself.

    `out_m3` products to the hub and `in_m3` bought inputs back, per batch of `every_days`; `trips` round
    trips per batch (the fuller leg in `TRIP_CAPACITY_M3` loads); `minutes_per_week` and `isk_per_day` what
    those trips cost at your hour value."""
    if not res or "error" in res:
        return None
    days = _days(settings)
    batches = (res.get("selling") or {}).get("batches") or []
    out_m3 = sum(float(b.get("m3") or 0) for b in batches if _self(b.get("channel")) and not b.get("hold"))
    in_m3 = 0.0
    for row in res.get("bought") or []:
        units = float(row.get("units_per_day") or 0)
        if units <= 0:
            continue
        per_unit = float(row.get("m3_per_week") or 0) / 7 / units
        in_m3 += sum(float(src.get("units_per_day") or 0) for src in row.get("sources") or []
                     if _self(src.get("channel"))) * per_unit * days
    if out_m3 <= 0 and in_m3 <= 0:
        return None
    trips = max(1, math.ceil(max(out_m3, in_m3) / TRIP_CAPACITY_M3))
    minutes_week = trips * TRIP_MINUTES * 7 / days
    hour = _hour(settings)
    totals = res.get("totals") or {}
    sales = sum(float(x.get("isk_per_day") or 0) for x in res.get("sold") or [])
    bought = float(totals.get("buy_isk_per_day") or 0)
    share = bought / sales if sales > 0 else (1.0 if bought > 0 else 0.0)
    return {
        "every_days": days,
        "out_m3": round(out_m3),
        "in_m3": round(in_m3),
        "trip_m3": round(max(out_m3, in_m3)),
        "capacity_m3": TRIP_CAPACITY_M3,
        "trips": trips,
        "over_capacity": trips > 1,
        "minutes_per_trip": TRIP_MINUTES,
        "minutes_per_week": round(minutes_week, 1),
        "isk_per_day": round(minutes_week / 60 * hour / 7),
        "hour_isk": round(hour),
        "bought_share": round(share, 3),
        "inputs_dominate": bought > 0 and share >= INPUTS_DOMINATE_SHARE,
    }


def _m3(value: float) -> str:
    return f"{value:,.0f} m³"


def volume_text(t: dict) -> str:
    """Warning when one batch needs more than one load each way."""
    return (f"Hauling this yourself means about {_m3(t['trip_m3'])} per trip every {t['every_days']:g} days: "
            f"{t['trips']} loads of about {_m3(t['capacity_m3'])} (a freighter) each time. Check that you can move "
            f"that much, or sell more often, buy fewer inputs or use a courier.")


def inputs_text(t: dict) -> str:
    """Warning when bought inputs cost most of what the products sell for."""
    pct = round(100 * min(t["bought_share"], 9.99))
    return (f"Bought inputs cost {pct}% of what this plan's products sell for: it mostly resells hauled goods "
            f"rather than your own PI. Compare it with own production only before choosing it.")
