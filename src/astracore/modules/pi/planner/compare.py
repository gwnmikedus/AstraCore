"""Side-by-side facts for comparing plans: income, effort and how uncertain the income is.

Used by the guided setup (one row per answer), the plan result (this plan vs the active one) and
Operate (saved plans). Pure functions over a plan result, so old saved plans with missing fields
still compare instead of failing.
"""
from __future__ import annotations

from typing import Any, Dict, Iterable, List, Optional, Tuple

# Minutes of your time per week. Rough, but the same yardstick for every plan; the guided setup
# shows the same breakdown in its time note. Two kinds (#497): minutes that fit in any login, from anywhere
# (restarts, logins, buying inputs, sell-order upkeep), and trips: everything that needs a character in a
# place (stops, customs-office pickups, gate jumps, extra loads, restocks, transfers, batch contracts). Only
# trips take time from what you'd otherwise do, so only trips are weighed against ISK (settings.time_weights).
MIN_PER_RESTART = 1          # open the colony, reset the extractor program, submit: from anywhere
MIN_PER_LOGIN = 1
MIN_PER_PICKUP = 1           # one customs-office transfer
MIN_PER_SYSTEM_VISIT = 3     # arrive and warp between the system's planets (each pickup counts on its own)
MIN_PER_60K_M3 = 20          # hauling beyond what a round already carries (HAULER_LOAD_M3)
HAULER_LOAD_M3 = 45000       # a hauler's planetary-commodities hold (Epithal, no skills): rides along on every round
MIN_PER_RESTOCK = 3
MIN_PER_TRANSFER = 2
MIN_PER_BATCH = 5
MIN_PER_PURCHASE = 5         # multibuy and a courier contract for bought inputs, once per batch
MIN_SELL_ORDERS_WEEK = 20
MIN_PER_JUMP = 1.5           # align, warp and gate in a hauler

# Which line items of the time estimate fit in a login you make anyway; the rest are trips.
LOGIN_ITEMS = ("restarts", "logins", "purchases", "sell_orders")

# Uncertainty score, 0-100: how much of the income rests on things that can move after you plan.
# Market exposure counts by share of income, so options that sell differently get different scores.
# Estimated yield (and unsellable products) add a flat baseline: it affects every option alike.
LEVELS = ((0, "lower", "Lower"), (20, "medium", "Medium"), (50, "higher", "Higher"))
SELL_ORDER_WEIGHT = 1.0      # listed sell orders: price and time to sell both move
COURIER_WEIGHT = 0.5         # courier to buy orders: about 3 days of price movement only
HELD_WEIGHT = 1.0            # held batches: not paid until a later shipment
YIELD_BASELINE = 20
UNSELLABLE_BASELINE = 20
HOME_BUYER_BASELINE = 20
UNKNOWN_HELD_SHARE = 0.5     # held batches without values (old saved plans)


def _get(settings: Any, name: str, default: Any) -> Any:
    if settings is None:
        return default
    if isinstance(settings, dict):
        value = settings.get(name, default)
    else:
        value = getattr(settings, name, default)
    return default if value is None or value == "" else value


def visit_every_days(settings: Any, buffers: Iterable[Optional[float]] = ()) -> float:
    """How often a character flies its round from the drop-off through the systems of its colonies and back.

    The one place that sets the travel cadence, for the solve (settings.time_weights, optimizer) and the time
    estimate (effort_minutes). Extractors restart from anywhere, so restarts never bring a character to a system:
    only moving goods through a customs office does. That's the pickup for each batch (`ship_every_days`), or
    sooner when a colony's storage fills or a factory needs restocking first (`buffers`: those colonies' days,
    upkeep.fill_days). Never more than once a day."""
    ship = max(1.0, float(_get(settings, "ship_every_days", 7)))
    return max(1.0, min([ship] + [float(b) for b in buffers if b]))


def flies_together(settings: Any) -> bool:
    """Whether the pilot's characters fly their visit rounds together (#499: multiboxed on separate accounts), so a
    system they share is one stop and the gates their routes share count once. Off: each character flies its own
    round, as characters on one account must."""
    return bool(_get(settings, "fly_together", False))


def rounds_anyway(settings: Any) -> bool:
    """Whether the pilot is out in the travel range anyway (ratting, roaming, patrolling): a stop at a colony's system
    and the gates there are on their way, not a PI trip. The customs-office pickups, restocks and hauling still are."""
    return bool(_get(settings, "rounds_anyway", False))


