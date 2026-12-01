"""Your own trip to Jita or Amarr: how much a self-hauled plan moves per trip, and what the trip costs you.

A self-haul plan sells products you fly to the trade hub yourself and may bring bought inputs back. The
planner doesn't charge that journey in the solve, so a plan with "Buy whatever pays" can turn into hauling
other people's P1-P3 by the freighter load (#379). This puts the journey in view:

* volume per trip: products out and bought inputs in over one batch (`ship_every_days`), each leg against
  `TRIP_CAPACITY_M3`, about one freighter load, so a plan that needs several loads per trip says so;
* trip time: the gate distance from the drop-off to the hub (planner/hub_reach.py) both ways at
  `compare.MIN_PER_JUMP`, plus `DOCK_MINUTES` to dock, sell and buy (#389); `TRIP_MINUTES` as a labelled
  estimate while the distance isn't known. Valued at the same hour as the planner's upkeep weights
  (settings.hour_value / time_weights), so it reads like the rest of the time estimate;
* the solve charges that trip (#386): `isk_per_m3` is what one m³ to or from each hub costs in trip time
  (a full load per round trip), at the pilot's hour value with `TRIP_FLOOR_HOUR_ISK` as a floor;
* the ship (#427): a freighter through gates (above), or a jump freighter (`self_haul_ship` = its hull). That one
  jumps from cyno to cyno to a low-sec system near the hub and takes the last gates in (static_data/jump_map.py),
  at `MIN_PER_CYNO_JUMP` per jump; its isotopes are charged at the Jita price on top of the time. Jump range and
  fuel use come from the SDE and the pilot's skills where ESI has them, else `JUMP_SKILLS`;
* "I fly there anyway" (`self_haul_anyway`): the trip happens regardless, so neither its time nor (unless
  `self_haul_anyway_fuel`) its fuel is charged. The cargo still has to fit in one load.
* bought inputs dominate: when inputs cost at least `INPUTS_DOMINATE_SHARE` of what the products sell for,
  the plan is mostly reselling, not the pilot's own PI.

Courier plans (#390) get the same check per contract: products out to the hub and bought inputs back, each
leg against its route's `max_m3` (one contract carries at most that), and the same "bought inputs dominate"
share. A courier hauls it, so there is no trip time to add.

Pure functions over a plan result (the hub distance is read from its cache), so cached and saved plans
without these fields still work.
"""
from __future__ import annotations

import math
from typing import Any, Optional

from astracore.core import fmt

from ..settings import hour_value
from ..static_data import carrier, jump_map
from . import compare, hub_reach

TRIP_CAPACITY_M3 = 350_000      # about one freighter load per leg; more means several trips per batch
TRIP_MINUTES = 60               # estimate for one round trip while the gate distance to the hub isn't known
DOCK_MINUTES = 15               # docking, selling and buying at the hub, and undocking again
# What the solve charges a "Max ISK" pilot (0 ISK/h) for an hour of hauling: the same floor the sell plan
# uses before it sends a hangar on an extra trip (selling.EXTRA_TRIP_FLOOR_ISK per EXTRA_TRIP_MIN).
TRIP_FLOOR_HOUR_ISK = 40e6
INPUTS_DOMINATE_SHARE = 0.5     # inputs cost this share of product sales or more: mostly reselling

GATE = "gate"                   # `self_haul_ship` for a freighter through gates; otherwise a jump freighter hull
JF_CAPACITY_M3 = 320_000        # about one cargo-fitted jump freighter load per leg
# The few gates to a courier pickup (#475) aren't flown in a freighter for a small batch: a Deep Space Transport
# (fleet hangar and cargo hold, a tank for the gates) carries this much per trip (#534).
DST = "Deep Space Transport"
DST_CAPACITY_M3 = 60_000
MIN_PER_CYNO_JUMP = 5           # one cyno jump: the cyno lit ahead, the jump and the jump drive's reactivation wait
# Skills assumed while no character's jump skills are known: each level of Jump Drive Calibration adds 20% range,
# each level of Jump Fuel Conservation and of Jump Freighters takes 10% off the isotopes per light year.
JUMP_SKILLS = {"Jump Drive Calibration": 4, "Jump Fuel Conservation": 4, "Jump Freighters": 4}
JDC_RANGE_PER_LEVEL = 0.20
JFC_FUEL_PER_LEVEL = 0.10
# A jump trip while the star map isn't loaded yet (one way): a labelled estimate, like `TRIP_MINUTES` for gates.
JUMP_ESTIMATE = {"cyno_jumps": 5, "ly": 40.0, "gate_jumps": 4}


