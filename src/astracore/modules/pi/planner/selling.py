"""Turning PI products into liquid ISK: compare every channel per product.

Channels (net value per unit; regional home-market values exclude unverified delivery):
  buyback     a buyback: % of Jita buy per tier, sold where it is (no courier). Only when the profile has one
              (static_data/buyback.py: its own alliance / corp buyback, or an active built-in one).
  jita_buy    courier to Jita, sell into buy orders (instant).
  jita_sell   courier to Jita, list sell orders (more ISK, slower, needs relisting). Only valued
              when there is evidence it sells: the hub's sell book loaded and recent trades in its region
              (see `sell_order_gap`); otherwise the product keeps its instant-sale value.
  amarr_buy / amarr_sell   same via Amarr.
  local_buy   conditional regional buy-order estimate; buyer location, range and access are unverified.
  <key>_buy   courier to a coalition market (static_data/destinations.py, e.g. ualx3_buy for UALX-3), sell
              into the ranged buy orders public ESI shows there. Only with the Coalition markets setting, a
              courier in use (Jita or Amarr on, no own trips) and not when every character is refused docking.

Courier costs use the courier's rule: max(min fee, m3 x rate + collateral x col%). The minimum
fee is handled per shipment in `sell_plan`; per-unit values use the variable part.
"""
from __future__ import annotations

import copy
import math
from collections import defaultdict
from typing import Dict, Iterable, List, Optional, Tuple

from astracore.core import fmt

from ..settings import Settings, hour_value, keep_amounts
from ..static_data import buyback as buyback_mod
from ..static_data import carrier, destinations, markets
from ..static_data.sde_loader import PIData

LABELS = {
    "buyback": "Buyback",
    "jita_buy": "Courier → Jita, sell to buy orders",
    "jita_sell": "Courier → Jita, list sell orders",
    "amarr_buy": "Courier → Amarr, sell to buy orders",
    "amarr_sell": "Courier → Amarr, list sell orders",
    "local_buy": "Home-market estimate (buyer unverified)",
    "jita_self": "Haul it to Jita yourself, sell to buy orders",
    "amarr_self": "Haul it to Amarr yourself, sell to buy orders",
}
PLANNER_CHANNELS = list(LABELS)
# A courier's own terms say how soon (carrier.speed_text, #546): a sell plan's batch names them.
SPEED = {"buyback": "instant", "jita_buy": "by courier", "amarr_buy": "by courier", "local_buy": "verify buyer first",
         "jita_sell": "by courier + listing", "amarr_sell": "by courier + listing",
         "jita_self": "your own trip", "amarr_self": "your own trip"}


# A hub channel sold where the drop-off already is (home in Jita or Amarr): no courier and no transit.
AT_HUB_LABELS = {"buy": "Sell to buy orders in {hub}", "sell": "List sell orders in {hub}"}
AT_HUB_SPEED = {"buy": "instant", "sell": "listing"}


def at_hub(channel: str, dropoff: Optional[str]) -> bool:
    """Whether a Jita / Amarr channel sells at the drop-off itself, so nothing is couriered or hauled."""
    hub = HUB_SYSTEMS.get((channel or "").split("_", 1)[0])
    return bool(hub and dropoff and hub == dropoff)


def label(channel: str, dropoff: Optional[str] = None) -> str:
    """What a sell channel is called, coalition markets included. With the `dropoff` at that hub it names no
    courier: "Sell to buy orders in Jita"."""
    if at_hub(channel, dropoff):
        return AT_HUB_LABELS.get(channel.split("_", 1)[1], LABELS.get(channel, channel)).format(hub=dropoff)
    if channel in LABELS:
        return LABELS[channel]
    m = destinations.channel_market(channel)
    return f"Courier → {m.system}, sell to buy orders" if m else channel


def speed(channel: str, dropoff: Optional[str] = None) -> str:
    if at_hub(channel, dropoff):
        return AT_HUB_SPEED.get(channel.split("_", 1)[1], "")
    return SPEED.get(channel) or ("weekly or daily courier" if destinations.channel_market(channel) else "")


def broker_pct(s, hub: str) -> float:
    """The broker fee % for orders at `hub` ("jita", "amarr"): the seller's own fee at that hub when taxes come from
    skills (#546, skills.apply sets `broker_by_hub`), otherwise the one broker fee setting."""
    return float((getattr(s, "broker_by_hub", None) or {}).get(hub, s.broker_fee_pct))


def coalition_on(s: Settings) -> bool:
    """Coalition markets are courier destinations: used when the pilot couriers at all (Jita or Amarr on,
    no own trips) and hasn't switched them off."""
    return bool(s.use_coalition and (s.use_jita or s.use_amarr) and not s.use_self_haul)


def courier_dests(routes: Optional[List[dict]] = None) -> List[Tuple[str, str]]:
    """(market key, courier destination) of every courier sell channel: Jita, Amarr, then coalition markets."""
    return [("jita", carrier.JITA), ("amarr", carrier.AMARR)] + \
        [(m.key, m.system) for m in destinations.coalition_markets(routes)]


def courier_channel(channel: str, dropoff: Optional[str] = None) -> bool:
    """Whether a sell channel ships by courier (not your own trip, buyback, the home market or, with the
    `dropoff` given, the hub you're already at)."""
    if not channel or channel.endswith("_self") or at_hub(channel, dropoff):
        return False
    return channel.startswith(("jita_", "amarr_")) or destinations.channel_market(channel) is not None


HOME_SALE_NOTE = ("Unverified regional estimate: confirm an actual buyer's location, buy-order range and "
                  "station or structure access in EVE before relying on this value. Being in the same region "
                  "does not establish a sale at your drop-off. Delivery time, fuel and loss risk are not priced.")


def batch_status(b: dict) -> str:
    """A batch's state in words, the same on every page and export: "no courier pays, not counted as income"
    (`unpaid`), "hold" (ships with a later batch) or its net."""
    if b.get("unpaid"):
        return UNPAID_STATUS
    return "hold" if b.get("hold") else f"≈ {fmt.isk(b.get('net') or 0)} net"


UNPAID_STATUS = "no courier pays, not counted as income"