def fleet_order(fills: Dict[Any, Iterable[Optional[float]]]) -> List[Any]:
    """Characters from the one whose colonies need a visit soonest (`fills`: each character's colonies' fill days,
    upkeep.fill_days) to the most relaxed, then by id. visit_every_days never orders them differently, whatever the
    batch rhythm, so the optimizer stores a fleet route for each leading group of this order (`fleet_routes`) and the
    estimate finds it again under other settings."""
    def soonest(cid: Any) -> Tuple[float, str]:
        days = [float(f) for f in fills[cid] if f]
        return (min(days) if days else float("inf"), str(cid))
    return sorted(fills, key=soonest)


def fleet_layers(fills: Dict[Any, Iterable[Optional[float]]], settings: Any) -> List[Tuple[List[Any], float]]:
    """Characters flying together (#499): (characters on the round, rounds a week) for each leading group of
    fleet_order. Every round brings the characters whose colonies need it: the fleet flies everyone's round at the most
    relaxed rhythm, and the characters that need visits sooner fly the extra rounds on their own (each character
    still flies 7 / its visit_every_days rounds a week)."""
    order = fleet_order(fills)
    every = [7 / visit_every_days(settings, fills[cid]) for cid in order] + [0.0]
    return [(order[:k + 1], every[k] - every[k + 1]) for k in range(len(order)) if every[k] - every[k + 1] > 1e-9]


def rounds_per_week(res: dict, settings: Any) -> Optional[Tuple[float, float]]:
    """(character-system stops, gate jumps) a week: each character flies its route (`characters[].route`) through
    the systems of its colonies as often as they need (`visit_every_days` of their `upkeep.fill_days`). None when
    the colonies don't say where they are (the time estimate then counts the plan's totals once per batch).

    Characters that fly together (flies_together, #499) fly fleet rounds (fleet_layers): a system on the round is one
    stop however many of them have colonies there, and the round's gate jumps are the fleet's route through all
    their systems (`fleet_routes`, stored by the optimizer; plans saved without it count each character's route)."""
    mine: Dict[Any, Dict[str, Any]] = {}
    for c in res.get("colonies") or []:
        if c.get("system"):
            m = mine.setdefault(c.get("character_id"), {"systems": set(), "fills": []})
            m["systems"].add(c["system"])
            m["fills"].append((c.get("upkeep") or {}).get("fill_days"))
    if not mine:
        return None
    routes = {ch.get("character_id"): int((ch.get("route") or {}).get("round_trip_jumps") or 0)
              for ch in res.get("characters") or []}
    stops = jumps = 0.0
    if flies_together(settings) and len(mine) > 1:
        fleet = {frozenset(r.get("characters") or ()): int(r.get("round_trip_jumps") or 0)
                 for r in res.get("fleet_routes") or []}
        for group, per_week in fleet_layers({cid: m["fills"] for cid, m in mine.items()}, settings):
            stops += per_week * len(set().union(*(mine[cid]["systems"] for cid in group)))
            jumps += per_week * fleet.get(frozenset(group), sum(routes.get(cid, 0) for cid in group))
        return stops, jumps
    for cid, m in mine.items():
        per_week = 7 / visit_every_days(settings, m["fills"])
        stops += per_week * len(m["systems"])
        jumps += per_week * routes.get(cid, 0)
    return stops, jumps


def character_rounds_per_week(res: dict, settings: Any) -> Optional[float]:
    """Visit rounds a week, all characters together: each character's round carries a hauler load
    (HAULER_LOAD_M3) for free. None when the colonies don't say where they are."""
    fills: Dict[Any, List[Optional[float]]] = {}
    for c in res.get("colonies") or []:
        if c.get("system"):
            fills.setdefault(c.get("character_id"), []).append((c.get("upkeep") or {}).get("fill_days"))
    if not fills:
        return None
    return sum(7 / visit_every_days(settings, f) for f in fills.values())


def restocks_per_week(res: dict, settings: Any) -> Optional[float]:
    """Factory restocks a week: each factory once per visit, at its own rhythm (visit_every_days of its
    storage's fill days), not once per extractor cycle. None when the plan has no colonies."""
    colonies = res.get("colonies")
    if not colonies or not any("kind" in c for c in colonies):
        return None
    return sum(7 / visit_every_days(settings, [(c.get("upkeep") or {}).get("fill_days")])
               for c in colonies if c.get("kind") == "factory")