def _self(channel: str) -> bool:
    return (channel or "").endswith("_self")


def _days(settings: Any) -> float:
    value = settings.get("ship_every_days") if isinstance(settings, dict) else getattr(settings, "ship_every_days", 7)
    try:
        return max(1.0, float(value or 7))
    except (TypeError, ValueError):
        return 7.0


def _get(settings: Any, name: str, default: Any = None) -> Any:
    """A setting from a Settings object or a saved plan's settings dict (missing = `default`)."""
    if settings is None:
        return default
    if isinstance(settings, dict):
        return settings.get(name, default)
    return getattr(settings, name, default)


DEFAULT_JF = "Nomad"   # the hull a low- or null-sec drop-off flies when isotope prices aren't loaded yet


def _dropoff(settings: Any, dropoff: Optional[str]) -> str:
    return (dropoff or _get(settings, "hub_system") or _get(settings, "home_system") or "").strip()


def security(system: str) -> Optional[float]:
    """The security EVE shows for `system` (the jump star map, else the Home step's system list); None unknown."""
    name = (system or "").strip().casefold()
    if not name:
        return None
    m = jump_map.loaded()
    sid = m["by_name"].get(name) if m else None
    if sid is not None:
        return float(m["by_id"][sid][5])
    try:
        from ..static_data import universe
        row = next((r for r in universe.cached() if str(r[0]).casefold() == name), None)
    except Exception:   # no database (pure calculations in tests): unknown
        row = None
    return float(row[2]) if row else None


def needs_jump(dropoff: str) -> bool:
    """Whether the gates from `dropoff` to Jita and Amarr leave high-sec: a low- or null-sec drop-off. Nobody hauls
    a freighter through 40 null-sec gates; such a trip is a jump freighter's (#534). Unknown security: False."""
    sec = security(dropoff)
    return sec is not None and sec < jump_map.HIGHSEC


def default_hull() -> str:
    """The jump freighter a pilot who didn't name one is priced with: the hull whose isotopes cost least per light
    year at the Jita price (the hulls have the same range and cargo), else `DEFAULT_JF`."""
    prices = jump_map.fuel_prices()
    costs = {hull: s["fuel_per_ly"] * prices[s["fuel_type_id"]]
             for hull, s in jump_map.ships().items() if prices.get(s["fuel_type_id"])}
    return min(costs, key=lambda h: (costs[h], h)) if costs else DEFAULT_JF


def ship(settings: Any, dropoff: Optional[str] = None) -> str:
    """The self-haul ship: a jump freighter hull in jump_map.SHIPS, or `GATE` (a freighter through gates). A gate
    freighter only hauls from a high-sec drop-off (#534): from low- or null-sec (`needs_jump`) the trip is priced in
    the hull the pilot chose, else `default_hull`. `dropoff` defaults to the settings' drop-off (hub, else home)."""
    value = str(_get(settings, "self_haul_ship", GATE) or GATE)
    if value in jump_map.SHIPS:
        return value
    return default_hull() if needs_jump(_dropoff(settings, dropoff)) else GATE


def anyway(settings: Any) -> bool:
    """You fly to the hub anyway: the trip's time isn't charged (#427)."""
    return bool(_get(settings, "self_haul_anyway", False))


def fuel_charged(settings: Any) -> bool:
    """Whether a jump freighter's isotopes are charged: always, unless you fly there anyway and said so."""
    return not anyway(settings) or bool(_get(settings, "self_haul_anyway_fuel", False))