def home_sale_unverified(result: dict) -> bool:
    """Regional depth has no retained buyer location/range, including in older saved plans."""
    return any(b.get("channel") == "local_buy" for b in (result.get("selling") or {}).get("batches", []))


def buyback_fraction(s: Settings, tier: int) -> float:
    """Share of Jita buy the profile's buyback pays for this tier (0 = none, or it refuses the tier)."""
    bb = buyback_mod.for_settings(s)
    return bb.fraction(tier) if bb else 0.0


def buyback_for(s: Settings, local: bool) -> Optional[buyback_mod.Buyback]:
    """The buyback this profile can sell to from a drop-off (`local` = in a home-market region), or None."""
    bb = buyback_mod.for_settings(s)
    return bb if bb and bb.serves(local) else None


HUB_SYSTEMS = {"jita": "Jita", "amarr": "Amarr"}
HUB_MARKETS = {"jita": "Jita 4-4", "amarr": "Amarr VIII"}

History = Dict[str, Dict[int, dict]]   # market (jita, amarr, home) -> item -> prices.summarise_history


def sell_order_gap(book: dict, history: Optional[History], type_id: int, hub: str) -> Optional[str]:
    """Why a sell order at `hub` can't be valued for this item (None: it can). A listed price is only worth
    planning on when it sells: the hub's sell book must be loaded and its region must have traded the item
    recently (demand.assess then estimates how fast, and the re-plan counts only what sells in time).
    `history` None = not checked (stock already sitting in a hangar)."""
    if history is None:
        return None
    if f"{hub}_sell_depth" not in (book or {}):
        return "its sell orders didn't load"
    if not history.get(hub):
        return "trade history hasn't loaded yet"
    h = history[hub].get(type_id) or {}
    if not h.get("days") or not h.get("avg_volume"):
        return f"nobody traded it in {HUB_MARKETS[hub]}'s region recently"
    return None

# Hauling one hangar to a second hub yourself is a second trip. Splitting is only worth it when the
# better prices there beat that trip, valued at the pilot's hour (never less than a floor, so "max ISK"
# pilots with a 0 ISK hour don't get a separate trip for a fraction of a percent).
EXTRA_TRIP_MIN = 30
EXTRA_TRIP_FLOOR_ISK = 20e6

# A courier batch whose fee is more than this share of its value is held for a later batch; when not even
# HOLD_MAX_BATCHES batches together would bring the fee under it, no courier pays for it (`unpaid`).
HOLD_SHARE = 0.25
HOLD_MAX_BATCHES = 4


def extra_trip_isk(s: Settings) -> float:
    """What one extra self-haul trip to a trade hub costs you, in ISK."""
    return max(EXTRA_TRIP_FLOOR_ISK, hour_value(s) * EXTRA_TRIP_MIN / 60)


def _trips_pay(choice: Dict[int, str], per_item: Dict[int, dict], pi: PIData, trip_isk: Dict[str, float],
               load: float, inbound: set) -> None:
    """Each hub's self-hauled batch makes a round trip (or one per load), whatever it carries (#448). When what
    the batch gains over each product's next-best channel doesn't pay for those trips, it goes that way instead.
    A hub you fly to anyway for bought inputs (`inbound`) needs no trip of its own. Changes `choice` in place."""
    for hub in {c.split("_", 1)[0] for c in choice.values() if c.endswith("_self")}:
        if hub in inbound:
            continue
        members = [t for t, c in choice.items() if c == f"{hub}_self"]
        alt = {}
        for t in members:
            others = {k: v for k, v in per_item[t]["charged"].items() if not k.endswith("_self")}
            alt[t] = max(others, key=others.get) if others else None
        if any(a is None for a in alt.values()):
            continue    # some products sell no other way: the trip is made for them
        m3 = sum(per_item[t]["qty"] * pi.volume(t) for t in members)
        trips = max(1, math.ceil(m3 / load)) if load > 0 else 1
        gain = sum(per_item[t]["qty"] * (per_item[t]["charged"][f"{hub}_self"] - per_item[t]["charged"][alt[t]])
                   for t in members)
        if gain < trips * float(trip_isk.get(hub) or 0.0):
            for t in members:
                choice[t] = alt[t]


def _one_hub(choice: Dict[int, str], per_item: Dict[int, dict], trip_isk: float) -> None:
    """Self-hauled stock from one hangar goes to one hub, unless the price gain of splitting it beats
    an extra trip. Changes `choice` in place."""
    hauled = [t for t, c in choice.items() if c.endswith("_self")]
    if len({choice[t].split("_")[0] for t in hauled}) < 2:
        return

    def value(t: int, c: str) -> float:   # with the own trip charged (sell_plan), when known
        return per_item[t]["qty"] * per_item[t].get("charged", per_item[t]["channels"])[c]

    split = sum(value(t, choice[t]) for t in hauled)
    best = None
    for hub in HUB_SYSTEMS:
        key = f"{hub}_self"
        if all(key in per_item[t]["channels"] for t in hauled):
            total = sum(value(t, key) for t in hauled)
            if best is None or total > best[1]:
                best = (key, total)
    if best and split - best[1] <= trip_isk:
        for t in hauled:
            choice[t] = best[0]


def in_home(system: str, area: Optional[dict]) -> bool:
    """Whether `system` is in a home region; this does not establish buyer range, access or delivery."""
    if area:
        for s in area["systems"].values():
            if s["name"] == system:
                return markets.is_home_region(s.get("region") or "")
    return markets.is_home_region(carrier.pickup_region(system))


