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

Courier plans (#390) get the same check per contract: products out to the hub and bought inputs back, each
leg against its route's `max_m3` (one contract carries at most that), and the same "bought inputs dominate"
share. A courier hauls it, so there is no trip time to add.

Pure functions over a plan result, so cached and saved plans without these fields still work.
"""
from __future__ import annotations

import math
from types import SimpleNamespace
from typing import Any, Optional

from ..settings import hour_value
from ..static_data import carrier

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


def _per_unit_m3(row: dict) -> float:
    units = float(row.get("units_per_day") or 0)
    return float(row.get("m3_per_week") or 0) / 7 / units if units > 0 else 0.0


def _bought_m3(res: dict, days: float, keep) -> float:
    """m³ of bought inputs per batch of `days` from the sources whose channel `keep` accepts."""
    return sum(float(src.get("units_per_day") or 0) * _per_unit_m3(row) * days
               for row in res.get("bought") or [] for src in row.get("sources") or [] if keep(src.get("channel") or ""))


def _inputs(res: dict) -> dict:
    """What bought inputs cost as a share of what the products sell for."""
    sales = sum(float(x.get("isk_per_day") or 0) for x in res.get("sold") or [])
    bought = float((res.get("totals") or {}).get("buy_isk_per_day") or 0)
    share = bought / sales if sales > 0 else (1.0 if bought > 0 else 0.0)
    return {"bought_share": round(share, 3), "inputs_dominate": bought > 0 and share >= INPUTS_DOMINATE_SHARE}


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
    in_m3 = _bought_m3(res, days, _self)
    if out_m3 <= 0 and in_m3 <= 0:
        return None
    trips = max(1, math.ceil(max(out_m3, in_m3) / TRIP_CAPACITY_M3))
    minutes_week = trips * TRIP_MINUTES * 7 / days
    hour = _hour(settings)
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
        **_inputs(res),
    }


HUBS = (("jita", carrier.JITA, "Jita"), ("amarr", carrier.AMARR, "Amarr"))


def _couriered(channel: str, hub: str) -> bool:
    """A bought input a courier brings from `hub` (instant buy or buy order), not your own trip."""
    return channel in (hub, f"{hub}_order")


def courier(res: dict, settings: Any, routes: Optional[list] = None) -> Optional[dict]:
    """The courier legs of a solved plan, or None when no courier hauls anything.

    One leg per direction and hub: products from the pickup (`selling.origin`) out to Jita / Amarr, and
    bought inputs from the hub back to the pickup, per batch of `every_days`. Each leg is checked against its
    route's `max_m3`: `contracts` is how many courier contracts one batch needs on that leg."""
    if not res or "error" in res:
        return None
    days = _days(settings)
    sp = res.get("selling") or {}
    pickup = sp.get("origin") or sp.get("dropoff") or ""
    routes = routes if routes is not None else carrier.routes_cached()
    legs = []
    for key, station, name in HUBS:
        out_m3 = sum(float(b.get("m3") or 0) for b in sp.get("batches") or []
                     if not b.get("hold") and (b.get("contract") or {}).get("type") == "Courier"
                     and (b.get("channel") or "").startswith(key) and not _self(b.get("channel")))
        in_m3 = _bought_m3(res, days, lambda c, k=key: _couriered(c, k))
        for direction, m3, src, dst in (("out", out_m3, pickup, station), ("in", in_m3, station, pickup)):
            r = carrier.route(src, dst, routes) if m3 > 0 and pickup else None
            if not r or not r.get("max_m3"):
                continue
            legs.append({"direction": direction, "hub": name, "from": pickup if direction == "out" else name,
                         "to": name if direction == "out" else pickup, "m3": round(m3),
                         "max_m3": round(float(r["max_m3"])), "contracts": max(1, math.ceil(m3 / float(r["max_m3"])))})
    if not legs:
        return None
    fullest = max(legs, key=lambda leg: leg["m3"] / leg["max_m3"])
    return {
        "every_days": days,
        "pickup": pickup,
        "legs": legs,
        "out_m3": sum(leg["m3"] for leg in legs if leg["direction"] == "out"),
        "in_m3": sum(leg["m3"] for leg in legs if leg["direction"] == "in"),
        "trip_m3": fullest["m3"],
        "capacity_m3": fullest["max_m3"],
        "contracts": sum(leg["contracts"] for leg in legs),
        "over_capacity": any(leg["contracts"] > 1 for leg in legs),
        **_inputs(res),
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


def courier_volume_text(c: dict) -> str:
    """Warning when a courier leg needs more than one contract per batch."""
    over = "; ".join(f"{leg['from']} → {leg['to']} {_m3(leg['m3'])} (at most {_m3(leg['max_m3'])} per contract: "
                     f"{leg['contracts']} contracts)" for leg in c["legs"] if leg["contracts"] > 1)
    return (f"Every {c['every_days']:g} days this plan couriers {over}. Check that the courier takes that much, "
            f"or sell more often, buy fewer inputs or compare it with own production only.")