def jump_skills(settings: Any) -> dict:
    """{"levels": {skill: level}, "character": name or None}: the jump skills of the character who flies the
    jump freighter (planner/skills.jump_pilot, set on the settings by the planner), else `JUMP_SKILLS`."""
    pilot = _get(settings, "jump_pilot")
    if isinstance(pilot, dict) and pilot.get("levels"):
        levels = {k: max(0, min(5, int(pilot["levels"].get(k, 0) or 0))) for k in JUMP_SKILLS}
        return {"levels": levels, "character": pilot.get("name")}
    return {"levels": dict(JUMP_SKILLS), "character": None}


def jump_ship(settings: Any, dropoff: Optional[str] = None) -> Optional[dict]:
    """The jump freighter with the pilot's skills: `reach_ly` per jump and `fuel_per_ly` isotopes per light year,
    from the SDE's dogma attributes (jump_map.ships). None for a gate freighter."""
    hull = ship(settings, dropoff)
    if hull == GATE:
        return None
    base = jump_map.ships()[hull]
    skills = jump_skills(settings)
    lv = skills["levels"]
    reach = base["range_ly"] * (1 + JDC_RANGE_PER_LEVEL * lv["Jump Drive Calibration"])
    fuel = (base["fuel_per_ly"] * (1 - JFC_FUEL_PER_LEVEL * lv["Jump Fuel Conservation"])
            * max(0.0, 1 + base["fuel_bonus"] / 100 * lv["Jump Freighters"]))
    chosen = str(_get(settings, "self_haul_ship", GATE) or GATE) in jump_map.SHIPS
    return {"hull": hull, "chosen": chosen, "reach_ly": round(reach, 2), "fuel_per_ly": round(fuel, 1),
            "fuel_type_id": base["fuel_type_id"], "fuel": jump_map.FUELS.get(base["fuel_type_id"], "isotopes"),
            "sde": base["sde"], **skills}


def capacity_m3(settings: Any, dropoff: Optional[str] = None) -> int:
    """One load per leg in the chosen ship."""
    return TRIP_CAPACITY_M3 if ship(settings, dropoff) == GATE else JF_CAPACITY_M3


def _hour(settings: Any) -> float:
    """settings.hour_value for a Settings object or a saved plan's settings dict (missing = goal default)."""
    if settings is None:
        return 0.0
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


HUBS = (("jita", carrier.JITA, "Jita"), ("amarr", carrier.AMARR, "Amarr"))


def round_trip_minutes(jumps: Optional[int]) -> float:
    """One round trip to a hub `jumps` gates away and back, docking and selling included; the
    `TRIP_MINUTES` estimate when the distance isn't known (None)."""
    if jumps is None:
        return float(TRIP_MINUTES)
    return 2 * max(0, int(jumps)) * compare.MIN_PER_JUMP + DOCK_MINUTES


def hub_trips(dropoff: str, settings: Any = None) -> dict:
    """Per hub key ("jita", "amarr"): {"jumps": gates or None, "minutes": round trip, "estimated": bool,
    "fuel_isk": isotopes per round trip} in the chosen ship. A jump freighter trip adds "cyno_jumps", "ly" (one
    way), "gate_jumps" (the gates in from "via"), "fuel_units" and "fuel_priced"; from a high-sec drop-off it
    can't jump and flies the gates ("gates_only")."""
    gates = hub_reach.cached(dropoff)
    jf = jump_ship(settings, dropoff)
    out = {}
    for key, jumps in gates.items():
        if not jf or jumps == 0:
            out[key] = {"jumps": jumps, "minutes": round_trip_minutes(jumps), "estimated": jumps is None,
                        "fuel_isk": 0.0}
            if jf:
                out[key].update(cyno_jumps=0, ly=0.0, gate_jumps=0, fuel_units=0, fuel_priced=True)
            continue
        out[key] = _jump_trip(dropoff, key, jumps, jf)
    return out