def courier_origin(dropoff: str, area: Optional[dict], s=None, plan: Optional[dict] = None) -> Tuple[Optional[str], int]:
    """Courier pickup to start couriers from: the drop-off itself when a courier serves it, otherwise the
    nearest courier pickup (you stage the goods there first). The pickup is looked for in your space and,
    when it isn't there, by real gate distance up to courier_reach.MAX_STAGE_JUMPS (looked up beforehand
    by `courier_reach.ensure`). (None, 0) if none is known.

    A courier that quotes any route (#429) may pick up at the drop-off itself, but a jump-freight service charges
    a flat price per contract (about a billion ISK from deep null-sec), so a fixed pickup a few jumps away usually
    ships the same goods for a fraction of that. Then the cheaper of the two for a typical shipment wins, the
    staging trip at your hour value included (`shipping_cost`; `s` = Settings or a saved plan's settings, the same
    ones the planner used, so every page names the same pickup).

    `plan` = a solved plan result for this drop-off: once a plan exists, the origin it ships from wins
    (`plan_origin`), also when the planner switched it after the solve (service._run_plan)."""
    chosen = plan_origin(plan, dropoff)
    if chosen is not None:
        return chosen
    if dropoff in carrier.courier_origins() or dropoff in HUB_SYSTEMS.values():
        return dropoff, 0   # a fixed pickup or a trade hub
    pickup = fixed_pickup(dropoff, area)
    if carrier.quoted_from(dropoff) and (pickup[0] is None or
                                         shipping_cost(dropoff, 0, s) <= shipping_cost(pickup[0], pickup[1], s)):
        return dropoff, 0   # a courier that picks up here itself, for less than staging at a pickup
    return pickup


def plan_origin(plan: Optional[dict], dropoff: str) -> Optional[Tuple[Optional[str], int]]:
    """Where a solved plan (`plan`, a result) starts couriers for `dropoff` (its `selling.origin`), as
    `courier_origin` answers; None without a plan for that drop-off."""
    sp = (plan or {}).get("selling") or {}
    if not dropoff or sp.get("dropoff") != dropoff or "origin" not in sp:
        return None
    origin = sp.get("origin") or dropoff
    if origin != dropoff:
        return origin, int(sp.get("origin_jumps") or 0)
    served = dropoff in carrier.courier_origins() or dropoff in HUB_SYSTEMS.values() or carrier.quoted_from(dropoff)
    return (dropoff, 0) if served else (None, 0)


def input_route(channel: str, plan: Optional[dict], dropoff: str, routes: Optional[List[dict]] = None) -> Optional[dict]:
    """The courier route a bought input's channel comes in on: from its hub to where the plan's couriers start
    (`plan_origin`). None when nothing is couriered (hauled yourself, bought at home or at the drop-off itself) or the
    plan doesn't say where couriers start."""
    channel = channel or ""
    if channel.endswith("_self") or channel.startswith("local") or at_hub(channel, dropoff):
        return None
    hub = {"jita": carrier.JITA, "amarr": carrier.AMARR}.get(channel.split("_", 1)[0])
    origin = (plan_origin(plan, dropoff) or (None, 0))[0]
    return carrier.route(hub, origin, routes) if hub and origin else None


def restock_round(plan: Optional[dict], cycle_days: float, routes: Optional[List[dict]] = None) -> dict:
    """How many days of bought inputs one buying round covers, the one figure the plan and Operate both use: the
    restock rhythm of the factories that buy (their `upkeep.visit_every_days`, the shortest), never shorter than the
    courier that brings them runs (a weekly route: one round a week, the factories restocked from the hangar in
    between). Plans without that rhythm use the extractor cycle. {"days", "factory_days", "courier_days", "courier"}."""
    plan = plan or {}
    rhythm = [float((c.get("upkeep") or {}).get("visit_every_days") or 0) for c in plan.get("colonies") or []
              if c.get("bought_per_day")]
    rhythm = [d for d in rhythm if d > 0]
    factory = min(rhythm) if rhythm else max(1.0, float(cycle_days or 1))
    dropoff = plan.get("hub") or ""
    courier, who = None, None
    for row in plan.get("bought") or []:
        for src in row.get("sources") or []:
            if not src.get("units_per_day"):
                continue
            r = input_route(src.get("channel"), plan, dropoff, routes)
            d = carrier.frequency_days(r)
            if d and (courier is None or d > courier):
                courier, who = d, r
    p = carrier.route_provider(who)
    return {"days": round(max(factory, courier or 0.0), 1), "factory_days": round(factory, 1),
            "courier_days": courier,
            "courier": None if who is None else {"name": p.name if p else "the courier",
                                                 "frequency": (who.get("frequency") or "").lower()}}


def shipping_cost(origin: str, jumps: int, s=None) -> float:
    """What a typical shipment (carrier.REFERENCE_M3 worth REFERENCE_COLLATERAL) costs to ship from `origin` to the
    cheaper hub you sell at, plus the round trip of `jumps` gates to take it there (none from the drop-off itself).
    Compares where couriers start from (`courier_origin`); inf when no courier goes from there."""
    from . import haul
    hubs = [dest for key, dest in (("jita", carrier.JITA), ("amarr", carrier.AMARR)) if haul._get(s, f"use_{key}", True)]
    fees = [carrier.shipment_fee(r, carrier.REFERENCE_M3, carrier.REFERENCE_COLLATERAL)
            for r in (carrier.route(origin, dest) for dest in hubs or (carrier.JITA, carrier.AMARR)) if r]
    if not fees:
        return math.inf
    stage = haul.charge_hour_isk(s) / 60 * haul.round_trip_minutes(jumps) if jumps else 0.0
    return min(fees) + stage


def fixed_pickup(dropoff: str, area: Optional[dict]) -> Tuple[Optional[str], int]:
    """The nearest fixed courier pickup from the drop-off: in your space, or by real gate distance up to
    courier_reach.MAX_STAGE_JUMPS (`courier_reach.cached`). (None, 0) if none is known."""
    from . import courier_reach
    best = None
    if area:
        from ..intel import area as area_mod
        start = area_mod.system_by_name(area, dropoff)
        dist = area_mod.jumps_from(area, start["system_id"]) if start else {}
        for name in carrier.courier_origins():
            h = area_mod.system_by_name(area, name)
            if h and h["system_id"] in dist and (best is None or dist[h["system_id"]] < best[1]):
                best = (name, dist[h["system_id"]])
    # A route through space outside your area can be shorter, or the only one.
    reach = courier_reach.cached(dropoff)
    if reach[0] and (best is None or reach[1] < best[1]):
        best = reach
    return best or (None, 0)