def characters_used(res: dict) -> int:
    """Characters with at least one colony in the plan."""
    ids = {c.get("character_id") for c in res.get("colonies") or []}
    return len(ids) if ids else sum(1 for ch in res.get("characters") or [] if ch.get("used"))


def travel_minutes(system_visits: float, route_jumps: float) -> float:
    """Minutes one visit round takes: a stop in every system each character visits (`system_visits`: a system two
    characters visit counts twice, unless they fly together: rounds_per_week) and every gate jump of their rounds from
    the drop-off (`route_jumps`)."""
    return system_visits * MIN_PER_SYSTEM_VISIT + route_jumps * MIN_PER_JUMP


def effort_parts(totals: dict, settings: Any, characters: int, stage_jumps: int = 0) -> Optional[Dict[str, float]]:
    """Estimated minutes of your time per week to run a plan with these totals, per line item (LOGIN_ITEMS fit
    in a login; the rest are trips). The characters' rounds come as `totals.round_stops_per_week` and
    `round_jumps_per_week` (rounds_per_week); without them every character's `totals.system_visits` stops (or
    the plan's systems) and `route_jumps` count once per batch. `round_loads_per_week` (character_rounds_per_week)
    and `restocks_per_week` likewise, once per batch without them. `stage_jumps`: the courier pickup is that many
    jumps from the drop-off, so every batch is a round trip there (bought inputs come back on the same trip)."""
    if not totals or "colonies" not in totals:
        return None
    ship = max(1.0, float(_get(settings, "ship_every_days", 7)))
    cycle = max(1.0, float(_get(settings, "cycle_days", 3)))
    every = visit_every_days(settings)
    rounds, cycles = 7 / ship, 7 / cycle
    colonies = int(totals.get("colonies") or 0)
    chars = min(max(0, int(characters)), colonies)
    if totals.get("round_stops_per_week") is not None:
        travel = travel_minutes(float(totals["round_stops_per_week"]), float(totals.get("round_jumps_per_week") or 0))
    else:
        stops = totals.get("system_visits")
        stops = int(totals.get("systems") or 0) if stops is None else int(stops)
        travel = 7 / every * travel_minutes(stops, float(totals.get("route_jumps") or 0))
    loads = totals.get("round_loads_per_week")
    loads = chars * 7 / every if loads is None else float(loads)
    restocks = totals.get("restocks_per_week")
    restocks = int(totals.get("factories") or 0) * 7 / every if restocks is None else float(restocks)
    extra_m3 = max(0.0, float(totals.get("m3_per_week") or 0) - loads * HAULER_LOAD_M3)
    live = 1.0 if colonies else 0.0   # a plan without colonies asks no time at all, not a batch a week
    parts = {
        "restarts": float(totals.get("restarts_per_week") or 0) * MIN_PER_RESTART,
        "logins": cycles * chars * MIN_PER_LOGIN,
        "purchases": rounds * MIN_PER_PURCHASE if float(totals.get("buy_isk_per_day") or 0) > 0 else 0.0,
        "sell_orders": float(MIN_SELL_ORDERS_WEEK) if _get(settings, "use_sell_orders", False) else 0.0,
        "pickups": rounds * colonies * MIN_PER_PICKUP,
        "travel": 0.0 if rounds_anyway(settings) else travel,
        "haul": extra_m3 / 60000 * MIN_PER_60K_M3,
        "restocks": restocks * MIN_PER_RESTOCK,
        "transfers": int(totals.get("transfers") or 0) * rounds * MIN_PER_TRANSFER,
        "batches": rounds * MIN_PER_BATCH,
        "stage": rounds * 2 * max(0, int(stage_jumps or 0)) * MIN_PER_JUMP,
    }
    return {k: v * live for k, v in parts.items()}


def effort_minutes(totals: dict, settings: Any, characters: int, stage_jumps: int = 0) -> Optional[float]:
    """Estimated minutes of your time per week to run a plan with these totals (effort_parts, all of them)."""
    parts = effort_parts(totals, settings, characters, stage_jumps)
    return None if parts is None else round(sum(parts.values()), 1)