def _jump_trip(dropoff: str, key: str, gate_jumps: Optional[int], jf: dict) -> dict:
    """One hub's round trip in jump freighter `jf` (see hub_trips)."""
    m = jump_map.loaded()
    r = jump_map.route(m, dropoff, hub_reach.HUB_SYSTEM_IDS[key], jf["reach_ly"], MIN_PER_CYNO_JUMP,
                       compare.MIN_PER_JUMP)
    start = jump_map.system_id(m, dropoff)
    no_jump = r is None and m is not None and start is not None and not jump_map.jumpable(m["by_id"][start])
    gates_quicker = (r is not None and gate_jumps is not None and gate_jumps * compare.MIN_PER_JUMP
                     <= r["cyno_jumps"] * MIN_PER_CYNO_JUMP + r["gate_jumps"] * compare.MIN_PER_JUMP)
    if no_jump or gates_quicker:
        # high-sec (no cyno allowed) or a hub that's quicker by gate: the jump freighter takes the gates
        return {"jumps": gate_jumps, "minutes": round_trip_minutes(gate_jumps), "estimated": gate_jumps is None,
                "fuel_isk": 0.0, "cyno_jumps": 0, "ly": 0.0, "gate_jumps": gate_jumps, "fuel_units": 0,
                "fuel_priced": True, "gates_only": "high-sec, no cyno jumps" if no_jump else "quicker than jumping"}
    estimated = r is None
    r = r or {**JUMP_ESTIMATE, "via": None}
    units = round(2 * r["ly"] * jf["fuel_per_ly"])
    price = jump_map.fuel_prices().get(jf["fuel_type_id"])
    if gate_jumps is None and not estimated and not r["cyno_jumps"]:
        gate_jumps = r["gate_jumps"]      # a low-sec drop-off a few gates out: the map knows the distance
    return {"jumps": gate_jumps, "estimated": estimated,
            "minutes": 2 * (r["cyno_jumps"] * MIN_PER_CYNO_JUMP + r["gate_jumps"] * compare.MIN_PER_JUMP)
            + DOCK_MINUTES,
            "cyno_jumps": r["cyno_jumps"], "ly": r["ly"], "gate_jumps": r["gate_jumps"], "via": r.get("via"),
            "fuel_units": units, "fuel_isk": units * price if price else 0.0, "fuel_priced": bool(price)}


def charge_hour_isk(settings: Any) -> float:
    """The hour value the solve charges own trips at: the pilot's, never below `TRIP_FLOOR_HOUR_ISK`, so a
    "Max ISK" pilot (0 ISK/h) doesn't get a 40-jump trip for free."""
    return max(_hour(settings), TRIP_FLOOR_HOUR_ISK)


def trip_isk(settings: Any, dropoff: str) -> dict:
    """What one round trip between `dropoff` and each hub costs, as the solve charges it (#448): its time at
    `charge_hour_isk` plus a jump freighter's isotopes. A trip you fly anyway charges no time, and no fuel unless
    you asked for it. The solve charges it once per trip (planner/optimizer.py), however little the trip carries."""
    hour = 0.0 if anyway(settings) else charge_hour_isk(settings)
    fuel = fuel_charged(settings)
    return {key: hour / 60 * t["minutes"] + (t["fuel_isk"] if fuel else 0.0)
            for key, t in hub_trips(dropoff, settings).items()}


def fuel_per_trip(settings: Any, dropoff: str) -> dict:
    """The isotopes one round trip to each hub burns, in ISK, when they are charged (#448): a cash cost that comes
    off the plan's ISK like a courier fee. 0 for a gate freighter, a trip you fly anyway (unless its isotopes are
    charged) and an isotope price that isn't loaded."""
    charged = ship(settings, dropoff) != GATE and fuel_charged(settings)
    return {key: (t["fuel_isk"] if charged else 0.0) for key, t in hub_trips(dropoff, settings).items()}


def isk_per_m3(settings: Any, dropoff: str) -> dict:
    """One round trip's cost (`trip_isk`) spread over a full load of `capacity_m3`: what one more m³ costs once a
    trip is made anyway. Only a marginal figure (planner/dropouts.py); the solve charges whole trips."""
    load = capacity_m3(settings, dropoff)
    return {key: isk / load for key, isk in trip_isk(settings, dropoff).items()}


def _hub_of(channel: str) -> str:
    return (channel or "").split("_", 1)[0]