def coverage(dropoff: str, area: Optional[dict], s: Optional[Settings] = None, plan: Optional[dict] = None) -> dict:
    """Candidate channels for the drop-off; local means a regional estimate, not verified buyer access.
    `buyback` is the profile's buyback (`s`) as buyback.Buyback.summary() when it is offered here, else False.
    The courier pickup is `courier_origin`'s with the same settings, or the solved `plan`'s."""
    origin, jumps = courier_origin(dropoff, area, s, plan)
    local = in_home(dropoff, area)
    courier = any(carrier.route(origin or dropoff, dest) for dest in (carrier.JITA, carrier.AMARR))
    bb = buyback_for(s, local) if s is not None else None
    out = {"local": local, "buyback": bb.summary() if bb else False, "courier": courier,
           "trade_hub": dropoff in HUB_SYSTEMS.values(),
           # coalition markets a courier takes this drop-off's products to (Settings.use_coalition)
           "coalition": [m.system for m in destinations.coalition_markets()
                         if m.system != dropoff and carrier.route(origin or dropoff, m.system)]}
    if courier and origin and origin != dropoff:
        # No courier picks up at the drop-off: you stage the goods at this pickup first.
        out["stage"] = {"pickup": origin, "jumps": jumps, "provider": carrier.pickup_name(origin)}
    return out


def contract_legs(s: Settings, dropoff: str, origin: Optional[str]) -> Dict[str, dict]:
    """The courier legs from `origin` priced per contract (#474), which the solve charges per contract: "out_<market>"
    for products to each courier market, "in_<hub>" for inputs from Jita / Amarr; each carrier.contract_charge."""
    origin = origin or dropoff
    if s.use_self_haul or not origin:
        return {}
    routes = carrier.routes_cached()
    out: Dict[str, dict] = {}

    def charge(a: str, b: str) -> dict:
        # every per-contract courier on the leg, so a batch can go with whichever is cheapest for it (#546)
        return carrier.contract_charge([x for x in carrier.routes_between(a, b, routes) if carrier.per_contract(x)])

    for key, dest in courier_dests(routes):
        on = getattr(s, f"use_{key}") if key in HUB_SYSTEMS else coalition_on(s)
        r = carrier.route(origin, dest, routes) if on else None
        if carrier.per_contract(r) and origin != HUB_SYSTEMS.get(key, dest) and dropoff != HUB_SYSTEMS.get(key, dest):
            out[f"out_{key}"] = charge(origin, dest)
    for key, station in (("jita", carrier.JITA), ("amarr", carrier.AMARR)):
        r = carrier.route(station, origin, routes) if getattr(s, f"use_{key}") else None
        if carrier.per_contract(r) and dropoff != HUB_SYSTEMS[key]:
            out[f"in_{key}"] = charge(station, origin)
    return out


def channel_values(pi: PIData, s: Settings, books: Dict[int, dict], type_id: int, dropoff: str,
                   routes: Optional[List[dict]] = None, local: bool = True,
                   origin: Optional[str] = None, self_haul: bool = False,
                   history: Optional[History] = None) -> Dict[str, float]:
    """Net ISK per unit for every enabled channel; local_buy is a conditional regional estimate.
    `local` = the drop-off is in a home region; home-market buyer access remains unverified.
    `origin` = courier pickup the courier starts from (defaults to the drop-off).
    `self_haul` = when no courier takes it from here, value it as hauled to Jita/Amarr yourself.
    `history` = recent trades per market: sell orders are only valued where they show it sells
    (None = not checked). A sell order is priced at the lowest sell order there (you list at or just
    under it), after sales tax and broker fee."""
    origin = origin or dropoff
    b = books.get(type_id, {})
    tier, vol = pi.tier(type_id), pi.volume(type_id)
    tax = s.sales_tax_pct / 100.0
    jita_buy = b.get("jita_buy", 0.0)
    out: Dict[str, float] = {}
    bb = buyback_for(s, local) if s.use_buyback and jita_buy else None
    if bb and bb.fraction(tier) > 0:
        out["buyback"] = bb.fraction(tier) * jita_buy
    for hub_key, dest in (("jita", carrier.JITA), ("amarr", carrier.AMARR)):
        if not getattr(s, f"use_{hub_key}"):
            continue
        if dropoff == HUB_SYSTEMS[hub_key]:
            cost = 0.0  # already there
        elif s.use_self_haul:
            if b.get(f"{hub_key}_buy"):
                out[f"{hub_key}_self"] = b[f"{hub_key}_buy"] * (1 - tax)
            continue
        else:
            r = carrier.route(origin, dest, routes)
            if not r:
                if self_haul and b.get(f"{hub_key}_buy"):
                    out[f"{hub_key}_self"] = b[f"{hub_key}_buy"] * (1 - tax)
                continue
            coll = jita_buy or b.get(f"{hub_key}_buy", 0.0)
            cost = carrier.unit_cost(r, vol, coll)
        if b.get(f"{hub_key}_buy"):
            out[f"{hub_key}_buy"] = b[f"{hub_key}_buy"] * (1 - tax) - cost
        if s.use_sell_orders and b.get(f"{hub_key}_sell") and not sell_order_gap(b, history, type_id, hub_key):
            out[f"{hub_key}_sell"] = b[f"{hub_key}_sell"] * (1 - tax - broker_pct(s, hub_key) / 100.0) - cost
    if s.use_local and local and b.get("home_buy"):
        out["local_buy"] = b["home_buy"] * (1 - tax)
    if coalition_on(s):
        for m in destinations.coalition_markets(routes):
            price = b.get(f"{m.key}_buy")
            r = carrier.route(origin, m.system, routes) if price else None
            if r and dropoff != m.system:
                out[f"{m.key}_buy"] = price * (1 - tax) - carrier.unit_cost(r, vol, jita_buy or price)
    return {k: v for k, v in out.items() if v > 0}


def sell_channels(pi: PIData, s: Settings, books: Dict[int, dict], dropoff: str,
                  local: bool = True, origin: Optional[str] = None,
                  history: Optional[History] = None) -> Dict[int, Dict[str, float]]:
    """channel_values for every product (P1 and up): what the planner can sell each one for, per channel."""
    routes = carrier.routes_cached()
    return {t: channel_values(pi, s, books, t, dropoff, routes, local, origin, history=history)
            for t in pi.items if pi.tier(t) >= 1}