def login_minutes(parts: Optional[Dict[str, float]]) -> Optional[float]:
    """The part of effort_parts that fits in a login you make anyway, from anywhere."""
    return None if parts is None else round(sum(v for k, v in parts.items() if k in LOGIN_ITEMS), 1)


def _pct(share: float) -> str:
    """A share as a plain percentage that never rounds a part up to 100% or down to 0%."""
    value = round(100 * share)
    return f"{min(99, max(1, value)) if 0 < share < 1 else value}%"


def uncertainty(yield_measured: Optional[bool], sell_orders: bool, courier: bool, held: int,
                unsellable: int, sell_share: Optional[float] = None, courier_share: Optional[float] = None,
                held_share: Optional[float] = None, yield_required: bool = True,
                home_sale_unverified: bool = False, unpaid: int = 0,
                transit_days: Optional[int] = None) -> Dict[str, Any]:
    """How far the income can drift from the estimate, with the reasons. Not a probability.

    Shares are fractions of the income (held: of all product value). `None` means unknown, for example
    an old saved plan without batch values: that factor then counts in full.
    `score` runs 0-100; `factors` gives each reason's key and share, in the same order as `reasons`.
    """
    sell = (sell_share if sell_share is not None else 1.0) if sell_orders else 0.0
    trip = (courier_share if courier_share is not None else 1.0) if courier else 0.0
    kept = (held_share if held_share is not None else UNKNOWN_HELD_SHARE) if held else 0.0
    market = min(1.0, SELL_ORDER_WEIGHT * sell + COURIER_WEIGHT * max(0.0, trip - sell) + HELD_WEIGHT * kept)
    factors: List[Dict[str, Any]] = []
    reasons: List[str] = []

    def add(key: str, text: str, share: Optional[float] = None) -> None:
        factors.append({"key": key, "share": None if share is None else round(share, 3)})
        reasons.append(text)

    if sell_orders:
        add("sell_orders", f"Sell orders: {_pct(sell)} of income; price and time to sell can change"
            if sell_share is not None else "Sell orders: price and time to sell can change", sell_share)
    if courier:
        # #546: the couriers' own days to complete (Red Frog 7, a weekly route 7), 3 when the batches don't say
        transit = f"up to {transit_days} days in transit" if transit_days else "about 3 days in transit"
        add("courier", f"Courier: {_pct(trip)} of income; prices can move during {transit}"
            if courier_share is not None else f"Courier: prices can move during {transit}",
            courier_share)
    if held:
        part = f" (about {_pct(kept)} of product value)" if held_share is not None else ""
        add("held", f"{held} batch{'es' if held != 1 else ''} held until the courier fee is worth paying{part}",
            held_share)
    if unpaid:   # already left out of the income, so no market weight
        add("unpaid", f"{unpaid} batch{'es' if unpaid != 1 else ''} no courier pays to ship, not counted as income")
    if unsellable:
        add("unsellable", f"{unsellable} product{'s' if unsellable != 1 else ''} without an enabled way to sell")
    if home_sale_unverified:
        add("home_buyer_unverified", "Regional home-market estimate: buyer location, order range and access unverified; delivery costs excluded")
    if yield_required and yield_measured is False:
        add("yield_estimated", "Yield is an estimate until your extractors have run")
    elif yield_required and yield_measured is None:
        add("yield_unknown", "This saved plan doesn't record whether yield was measured")
    score = min(100, round(100 * market) + (YIELD_BASELINE if yield_required and yield_measured is not True else 0)
                + (UNSELLABLE_BASELINE if unsellable else 0)
                + (HOME_BUYER_BASELINE if home_sale_unverified else 0))
    level, label = "lower", "Lower"
    for threshold, code, text in LEVELS:
        if score >= threshold:
            level, label = code, text
    return {"level": level, "label": label, "score": score, "factors": factors,
            "reasons": reasons or ["Measured yield and instant sales" if yield_required else
                                   "Instant sales; no extractor yield assumption"]}


def _courier(channel: str) -> bool:
    from .selling import courier_channel   # late import: selling's helpers import this module's callers
    return courier_channel(channel)


def _in_transit(channel: str, dropoff: Optional[str] = None) -> bool:
    """Whether goods sold through `channel` spend days on their way to the buyer (a courier or your own trip to
    Jita / Amarr), so prices can move meanwhile. Not when the drop-off is that hub: they sell where they are."""
    from .selling import at_hub   # late import, as in _courier
    return not at_hub(channel, dropoff) and (channel.startswith(("jita", "amarr")) or _courier(channel))