def trip(res: dict, settings: Any) -> Optional[dict]:
    """The self-haul trip of a solved plan, or None when nothing is hauled yourself.

    `out_m3` products to the hub and `in_m3` bought inputs back, per batch of `every_days`; `trips` round
    trips per batch (per hub, the fuller leg in `capacity_m3` loads of the chosen `ship`); `minutes_per_week`
    and `isk_per_day` what those trips cost at your hour value (0 when you fly there anyway), `fuel_isk_per_day`
    a jump freighter's isotopes. `hubs` has each hub's route and round-trip minutes; `estimated` = a hub's
    distance isn't known, so its trip is a labelled guess. `priced` says in words which trip was priced and how
    (`priced_text`)."""
    if not res or "error" in res:
        return None
    days = _days(settings)
    sp = res.get("selling") or {}
    batches = sp.get("batches") or []
    dropoff = sp.get("dropoff") or res.get("dropoff") or ""
    known = hub_trips(dropoff, settings)
    load = capacity_m3(settings, dropoff)
    hubs = []
    for key, _station, name in HUBS:
        out_m3 = sum(float(b.get("m3") or 0) for b in batches
                     if _self(b.get("channel")) and not b.get("hold") and _hub_of(b.get("channel")) == key)
        in_m3 = _bought_m3(res, days, lambda c, k=key: _self(c) and _hub_of(c) == k)
        if out_m3 <= 0 and in_m3 <= 0:
            continue
        info = known[key]
        hub = {"hub": name, "jumps": info["jumps"], "estimated": info["estimated"],
               "minutes_per_trip": round(info["minutes"]), "out_m3": out_m3, "in_m3": in_m3,
               "trips": max(1, math.ceil(max(out_m3, in_m3) / load))}
        for extra in ("cyno_jumps", "ly", "gate_jumps", "via", "fuel_units", "fuel_priced", "gates_only"):
            if extra in info:
                hub[extra] = info[extra]
        hub["fuel_isk"] = round(info["fuel_isk"])
        hubs.append(hub)
    if not hubs:
        return None
    out_m3 = sum(h["out_m3"] for h in hubs)
    in_m3 = sum(h["in_m3"] for h in hubs)
    trip_m3 = max(max(h["out_m3"], h["in_m3"]) for h in hubs)
    trips = sum(h["trips"] for h in hubs)
    minutes_batch = sum(h["trips"] * h["minutes_per_trip"] for h in hubs)
    flown = anyway(settings)
    minutes_week = 0.0 if flown else minutes_batch * 7 / days
    fuel_batch = sum(h["trips"] * h["fuel_isk"] for h in hubs)
    hour = _hour(settings)
    main = max(hubs, key=lambda h: max(h["out_m3"], h["in_m3"]))
    for h in hubs:
        h["out_m3"], h["in_m3"] = round(h["out_m3"]), round(h["in_m3"])
    jf = jump_ship(settings, dropoff)
    out = {
        "every_days": days,
        "out_m3": round(out_m3),
        "in_m3": round(in_m3),
        "trip_m3": round(trip_m3),
        "capacity_m3": load,
        "trips": trips,
        "over_capacity": any(h["trips"] > 1 for h in hubs),
        "hub": main["hub"],
        "jumps": main["jumps"],
        "estimated": any(h["estimated"] for h in hubs),
        "hubs": hubs,
        "minutes_per_trip": round(minutes_batch / trips),
        "minutes_per_week": round(minutes_week, 1),
        "isk_per_day": round(minutes_week / 60 * hour / 7),
        "hour_isk": round(hour),
        "ship": GATE if not jf else "jump",
        "anyway": flown,
        **_inputs(res),
    }
    if jf:
        out.update(hull=jf["hull"], hull_chosen=jf["chosen"], reach_ly=jf["reach_ly"], fuel=jf["fuel"], fuel_per_ly=jf["fuel_per_ly"],
                   skills=jf["levels"], skills_from=jf["character"], fuel_charged=fuel_charged(settings),
                   fuel_isk_per_day=round(fuel_batch / days),
                   fuel_priced=all(h.get("fuel_priced", True) for h in hubs))
    out["priced"] = priced_text(out)
    return out


def _minutes(value: float) -> str:
    return f"{value / 60:.1f} h".replace(".0 h", " h") if value >= 90 else f"{round(value)} min"