def best_values(pi: PIData, s: Settings, books: Dict[int, dict], dropoff: str,
                local: bool = True, origin: Optional[str] = None,
                history: Optional[History] = None,
                channels: Optional[Dict[int, Dict[str, float]]] = None) -> Dict[int, float]:
    """What the planner should value each product at (best channel per unit). `channels` = sell_channels,
    when the caller already has them."""
    if channels is None:
        channels = sell_channels(pi, s, books, dropoff, local, origin, history)
    return {t: max(ch.values()) if ch else 0.0 for t, ch in channels.items()}


def haul_charge(per_m3: Dict[str, float], channel: str, volume: float) -> float:
    """ISK per unit your own trip to the hub costs for a self-hauled channel (`per_m3` from haul.isk_per_m3);
    0 for every other channel."""
    if not channel.endswith("_self"):
        return 0.0
    return float(per_m3.get(channel.split("_", 1)[0]) or 0.0) * volume


def charged_values(channels: Dict[str, float], per_m3: Dict[str, float], volume: float) -> Dict[str, float]:
    """`channels` with the own trip taken off the self-hauled ones: what the planner compares channels by."""
    return {c: v - haul_charge(per_m3, c, volume) for c, v in channels.items()}


# A best bid below this share of the cheapest sell order is a lowball, not a price a buy order fills at (buy_channels).
BID_MIN_SHARE = 0.5

BUY_LABELS = {
    "jita": "Buy in Jita, courier to your drop-off",
    "amarr": "Buy in Amarr, courier to your drop-off",
    "jita_self": "Buy in Jita, haul it in yourself",
    "amarr_self": "Buy in Amarr, haul it in yourself",
    "jita_order": "Buy order in Jita, courier to your drop-off",
    "amarr_order": "Buy order in Amarr, courier to your drop-off",
    "jita_order_self": "Buy order in Jita, haul it in yourself",
    "amarr_order_self": "Buy order in Amarr, haul it in yourself",
    "local": "Buy at home",
    "local_order": "Buy order at home",
}


def buy_channels(pi: PIData, s: Settings, books: Dict[int, dict], type_id: int, dropoff: str,
                 routes: Optional[List[dict]] = None, local: bool = True,
                 origin: Optional[str] = None) -> Dict[str, float]:
    """ISK per unit to get an input to the drop-off, for every market the pilot uses (the same Jita,
    Amarr and home-market choices as for selling). Instant buys pay the cheapest sell order; pilots who list
    sell orders may also place buy orders at the best bid plus broker fee (cheaper, slower).
    Couriers need a route from the hub to your pickup; hauling yourself prices only the goods."""
    origin = origin or dropoff
    b = books.get(type_id, {})
    vol = pi.volume(type_id)
    out: Dict[str, float] = {}

    def prices(market: str) -> Dict[str, float]:
        p = {}
        ask, bid = b.get(f"{market}_sell"), b.get(f"{market}_buy")
        if ask:
            p[""] = ask
        # A buy order only fills at a real bid: one far below the cheapest sell order is a lowball (an 11 ISK bid on
        # a 109,000 ISK item), not a price you can buy at, so with no sell order to compare it says nothing either.
        if s.use_sell_orders and bid and ask and bid >= BID_MIN_SHARE * ask:
            p["_order"] = bid * (1 + broker_pct(s, market) / 100.0)
        return p

    for hub_key, src in (("jita", carrier.JITA), ("amarr", carrier.AMARR)):
        if not getattr(s, f"use_{hub_key}"):
            continue
        for suffix, price in prices(hub_key).items():
            if dropoff == HUB_SYSTEMS[hub_key]:
                out[f"{hub_key}{suffix}"] = price
            elif s.use_self_haul:
                out[f"{hub_key}{suffix}_self"] = price
            else:
                r = carrier.route(src, origin, routes)
                if r:
                    out[f"{hub_key}{suffix}"] = price + carrier.unit_cost(r, vol, price)
    if s.use_local and local:
        for suffix, price in prices("home").items():
            out[f"local{suffix}"] = price
    return {k: v for k, v in out.items() if v > 0}


def keep_values(pi: PIData, s: Settings, books: Dict[int, dict], dropoff: str, local: bool = True,
                origin: Optional[str] = None, values: Optional[Dict[int, float]] = None
                ) -> Dict[int, Tuple[float, float]]:
    """"Products you use yourself" (#509): {type_id: (units a day you keep at most, ISK per kept unit)}. A kept unit is
    worth what buying it would cost you, delivered at the drop-off: the cheapest way in from Jita, Amarr or home
    (buy_channels, as you'd buy it whichever way you sell), buy orders included when you list orders. With no way to
    buy it here, it is worth what it sells for (`values`): keeping it then earns nothing extra."""
    if not keep_amounts(s):
        return {}
    buyer = copy.deepcopy(s)
    buyer.use_jita = buyer.use_amarr = True
    routes = carrier.routes_cached()
    out: Dict[int, Tuple[float, float]] = {}
    for name, per_week in keep_amounts(s):
        t = pi.by_name.get(name.strip().lower())
        if t is None or pi.tier(t) < 1:
            continue
        ways = buy_channels(pi, buyer, books, t, dropoff, routes, local, origin)
        value = min(ways.values()) if ways else float((values or {}).get(t) or 0.0)
        if value > 0:
            units, _ = out.get(t, (0.0, value))
            out[t] = (units + per_week / 7, value)
    return out


def keep_unknown(pi: PIData, s: Settings) -> List[str]:
    """Names in "Products you use yourself" that aren't a PI product (P1 and up), as typed."""
    return [n for n, _ in keep_amounts(s)
            if pi.by_name.get(n.strip().lower()) is None or pi.tier(pi.by_name[n.strip().lower()]) < 1]


def buy_costs(pi: PIData, s: Settings, books: Dict[int, dict], dropoff: str,
              local: bool = True, origin: Optional[str] = None) -> Dict[int, Dict[str, float]]:
    """What the planner pays per unit for a bought P1-P3 input at the drop-off, per buy channel: each
    market has its own price and (demand.buy_limits) its own volume. Empty for own production only."""
    if not s.buy_inputs:
        return {}
    routes = carrier.routes_cached()
    costs = {}
    for t in pi.items:
        if not 1 <= pi.tier(t) <= 3:
            continue
        ch = buy_channels(pi, s, books, t, dropoff, routes, local, origin)
        if ch:
            costs[t] = ch
    return costs