def income_shares(batches: List[dict], dropoff: Optional[str] = None) -> Dict[str, Optional[float]]:
    """Share of the shipped income from sell orders and from couriers, and the held share of all
    product value. `None` where the batches carry no values (old saved plans). `dropoff` = the plan's drop-off:
    a hub channel there is no courier."""
    shipped = [b for b in batches if not b.get("hold")]
    held = [b for b in batches if b.get("hold") and not b.get("unpaid")]
    if not all(isinstance(b.get("net"), (int, float)) for b in shipped):
        return {"sell": None, "courier": None, "held": None}
    total = sum(max(0.0, float(b["net"])) for b in shipped)

    def part(test) -> Optional[float]:
        if not total:
            return None
        return sum(max(0.0, float(b["net"])) for b in shipped if test(b.get("channel") or "")) / total

    held_value = sum(float(b.get("jita_value") or 0) for b in held)
    return {"sell": part(lambda c: c.endswith("_sell")),
            "courier": part(lambda c: _in_transit(c, dropoff)),
            "held": held_value / (total + held_value) if held_value else None}


def uses_extraction(res: dict) -> bool:
    """Keep yield assumptions for legacy plans unless their colony mix proves extraction is unused."""
    totals = res.get("totals") or {}
    if isinstance(totals.get("miners"), (int, float)):
        return totals["miners"] > 0
    colonies = res.get("colonies") or []
    return not colonies or any(c.get("kind") != "factory" for c in colonies)


def stage_jumps(res: dict) -> int:
    """Jumps from the drop-off to the courier pickup when the plan ships or buys by courier from there."""
    selling = res.get("selling") or {}
    origin, dropoff = selling.get("origin"), selling.get("dropoff")
    if not origin or origin == dropoff:
        return 0
    sold = any(_courier(b.get("channel") or "") and not b.get("hold")
               for b in selling.get("batches") or [])
    bought = any(src.get("channel", "").startswith(("jita", "amarr")) and not src["channel"].endswith("_self")
                 for r in res.get("bought") or [] for src in r.get("sources") or [])
    return int(selling.get("origin_jumps") or 0) if sold or bought else 0


def route_jumps(res: dict) -> int:
    """Gate jumps of one visit round, all characters together: `totals.route_jumps`, or for plans saved before
    it was kept, the sum of the characters' routes."""
    totals = res.get("totals") or {}
    if totals.get("route_jumps") is not None:
        return int(totals["route_jumps"])
    return sum(int((ch.get("route") or {}).get("round_trip_jumps") or 0) for ch in res.get("characters") or [])