def _hub_route(h: dict) -> str:
    """One hub's round trip in words: gates, or cyno jumps then gates, and its time; an estimate says so."""
    hub, minutes = h["hub"], _minutes(h["minutes_per_trip"])
    if h.get("cyno_jumps") and not h.get("gates_only"):
        if h.get("estimated"):
            return (f"{hub} about {h['cyno_jumps']} cyno jumps and {h['gate_jumps']} gates each way, about {minutes} "
                    f"per round trip (an estimate: the star map isn't loaded yet)")
        return (f"{hub} {notice_plural(h['cyno_jumps'], 'cyno jump')} ({h['ly']:.0f} LY) to {h['via']}, then "
                f"{notice_plural(h['gate_jumps'], 'gate')} each way, about {minutes} per round trip")
    if h.get("jumps") is None:
        return f"{hub} about {minutes} per round trip (an estimate: the gate distance isn't known yet)"
    if h.get("jumps") == 0:
        return f"{hub} is your drop-off, about {minutes} to dock, sell and buy"
    why = f" ({h['gates_only']})" if h.get("gates_only") else ""
    return f"{hub} {notice_plural(h['jumps'], 'jump')} each way{why}, about {minutes} per round trip"


def notice_plural(n: int, word: str) -> str:
    return f"{n} {word}{'' if n == 1 else 's'}"


def _roman(level: int) -> str:
    return ("0", "I", "II", "III", "IV", "V")[max(0, min(5, int(level)))]


def _hub_cargo(h: dict) -> str:
    out_m3, in_m3 = float(h.get("out_m3") or 0), float(h.get("in_m3") or 0)
    if out_m3 and in_m3:
        return f"{_m3(out_m3)} of products to {h['hub']} and {_m3(in_m3)} of inputs back"
    if in_m3:
        return f"{_m3(in_m3)} of inputs from {h['hub']}"
    return f"{_m3(out_m3)} of products to {h['hub']}"


def cargo_text(t: dict) -> str:
    """What one batch hauls to and from each hub, and how many round trips that is (#432): one trip per hub,
    more when a hub's cargo needs several loads. Empty for a trip without per-hub figures."""
    hubs = [h for h in t.get("hubs") or [] if h.get("out_m3") or h.get("in_m3")]
    if not hubs:
        return ""
    total = sum(int(h.get("trips") or 1) for h in hubs)
    split = (" (" + ", ".join(f"{int(h.get('trips') or 1)} to {h['hub']}" for h in hubs) + ")") if len(hubs) > 1 else ""
    loads = (f" ({notice_plural(total, 'load')} of up to {_m3(t.get('capacity_m3', TRIP_CAPACITY_M3))})"
             if len(hubs) == 1 and total > 1 else "")
    return (f"Every {t.get('every_days', 7):g} days: {'; '.join(_hub_cargo(h) for h in hubs)}. That's "
            f"{notice_plural(total, 'round trip')}{split}{loads}.")