def compare_table(pi: PIData, s: Settings, books: Dict[int, dict], dropoff: str, type_ids: List[int],
                  local: bool = True, origin: Optional[str] = None,
                  history: Optional[History] = None, units_per_day: Optional[Dict[int, float]] = None,
                  paid_legs: Iterable[str] = ()) -> List[dict]:
    """Net ISK per unit of each product per channel, for the plan's comparison table and the demand check's
    fallbacks. Like the solve's values, a courier channel priced per contract (#474) carries no courier cost on a leg
    the plan already ships a batch on (`paid_legs`, market keys such as "jita": `contract_paid_legs`): the plan pays
    that contract once, in its headline (`totals.contract_out_isk_per_day`), whatever else rides along. On any other
    per-contract leg the channel is only a fallback, and it carries the contract a batch of the product alone would
    pay: spread over one batch (`units_per_day` × ship_every_days) when known, else over a full contract as before;
    a channel the contract eats is left out."""
    routes = carrier.routes_cached()
    rows = []
    paid = set(paid_legs)
    for t in type_ids:
        ch = channel_values(pi, s, books, t, dropoff, routes, local, origin, history=history)
        ch = _with_contract_cost(pi, s, books, t, ch, origin or dropoff, routes, (units_per_day or {}).get(t), paid)
        best = max(ch, key=ch.get) if ch else None
        rows.append({"type_id": t, "item": pi.name(t), "tier": pi.tier(t), "volume": pi.volume(t),
                     "jita_buy": books.get(t, {}).get("jita_buy", 0.0),
                     "channels": {k: round(v, 2) for k, v in ch.items()}, "best": best})
    return rows


def contract_paid_legs(sell_plan: dict, routes: Optional[List[dict]] = None) -> set:
    """Market keys ("jita", "amarr", a coalition market) of the per-contract courier legs a sell plan ships a batch on:
    the plan pays that contract, so nothing else riding it costs a contract more (compare_table). A held batch still
    counts: the headline charges its leg's contracts from the solve all the same (it ships with a later batch). Only a
    batch no courier pays for (`unpaid`) is left out, because its income and contract are off the headline."""
    routes = routes if routes is not None else carrier.routes_cached()
    origin = sell_plan.get("origin") or sell_plan.get("dropoff") or ""
    out = set()
    for b in sell_plan.get("batches") or []:
        c = b.get("channel") or ""
        if b.get("unpaid") or not courier_channel(c):
            continue
        m = destinations.channel_market(c, routes)
        if carrier.per_contract(carrier.route(origin, m.system if m else carrier.JITA if c.startswith("jita")
                                              else carrier.AMARR, routes)):
            out.add(c.split("_", 1)[0])
    return out


def _with_contract_cost(pi: PIData, s: Settings, books: Dict[int, dict], t: int, ch: Dict[str, float], origin: str,
                        routes: List[dict], per_day: Optional[float], paid: set) -> Dict[str, float]:
    """`ch` with each per-contract courier channel's contract taken off per unit (see compare_table)."""
    out = {}
    b = books.get(t, {})
    qty = float(per_day or 0) * max(1.0, float(s.ship_every_days))
    for c, v in ch.items():
        r = None
        unit = b.get("jita_buy") or b.get(f"{c.split('_', 1)[0]}_buy") or 0.0
        if courier_channel(c) and c.split("_", 1)[0] not in paid:
            m = destinations.channel_market(c, routes)
            dest = m.system if m else carrier.JITA if c.startswith("jita") else carrier.AMARR
            r = carrier.route(origin, dest, routes)
            if carrier.per_contract(r) and qty > 0:   # the courier cheapest for this product's batch (#546)
                r = carrier.route(origin, dest, [x for x in carrier.routes_between(origin, dest, routes)
                                                 if carrier.per_contract(x)], qty * pi.volume(t), qty * unit)
        if carrier.per_contract(r):
            v -= (carrier.shipment_fee(r, qty * pi.volume(t), qty * unit) / qty if qty > 0
                  else carrier.courier_variable_per_unit(r, pi.volume(t), unit))
            if v <= 0:
                continue
        out[c] = v
    return out


def buyback_batch(bb: Optional[buyback_mod.Buyback], dropoff: str, net: float) -> dict:
    """What a buyback batch says: the buyback's name, where to contract it and to whom (#430)."""
    if not bb:
        return {}
    where = bb.location or dropoff
    if bb.site:
        how = (f"Paste the list at {bb.site}, then create an Item Exchange contract to {bb.assign_to} at {where} "
               f"with the reference it gives you.")
    else:
        how = (f"Create an Item Exchange contract to {bb.assign_to} at {where} for about {net:,.0f} ISK "
               f"({bb.rates()}), or the price your buyback quotes.")
    out = {"label": f"Buyback: {bb.name}",
           "buyback": {"name": bb.name, "location": where, "site": bb.site, "own": bb.own, "rates": bb.rates()},
           "contract": {"type": "Item Exchange", "assign_to": bb.assign_to, "location": where, "site": bb.site,
                        "price": round(net), "how": how}}
    here = (dropoff or "").casefold()
    if bb.location and here and not bb.location.casefold().startswith(here):
        out["note"] = f"Take it from {dropoff} to {bb.location} first: that trip isn't priced."
    return out


def batch_top_up(valued: dict, ships: dict, m3: float, collateral: float) -> float:
    """What a courier batch pays above its products' per-unit values: the fee of the courier it `ships` with, less the
    per-m³ part the values already carry for the courier they were `valued` with (carrier.route for a typical
    shipment, see channel_values). #546: the batch goes with the courier cheapest for its own size."""
    return max(0.0, carrier.shipment_fee(ships, m3, collateral) - carrier.courier_variable(valued, m3, collateral))


def contract_details(r: dict, origin: str, dest: str, m3: float, collateral: float) -> dict:
    """A courier batch's contract (#546): what to type in, per contract when the batch is split (`each`), and the
    courier's own expiration and days to complete."""
    p = carrier.route_provider(r)
    n = carrier.contracts_needed(r, m3, collateral)
    fee = carrier.shipment_fee(r, m3, collateral)
    expiration, completion = carrier.contract_terms(r)
    out = {"type": "Courier", "availability": "Private", "assign_to": carrier.assignee(r), "courier": p.name if p else "",
           "from": origin, "to": dest, "reward": round(fee), "collateral": round(collateral), "volume": round(m3, 1),
           "expiration": f"{expiration} days", "completion": f"{completion} days", "contracts_needed": n}
    if n > 1:
        out["each"] = {"reward": round(fee / n), "collateral": round(collateral / n), "volume": round(m3 / n, 1)}
    return out