def plan_facts(res: dict, settings: Any = None) -> Dict[str, Any]:
    """Everything a comparison row needs beyond `totals`."""
    if not res or "error" in res:
        return {}
    totals = res.get("totals") or {}
    selling = res.get("selling") or {}
    batches = selling.get("batches") or []
    shipped = [b for b in batches if not b.get("hold")]
    channels = {b.get("channel") or "" for b in shipped}
    y = res.get("yield")
    yield_measured = bool(y.get("calibrated")) if isinstance(y, dict) and "calibrated" in y else None
    sell_orders = any(c.endswith("_sell") for c in channels)
    courier = any(_in_transit(c, selling.get("dropoff")) for c in channels)
    held = sum(1 for b in batches if b.get("hold") and not b.get("unpaid"))
    unpaid = sum(1 for b in batches if b.get("unpaid"))
    unsellable = len(selling.get("unsellable") or [])
    shares = income_shares(batches, selling.get("dropoff"))
    used = characters_used(res)
    systems = sorted({c.get("system") for c in res.get("colonies") or [] if c.get("system")})
    stage = stage_jumps(res)
    # Plans since #475 count the round trips to the courier pickup in the self-haul ship's loads (haul.stage);
    # older ones one round trip per batch.
    staged = (res.get("stage_trip") or {}).get("minutes_per_week")
    weekly = rounds_per_week(res, settings)
    rounds = {"round_stops_per_week": weekly[0], "round_jumps_per_week": weekly[1]} if weekly else {}
    loads, restocks = character_rounds_per_week(res, settings), restocks_per_week(res, settings)
    if loads is not None:
        rounds["round_loads_per_week"] = loads
    if restocks is not None:
        rounds["restocks_per_week"] = restocks
    parts = effort_parts({**totals, **rounds} if totals else totals, settings, used,
                         0 if staged is not None else stage)
    minutes = None if parts is None else round(sum(parts.values()), 1)
    in_logins = login_minutes(parts)
    if minutes is not None and staged:
        minutes = round(minutes + float(staged), 1)
    trip = res.get("self_haul_trip") or {}
    if minutes is not None and trip.get("minutes_per_week"):
        minutes = round(minutes + float(trip["minutes_per_week"]), 1)   # your own trip to the hub (planner/haul.py)
    return {
        "minutes_per_week": minutes,
        # #497: what fits in logins you make anyway, and the trips (everything else, your own hub trip included)
        "minutes_in_logins": in_logins,
        "minutes_on_trips": None if minutes is None else round(minutes - (in_logins or 0), 1),
        "stage_jumps": stage,
        "route_jumps": route_jumps(res),
        "route_jumps_per_week": round(weekly[1], 1) if weekly else None,
        "stage_text": (res.get("stage_trip") or {}).get("text"),   # "≈ 1 trip of 8 jumps a week in a freighter"
        "trip_minutes_per_week": trip.get("minutes_per_week"),
        "characters_used": used,
        "characters_total": len(res.get("characters") or []),
        "system_names": systems,
        "dropoff": res.get("hub") or res.get("dropoff") or "",
        "sell_net_per_day": selling.get("net_per_day"),
        "yield_measured": yield_measured,
        "uses_extraction": uses_extraction(res),
        "sell_orders": sell_orders,
        "courier": courier,
        "held_batches": held,
        "uncertainty": uncertainty(yield_measured, sell_orders, courier, held, unsellable,
                                   sell_share=shares["sell"], courier_share=shares["courier"],
                                   held_share=shares["held"], yield_required=uses_extraction(res),
                                   home_sale_unverified=any(b.get("channel") == "local_buy" for b in batches),
                                   unpaid=unpaid, transit_days=transit_days(batches)),
    }


def transit_days(batches: List[dict]) -> Optional[int]:
    """The longest days to complete among the courier batches' contracts (#546), None when none says."""
    days = []
    for b in batches or []:
        text = str((b.get("contract") or {}).get("completion") or "").split(" ")[0]
        if (b.get("contract") or {}).get("type") == "Courier" and text.isdigit():
            days.append(int(text))
    return max(days) if days else None


# A plan whose sales are mostly bought inputs passed through is resale, not the pilot's own PI
# (the same share as planner/haul.py's "bought inputs dominate" warning).
RESALE_SHARE = 0.5
DEMAND_FLAGS = ("short", "thin", "slow")


def _sells_day_by_day(row: dict) -> bool:
    """A buy-order batch today's book can't take at once (flagged short or thin) that buyers do take a day's output at
    a time, within the share they take a day (demand.BUY_VOLUME_CAPTURE): the headline already counts it that way, so
    the flag is about how long selling takes, not about the ISK (#522)."""
    from .demand import BUY_VOLUME_CAPTURE   # late import, as in _courier
    daily = (row.get("immediate") or {}).get("daily")
    share = row.get("volume_share")
    return bool(row.get("side") == "buy" and daily and not daily.get("short") and share is not None
                and share <= BUY_VOLUME_CAPTURE)


def doubts(res: dict) -> List[str]:
    """Why a plan's headline ISK is weaker evidence than it looks: "demand" when the market-demand check flags
    a product it sells (buyers short, thin or slow for a batch) in a way its headline doesn't already count
    (`_sells_day_by_day`), "resale" when its bought inputs cost at least
    RESALE_SHARE of what its products sell for. A wider answer never shows a "demand" plan as its own
    (service.same_plan_cards): that plan stays on its own card, with its flags. A "resale" one it may (#522)."""
    if not res or "error" in res:
        return []
    out = []
    if any(r.get("status") in DEMAND_FLAGS and not _sells_day_by_day(r) for r in (res.get("demand") or {}).get("rows") or []):
        out.append("demand")
    sales = sum(float(x.get("isk_per_day") or 0) for x in res.get("sold") or [])
    bought = float((res.get("totals") or {}).get("buy_isk_per_day") or 0)
    if bought > 0 and (sales <= 0 or bought >= RESALE_SHARE * sales):
        out.append("resale")
    return out