def priced_text(t: dict) -> str:
    """Which own trip a plan was priced with, and how, in one place (the plan result's Assumptions, Operate and
    the answer cards say it with these words; CONTRIBUTING "Say it once")."""
    routes = trip_text(t)
    load = f"{t.get('capacity_m3', TRIP_CAPACITY_M3):,.0f} m³"
    if t.get("ship") == "jump":
        lv = t.get("skills") or JUMP_SKILLS
        skills = (f"{t['skills_from']}'s skills" if t.get("skills_from") else
                  "assumed skills Jump Drive Calibration {}, Jump Fuel Conservation {}, Jump Freighters {}".format(
                      *(_roman(lv[k]) for k in JUMP_SKILLS)))
        picked = ("" if t.get("hull_chosen", True) else
                  " (from low- or null-sec nobody flies a freighter through every gate to the hub, so the planner "
                  "prices a jump freighter; pick your own hull under Ship)")
        ship_words = (f"your own jump freighter trip ({t['hull']}, {t['reach_ly']:g} LY per jump with "
                      f"{skills}; about {load} per load){picked}")
    else:
        ship_words = f"your own freighter trip through gates (about {load} per load)"
    lead = f"Priced as {ship_words}: {routes}." if routes else f"Priced as {ship_words}."
    cargo = cargo_text(t)
    lead = f"{lead} {cargo}" if cargo else lead
    if t.get("anyway"):
        fuel = (f" Its isotopes are still charged: about {fmt.isk(t.get('fuel_isk_per_day', 0) * 7)} ISK a week, taken off "
                f"the ISK figures." if t.get("ship") == "jump" and t.get("fuel_charged") else "")
        charged = "time is" if fuel else "time and fuel are"
        return (f"{lead} You fly there anyway, so the trip's {charged} not charged; "
                f"the cargo still has to fit.{fuel} Loss risk is yours.")
    time = (f" Estimated at about {_minutes(float(t.get('minutes_per_week') or 0))} a week of your time"
            + (f" ({fmt.isk(t['isk_per_day'] * 7)} ISK a week at your goal's rate for trips)" if t.get("isk_per_day") else "")
            + ", counted in the time estimate.")
    if t.get("ship") == "jump":
        if t.get("fuel_priced", True):
            fuel = (f" Isotopes ({t['fuel']}, {t['fuel_per_ly']:,.0f} per LY) at the Jita sell price come to "
                    f"about {fmt.isk(t.get('fuel_isk_per_day', 0) * 7)} ISK a week, taken off the ISK figures like a "
                    f"courier fee.")
        else:
            fuel = f" The {t['fuel']} price isn't loaded yet, so the isotopes aren't charged."
        return (f"{lead}{time}{fuel} The planner weighs each trip, its time and isotopes, when it chooses the plan; "
                f"the ISK figures don't subtract the time. Not priced: your cyno alt, jump fatigue and loss risk.")
    return (f"{lead}{time} The planner weighs each trip when it chooses the plan, but the ISK figures don't subtract "
            f"it. Fuel and loss risk are yours.")


def plan_trip_note(plan: Optional[dict]) -> Optional[str]:
    """Which own trip a saved plan (store.get_plan_run) was priced with, for Operate; None for a plan without one
    or saved before #427 (the page then says the general caveat)."""
    result = (plan or {}).get("result") or {}
    priced = (result.get("self_haul_trip") or {}).get("priced")
    if priced:
        return f"Your active plan was {priced[0].lower()}{priced[1:]}"
    stage = result.get("stage_trip") or {}
    if stage.get("text"):   # #475: the trips to the courier pickup are in the plan's time estimate, not its ISK
        return (f"Your active plan's time estimate counts its trips to the courier pickup in {stage['pickup']} "
                f"({stage['text']}); fuel and loss risk are yours.")
    return None


def trip_text(t: dict) -> str:
    """How far one round trip goes and how long it takes, per hub, for notes."""
    return "; ".join(_hub_route(h) for h in t.get("hubs") or [])


def stage_minutes(jumps: int) -> float:
    """One round trip between the drop-off and a courier pickup `jumps` gates away (#475): there and back at
    `compare.MIN_PER_JUMP`. The goods change hands in your own hangar or a contract, so no docking time is added."""
    return 2 * max(0, int(jumps or 0)) * compare.MIN_PER_JUMP


def stage_trip_isk(settings: Any, jumps: int) -> float:
    """What one round trip to the courier pickup costs in the solve, at `charge_hour_isk` like your own trips."""
    return charge_hour_isk(settings) / 60 * stage_minutes(jumps)


def ship_name(settings: Any, dropoff: Optional[str] = None) -> str:
    """The self-haul ship in words: "freighter" (through gates) or the jump freighter hull."""
    hull = ship(settings, dropoff)
    return "freighter" if hull == GATE else hull