def sell_plan(pi: PIData, s: Settings, books: Dict[int, dict], dropoff: str,
              units_per_day: Dict[int, float], per_day: bool = True, local: bool = True,
              origin: Optional[str] = None, origin_jumps: int = 0, self_haul: bool = False,
              history: Optional[History] = None, trip_note: bool = True,
              market_access: Optional[Dict[str, str]] = None, inbound_hubs: Iterable[str] = ()) -> dict:
    """Per shipment cycle (every `ship_every_days`): which products go where, with exact
    courier contract values. If a courier batch is too small to beat the minimum fee, those
    products fall back to their next-best channel. `history` as in channel_values: products whose
    sell order would pay best but has no evidence it sells are listed in `sell_order_fallback`.
    `trip_note=False` leaves the unpriced own-trip sentence off haul-it-yourself batches, for a page
    that says it once for everything (Operate, #370). `market_access` = destinations.access for the pilot's
    characters: a coalition-market batch says when docking access there isn't confirmed. `inbound_hubs` = hubs
    you fly to anyway for bought inputs, so selling there needs no trip of its own (#448)."""
    from . import haul
    routes = carrier.routes_cached()
    origin = origin or dropoff
    days = max(1.0, float(s.ship_every_days)) if per_day else 1.0
    fuel = haul.fuel_per_trip(s, dropoff)   # a jump freighter's isotopes per round trip: cash (#448)
    load = haul.capacity_m3(s, dropoff)
    per_item = {}
    fallback = []
    for t, q in units_per_day.items():
        if q <= 0:
            continue
        ch = channel_values(pi, s, books, t, dropoff, routes, local, origin, self_haul, history)
        if ch:
            per_item[t] = {"qty": q * days, "channels": ch, "charged": dict(ch)}
        if s.use_sell_orders and history is not None:
            unchecked = channel_values(pi, s, books, t, dropoff, routes, local, origin, self_haul)
            best = max(unchecked, key=unchecked.get) if unchecked else None
            if best and best.endswith("_sell") and best not in ch:
                hub = best.split("_")[0]
                fallback.append({"item": pi.name(t), "market": HUB_MARKETS[hub],
                                 "reason": sell_order_gap(books.get(t, {}), history, t, hub)})

    # Your own trip is charged per round trip, as in the solve (#448): a hub's batch goes on a trip only when
    # what it gains over each product's next-best channel pays for the trip, so a product the solve valued at a
    # home buyer isn't sent on a 40-jump trip for a slightly better Jita price. Proceeds stay what the buyer pays.
    choice = {t: max(v["charged"], key=v["charged"].get) for t, v in per_item.items()}
    if self_haul or s.use_self_haul:
        _one_hub(choice, per_item, extra_trip_isk(s))
        _trips_pay(choice, per_item, pi, haul.trip_isk(s, dropoff), load, set(inbound_hubs))

    def top_up(dest_key: str, dest: str, ch: Dict[int, str]) -> float:
        """What a courier batch costs above the per-unit values: a minimum fee, or the part of a flat price per
        contract (a jump freighter's) that a smaller batch than a full contract doesn't spread (0: none)."""
        r = carrier.route(origin, dest, routes)
        members = [t for t, c in ch.items() if c.split("_", 1)[0] == dest_key and not c.endswith("_self")]
        if not r or not members or origin == HUB_SYSTEMS.get(dest_key, dest):
            return 0.0
        m3 = sum(per_item[t]["qty"] * pi.volume(t) for t in members)
        coll = sum(per_item[t]["qty"] * books.get(t, {}).get("jita_buy", 0.0) for t in members)
        return batch_top_up(r, carrier.route(origin, dest, routes, m3, coll), m3, coll)

    def plan_net(ch: Dict[int, str]) -> float:
        return (sum(per_item[t]["qty"] * per_item[t]["charged"][c] for t, c in ch.items())
                - sum(top_up(k, d, ch) for k, d in courier_dests(routes)))

    for _ in range(3):  # re-check courier batches against the minimum fee
        changed = False
        for dest_key, dest in courier_dests(routes):
            if top_up(dest_key, dest, choice) <= 0:
                continue
            moved = dict(choice)
            for t, c in choice.items():
                if c.split("_", 1)[0] != dest_key or c.endswith("_self"):
                    continue
                others = {k: v for k, v in per_item[t]["charged"].items() if k.split("_", 1)[0] != dest_key}
                if others:
                    moved[t] = max(others, key=others.get)
            # Move the batch only when the whole plan nets more that way, the other batch's own fee included: two
            # hubs that each cost more than their batch never swap back and forth, and the planned hub stays.
            if moved != choice and plan_net(moved) > plan_net(choice):
                choice, changed = moved, True
        if not changed:
            break

    groups = defaultdict(list)
    for t, c in choice.items():
        groups[c].append(t)
    batches = []
    total = 0.0
    for c, members in sorted(groups.items()):
        qty = {pi.name(t): per_item[t]["qty"] for t in members}
        m3 = sum(per_item[t]["qty"] * pi.volume(t) for t in members)
        jita_value = sum(per_item[t]["qty"] * books.get(t, {}).get("jita_buy", 0.0) for t in members)
        net = sum(per_item[t]["qty"] * per_item[t]["channels"][c] for t in members)
        coalition = destinations.channel_market(c, routes)
        batch = {"channel": c, "label": label(c, dropoff), "speed": speed(c, dropoff), "items": qty,
                 "m3": round(m3, 1), "jita_value": round(jita_value), "paste": carrier.paste_list(qty)}
        if c.endswith("_sell"):
            hub = c.split("_")[0]
            rows = []
            for t in members:
                others = [v for k, v in per_item[t]["channels"].items() if not k.endswith("_sell")]
                rows.append({"item": pi.name(t), "list_price": round(books.get(t, {}).get(f"{hub}_sell", 0.0), 2),
                             "net": round(per_item[t]["channels"][c], 2),
                             "instant": round(max(others), 2) if others else None})
            # `days` (how long the listed orders take to sell) comes from the demand check
            batch["sell_orders"] = {"market": HUB_MARKETS[hub], "sales_tax_pct": s.sales_tax_pct,
                                    "broker_fee_pct": broker_pct(s, hub), "items": rows, "days": None}
        if c == "local_buy":
            batch.update(location_unverified=True, note=HOME_SALE_NOTE)
        if c.endswith("_self"):
            # Only point at a courier pickup that courier_origin actually found within reach of this hangar.
            via = (f" (or move it to the {carrier.pickup_name(origin)} pickup in {origin}, {origin_jumps} jumps, and courier it from there)"
                   if origin != dropoff and origin in carrier.courier_origins() else "")
            isotopes = fuel.get(c.split("_", 1)[0], 0.0) * max(1, math.ceil(m3 / load))
            net -= isotopes
            if isotopes:
                batch["fuel_isk"] = round(isotopes)
            batch.update(note=f"Haul it to {'Jita' if c.startswith('jita') else 'Amarr'} "
                              f"yourself{via}, then sell."
                              + ((" Proceeds are after the jump freighter's isotopes, before your trip time and "
                                  "its loss risk." if isotopes else
                                  " Proceeds are before your own trip and its loss risk.") if trip_note else ""))
        elif courier_channel(c) and origin not in HUB_SYSTEMS.values():
            dest = coalition.system if coalition else carrier.JITA if c.startswith("jita") else carrier.AMARR
            valued = carrier.route(origin, dest, routes)
            r = carrier.route(origin, dest, routes, m3, jita_value)    # the courier cheapest for this batch (#546)
            batch["speed"] = carrier.speed_text(r) + (" + listing" if c.endswith("_sell") else "")
            if coalition:
                batch.update(market={"key": coalition.key, "system": coalition.system, "region": coalition.region,
                                     "access": (market_access or {}).get(coalition.key, "unknown")})
                if batch["market"]["access"] != "ok":
                    batch["note"] = (f"Docking access at the {coalition.system} market isn't confirmed for any of "
                                     f"your characters yet. You sell from the structure the courier delivers to, so "
                                     f"check you can dock there before you ship.")
            net -= batch_top_up(valued, r, m3, jita_value)
            batch.update(contract=contract_details(r, origin, dest, m3, jita_value))
            if origin != dropoff:
                batch["contract"]["move_first"] = (f"{carrier.route_provider(r).name if carrier.route_provider(r) else 'The courier'} doesn't pick up in {dropoff}: move it to {origin} first "
                                                   f"({origin_jumps} jumps), then create the contract there.")
        elif c == "buyback":
            batch.update(buyback_batch(buyback_for(s, local), dropoff, net))
        batch["net"] = round(net)
        if c.endswith("_self"):
            total += net
        elif net <= 0 or (batch.get("contract", {}).get("reward") and
                        batch["contract"]["reward"] > HOLD_SHARE * max(1.0, jita_value)):
            # The courier's fee takes more than HOLD_SHARE of this batch. When a few batches together bring it under
            # that (a minimum fee, a flat price per contract), hold it and ship it with a later one. When a bigger
            # batch doesn't help (the fee per m³ itself is high, #435), ship it if it still nets something. Otherwise
            # no courier pays for it: it isn't income (`unpaid`, left out of the plan's ISK by service.unpaid_off).
            dest = coalition.system if coalition else carrier.JITA if c.startswith("jita") else carrier.AMARR
            r = carrier.route(origin, dest, routes, m3, jita_value)
            fee = batch.get("contract", {}).get("reward") or 0.0
            gross = sum(per_item[t]["qty"] * per_item[t]["channels"][c] for t in members)   # before the top-up
            need = carrier.paying_m3(r, jita_value / m3, gross / m3, HOLD_SHARE, HOLD_MAX_BATCHES * m3) \
                if r and m3 > 0 else None
            who = carrier.route_provider(r).name if carrier.route_provider(r) else "the courier"
            share = f"{fee / max(1.0, jita_value):.0%} of what the batch is worth"
            if need:
                what = "minimum fee" if r and r.get("per_m3") else "price per contract"
                batch["hold"] = True
                batch["note"] = (f"Too small for {who}'s {what} ({fmt.isk(fee)}): keep it in the hangar and ship it "
                                 f"once you have about {need:,.0f} m³ of it.")
                # #546: it ships every `ships_every` batches, so its contract is paid once per shipment: per batch,
                # the shipment's fee spread over its batches (service.held_contracts_off charges that, not `fee`)
                k = max(1, math.ceil(need / m3))
                big = carrier.route(origin, dest, routes, k * m3, k * jita_value)
                batch["ships_every"] = k
                if carrier.per_contract(r):   # the solve charged it a contract per batch (#474)
                    batch["contract_per_batch"] = round(carrier.shipment_fee(big, k * m3, k * jita_value) / k)
            elif net > 0:
                total += net
                batch["note"] = (f"{who}'s fee takes {share}, and a bigger batch wouldn't change that: sell these "
                                 f"another way if you can.")
            else:
                batch.update(hold=True, unpaid=True)
                worth = "more than the batch is worth" if fee >= jita_value else share
                batch["note"] = (f"No courier pays for this batch: {who} charges {fmt.isk(fee)} to take it from "
                                 f"{origin} to {carrier.MARKET_HUBS.get(dest, {}).get('label', dest)}, {worth}, and "
                                 f"not even {HOLD_MAX_BATCHES} batches together would make a contract pay. "
                                 f"It isn't counted as income.")
        else:
            total += net
        batches.append(batch)
    batches.sort(key=lambda b: -b["net"])
    unsellable = [pi.name(t) for t in units_per_day if t not in per_item and units_per_day[t] > 0]
    return {"every_days": days, "batches": batches, "net_per_cycle": round(total),
            "net_per_day": round(total / days), "dropoff": dropoff, "origin": origin,
            "origin_jumps": origin_jumps, "unsellable": unsellable,
            "sell_order_fallback": sorted(fallback, key=lambda r: r["item"])}