def stage(res: dict, settings: Any) -> Optional[dict]:
    """The trips between the drop-off and the courier pickup of a solved plan (#475), or None when couriers start
    at the drop-off or nothing goes by courier. Per batch of `every_days`: `out_m3` products in the courier batches
    that ship (not held), `in_m3` bought inputs a courier brings to the pickup, and `trips` round trips (the fuller
    leg in loads of the self-haul ship, `capacity_m3`). `trips_per_week`, `minutes_per_week` (counted in the time
    estimate) and `isk_per_day` (at your hour value) follow; `text` says it in words."""
    sp = (res or {}).get("selling") or {}
    origin, dropoff, jumps = sp.get("origin"), sp.get("dropoff"), int(sp.get("origin_jumps") or 0)
    if not origin or origin == dropoff or jumps <= 0:
        return None
    days = _days(settings)
    out_m3 = sum(float(b.get("m3") or 0) for b in sp.get("batches") or []
                 if not b.get("hold") and (b.get("contract") or {}).get("from") == origin)
    in_m3 = _bought_m3(res, days, lambda c: _hub_of(c) in ("jita", "amarr") and not _self(c))
    if out_m3 <= 0 and in_m3 <= 0:
        return None
    # The self-haul ship's loads set the trips (the solve charges them so, settings.time_weights); a batch that fits
    # in as many Deep Space Transport trips is flown in one (#534): nobody takes a freighter 8 gates for 19,000 m³.
    load = capacity_m3(settings, dropoff)
    trips = max(1, math.ceil(max(out_m3, in_m3) / load))
    ship = ship_name(settings, dropoff)
    if max(1, math.ceil(max(out_m3, in_m3) / DST_CAPACITY_M3)) <= trips:
        ship, load = DST, DST_CAPACITY_M3
    per_week = trips * 7 / days
    minutes = per_week * stage_minutes(jumps)
    out = {"pickup": origin, "jumps": jumps, "every_days": days, "out_m3": round(out_m3), "in_m3": round(in_m3),
           "capacity_m3": load, "ship": ship, "trips": trips, "trips_per_week": round(per_week, 1),
           "minutes_per_week": round(minutes, 1), "isk_per_day": round(per_week * stage_trip_isk(settings, jumps) / 7)}
    out["text"] = stage_text(out)
    return out


def stage_sentence(t: dict) -> str:
    """The trip to the courier pickup in one sentence (plan page, plan.md, Operate)."""
    return (f"Take the goods to {t['pickup']} and collect bought inputs there: {t['text']} (about "
            f"{fmt.m3(t['out_m3'])} out and {fmt.m3(t['in_m3'])} back every {t['every_days']:g} days), counted in your time.")


def stage_text(t: dict) -> str:
    """"≈ 1 trip of 8 jumps a week in a Deep Space Transport" (to the courier pickup and back)."""
    n = t["trips_per_week"]
    count = f"{n:g} trip" + ("" if n == 1 else "s")
    article = "an" if t["ship"][:1].lower() in "aeiou" else "a"
    return f"≈ {count} of {notice_plural(t['jumps'], 'jump')} a week in {article} {t['ship']}"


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
    # products couriered to a coalition market (static_data/destinations.py, #272): one leg out per market
    coalition: dict = {}
    for b in sp.get("batches") or []:
        contract = b.get("contract") or {}
        if not b.get("hold") and contract.get("type") == "Courier" and b.get("market"):
            coalition[contract.get("to")] = coalition.get(contract.get("to"), 0.0) + float(b.get("m3") or 0)
    for dest, m3 in coalition.items():
        r = carrier.route(pickup, dest, routes) if m3 > 0 and pickup and dest else None
        if r and r.get("max_m3"):
            legs.append({"direction": "out", "hub": dest, "from": pickup, "to": dest, "m3": round(m3),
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
    """Warning when one batch needs more than one load each way, naming each hub that does (#432)."""
    ship_word = "a jump freighter" if t.get("ship") == "jump" else "a freighter"
    full = [h for h in t.get("hubs") or [] if int(h.get("trips") or 1) > 1]
    if full:
        what = "; ".join(f"{h['hub']} about {_m3(max(float(h.get('out_m3') or 0), float(h.get('in_m3') or 0)))}, "
                         f"{h['trips']} loads" for h in full)
    else:   # a trip saved without per-hub figures
        what = f"about {_m3(t['trip_m3'])}, {t['trips']} loads"
    return (f"Hauling this yourself every {t['every_days']:g} days takes more than one load of about "
            f"{_m3(t['capacity_m3'])} ({ship_word}): {what}. Check that you can move that much, or sell more "
            f"often, buy fewer inputs or use a courier.")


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
