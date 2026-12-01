"""Suggestion engine: which DalShooth templates to place on which planets, for whom.

Two stages so the live sliders stay fast:

1. Pooled integer program over (planet, template) pairs. n[j] = how many of your
   characters place template j on that planet. Factories get a utilisation
   z[j] in [0, n[j]]. Item flows must balance: inputs come from your own colonies or are
   bought (P1-P3, at Jita, Amarr or the home market), leftovers are sold. A factory runs no faster
   than its launchpad/storage can buffer for one extractor cycle, so it needs one restock per
   cycle at most.

       maximise  sold value - customs tax - bought inputs
                 - w_m3 * m3/day moved - w_sys * character-system stops - w_jump * gate jumps
                 - w_fac * factories

   Stops and jumps are the characters' visit rounds from the drop-off (`_travel`).

2. Assign the colonies to characters: keep colonies that already exist, keep
   factory chains (factory + its miners) on one character where possible, and
   keep each character in as few and as near systems as possible (`_tighten`). Any goods that still have
   to move between characters are listed as transfers: a character's own output
   feeds its own factories first, so characters never swap the same goods.
   Stage 1 has no characters, so transfers aren't priced there; with teamwork,
   stage 2 only decides who runs what, so fewer transfers cost no ISK.
"""
from __future__ import annotations

import copy
import os
import tempfile
import time
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

import pulp

from ..settings import Settings, time_weights
from ..intel import area as area_mod
from ..intel import richness as rich
from ..static_data import dalshooth, carrier
from ..static_data.pi_rules import HIGH_TECH_PLANETS, PLANET_TYPES
from ..static_data.sde_loader import PIData
from . import economics as eco
from . import compare, dropouts, notices, operate, routing, selling, setups, skills, upkeep

NO_WHOLE_PLAN = ("The planner couldn't find a whole plan for these answers within its search. Try again, or make "
                 "the plan simpler: fewer products, a lower tier or a smaller area.")
NO_CHARACTERS = ("No character is included in this plan. Include one under Characters in this plan, at the top of "
                 "the page.")
NO_FIT = "No templates fit the planets in your area. Allow more systems or more jumps from the drop-off."
# #546: a courier leg whose real fee comes out more than this share above what the solve charged is re-priced, and
# the plan solved again (at most REPRICE_ROUNDS times) when it no longer pays at the real fees.
REPRICE_TOLERANCE = 0.01
REPRICE_ROUNDS = 2
MINER_CCU = 4  # DalShooth nullsec miners fit a level-4 command center (lowsec miners need 5)
BUFFER_HEADROOM = 0.99  # factories are planned to fill at most 99% of their space in one cycle
# A bought input that only tops up your own production by less than this share of what the factories use of
# it isn't bought: a buy order and a courier leg for a sliver. The factories it fed run that much slower.
TOP_UP_MIN_SHARE = 0.02


# Search steps per solve (see _solve); the time limit only guards against a stuck solver.
SOLVER_MAX_NODES = 1000
SOLVER_SAFETY_SECONDS = 30
SOLVER_GAP = 0.002   # stop once the plan is proven within 0.2% of the best possible
MARKET = -1  # producer index of inputs bought on the market, in the feeder links
BuyCosts = Dict[int, Dict[str, float]]   # item -> {buy channel (selling.buy_channels): ISK per unit at the drop-off}
BuyCaps = Dict[int, Dict[str, float]]    # item -> {market (jita, amarr, home): units/day it can supply}


def market_of(channel: str) -> str:
    """The market a buy channel buys in: jita, amarr or home."""
    return "home" if channel.startswith("local") else channel.split("_")[0]


def capital_days(s: Settings) -> float:
    """How long ISK spent on inputs stays tied up: bought for one extractor cycle, paid back when the
    products are sold with the next batch."""
    return max(1.0, float(s.cycle_days)) + max(1.0, float(s.ship_every_days))

def _factory_planets(sys: dict, max_tier: int = 2) -> set:
    """Every planet of a system that can host a factory (any type but Shattered and Unknown).

    A factory uses no planet resources, so each P2-P4 factory is solved as one count per system and placed on
    these planets afterwards: offering them all costs the search nothing, and every tier gets the same room. (P2
    once kept two representative planets, which capped a P2 plan at two factories per system, so
    "Up to P2" could earn less than an "Up to P3" plan made of P2 factories only.) P4 factories then use only the
    high-tech planets among them."""
    return {p["planet_id"] for p in sys["planets"] if p["type"] not in ("Shattered", "Unknown")}


def existing_product(pi: PIData, col: dict) -> Optional[int]:
    best, best_tier = None, -1
    for pin in col.get("pins", []):
        sid = pin.get("schematic_id")
        if sid and sid in pi.schematics:
            out = pi.schematics[sid].output
            if pi.tier(out) > best_tier:
                best, best_tier = out, pi.tier(out)
    if best is None:
        for pin in col.get("pins", []):
            ex = pin.get("extractor_details") or {}
            if ex.get("product_type_id"):
                return ex["product_type_id"]
    return best


def resolve_hub(area: dict, s: Settings, systems: Dict[int, dict], overrides: dict) -> Optional[dict]:
    """The hub is where products are dropped off for selling. Auto mode prefers a courier
    courier/buyback location close to the selected space; otherwise the best PI spot."""
    if s.home_system:
        return area_mod.system_by_name(area, s.home_system)
    if s.hub_system:
        hub = area_mod.system_by_name(area, s.hub_system)
        if hub:
            return hub
    sub = {"systems": {str(k): {**v, "neighbours": [n for n in v["neighbours"] if n in systems]}
                       for k, v in systems.items()}}
    best_pi = area_mod.suggest_hub(sub, overrides)
    courier_hubs = [area_mod.system_by_name(area, n) for n in carrier.courier_origins()]
    courier_hubs = [h for h in courier_hubs if h]
    if courier_hubs and best_pi:
        dist = area_mod.jumps_from(area, best_pi["system_id"])
        near = [h for h in courier_hubs if dist.get(h["system_id"], 99) <= 3]
        if near:
            return min(near, key=lambda h: dist.get(h["system_id"], 99))
    return best_pi


# ----------------------------------------------------------------------------- stage 1
def _solve(pi: PIData, s: Settings, systems: Dict[int, dict], hub_id: int, area: dict,
           n_chars: int, total_slots: int, max_slots: int, slots_by_ccu: Dict[int, int],
           prices: Dict[int, float],
           templates: List[dict], overrides: dict, head_yield: float, characters: List[dict],
           buy: BuyCosts, buy_cap: BuyCaps, sell_channels: Optional[Dict[int, Dict[str, float]]] = None,
           drop: frozenset = frozenset()):
    """`drop`: products (lower-case names) no factory candidate may make: chains a first plan couldn't keep (`plan`)."""
    dist = area_mod.jumps_from(area, hub_id)
    scope = {sid: sys for sid, sys in systems.items() if dist.get(sid, 999) <= s.max_jumps}
    black = {b.lower() for b in s.product_blacklist}
    # `per_planet` limits your MINERS on one planet: miners there share its deposits (`stack`). Factories use no
    # deposits, so they may fill a planet up to EVE's own rule, one colony per character (#520).
    per_planet_cap = max(1, min(int(s.per_planet), n_chars))
    stack = max(0.0, min(1.0, s.stack_yield_pct / 100.0))
    poco = skills.customs_rates(characters)
    planets: Dict[int, dict] = {}
    # A miner is a (planet, template) pair: its output depends on that planet's richness. A factory uses no
    # planet resources, so it is the same candidate on every planet of a system that may host it: one
    # variable per (system, template) counts its copies there, and `_place_factories` puts them on planets
    # after the solve. `sites[j]` = (system, planets the factory may use); miners have a planet id in cands.
    cands: List[Tuple[Optional[int], setups.Setup, int]] = []
    sites: Dict[int, Tuple[int, List[int]]] = {}
    fac_sites: Dict[int, Dict[str, List[int]]] = {}    # system -> {"all": factory planets, "ht": high-tech ones}
    cache: Dict[Tuple, List[Tuple[setups.Setup, int]]] = {}
    fac_cache: Dict[Tuple[bool, bool], List[setups.Setup]] = {}
    for sid, sys in scope.items():
        fac_ok = _factory_planets(sys, s.max_tier)
        for p in sys["planets"]:
            r = rich.richness(p["planet_id"], sys["security"], overrides)
            planets[p["planet_id"]] = {**p, "system_id": sid, "system": sys["name"],
                                       "security": sys["security"], "richness": r}
            key = (p["type"], round(r, 2), sys["security"] < 0)
            if key not in cache:
                rate = setups.head_rate(head_yield, r, s.cycle_days)
                base = setups.for_planet(pi, p["type"], rate, templates, sys["security"],
                                         s.max_tier, False, black)
                # More of your colonies extracting the same P0 on one planet share its deposits:
                # copy k of a miner yields stack^k of the first.
                opts = []
                for st in base:
                    for k in range(per_planet_cap):
                        opts.append((setups.with_yield(pi, st, rate * stack ** k) if k else st, k))
                cache[key] = opts
            cands += [(p["planet_id"], st, k) for st, k in cache[key]]
        fac_planets = sorted(pid for pid in fac_ok if planets.get(pid, {}).get("type") not in ("Shattered", "Unknown", None))
        ht_planets = [pid for pid in fac_planets if planets[pid]["type"] in HIGH_TECH_PLANETS]
        if not fac_planets or s.max_tier < 2:
            continue
        fac_sites[sid] = {"all": fac_planets, "ht": ht_planets}
        # Factory setups depend only on whether a high-tech planet (P4) is available.
        fkey = (bool(ht_planets), bool(set(fac_planets) - set(ht_planets)))
        if fkey not in fac_cache:
            ptype = planets[ht_planets[0]]["type"] if ht_planets else planets[fac_planets[0]]["type"]
            fac_cache[fkey] = [st for st in setups.factories(pi, ptype, templates, s.max_tier)
                               if pi.name(st.product).lower() not in black | drop]
        for st in fac_cache[fkey]:
            j = len(cands)
            cands.append((None, st, 0))
            sites[j] = (sid, ht_planets if pi.tier(st.product) == 4 else fac_planets)
    if not cands:
        return None, planets, scope, {}, NO_FIT, {}, {}, {}

    w = time_weights(s)
    per_planet = per_planet_cap         # your miners on one planet (the setting)
    per_char = max(1, n_chars)          # all your colonies on one planet: one per character
    prob = pulp.LpProblem("pi", pulp.LpMaximize)
    cap_j = {j: 1 if st.kind == "miner" else per_char * len(sites[j][1]) for j, (_, st, _) in enumerate(cands)}
    n = {j: pulp.LpVariable(f"n{j}", lowBound=0, upBound=cap_j[j], cat="Integer")
         for j, (_, st, _) in enumerate(cands)}
    z = {j: pulp.LpVariable(f"z{j}", lowBound=0, upBound=cap_j[j])
         for j, (_, st, _) in enumerate(cands) if st.scalable}
    sys_of = {j: (sites[j][0] if pid is None else planets[pid]["system_id"]) for j, (pid, _, _) in enumerate(cands)}
    first_copy = {}
    for j, (pid, st, k) in enumerate(cands):
        if st.kind == "miner":
            if k == 0:
                first_copy[(pid, st.product)] = j
            else:  # a shared-deposit copy only after the full-yield one
                prob += n[j] <= n[first_copy[(pid, st.product)]]
    y = {sid: pulp.LpVariable(f"y{sid}", cat="Binary") for sid in scope}
    use = {j: (z[j] if j in z else n[j]) for j in n}

    cycle = max(0.0, float(s.cycle_days))

    def room(st: setups.Setup) -> float:
        # a little headroom so the rounded per-day flows shown on the plan still pass upkeep's check
        return upkeep.plan_capacity(st.layout) * BUFFER_HEADROOM

    produced, consumed = defaultdict(list), defaultdict(list)
    tax, m3, fac = [], [], []
    by_planet, by_system = defaultdict(list), defaultdict(list)
    tight = defaultdict(list)    # system -> (extra rounds a day, colony count) of colonies needing a visit early
    for j, (pid, st, _) in enumerate(cands):
        u = use[j]
        if j in z:
            prob += z[j] <= n[j]
            # One restock per extractor cycle: the launchpad/storage space must hold a full cycle of
            # inputs (and of the products made meanwhile), so run the factory no faster than that.
            per_cycle = max(eco.m3(pi, st.inputs), eco.m3(pi, st.out)) * cycle
            if per_cycle > room(st):
                prob += per_cycle * z[j] <= room(st) * n[j]
        for t, q in st.out.items():
            produced[t].append(q * u)
        for t, q in st.inputs.items():
            consumed[t].append(q * u)
        rate = poco.get(sys_of[j])
        tax.append((eco.export_tax(pi, s, st.out, rate) + eco.import_tax(pi, s, st.inputs, rate)) * u)
        m3.append((eco.m3(pi, st.out) + eco.m3(pi, st.inputs)) * u)
        if pid is not None:
            by_planet[pid].append(n[j])
        by_system[sys_of[j]].append(n[j])
        # a colony whose storage fills, or whose factory runs out, before the batch is picked up brings its
        # character there sooner (compare.visit_every_days); the solve slows a factory to one extractor cycle
        fill = upkeep.setup_fill_days(pi, st)
        if fill is not None:
            # `_travel` charges one early round per system and rhythm: rhythms to the half day (rounded down, never
            # fewer rounds than a colony needs) keep that a handful of rows per system
            fill = (max(fill, cycle) if st.inputs else fill) // 0.5 * 0.5
        sooner = 1 / compare.visit_every_days(s, [fill]) - 1 / compare.visit_every_days(s)
        if j in z:   # restocked once per visit, at its own rhythm (compare.restocks_per_week, #497)
            fac.append(n[j] / compare.visit_every_days(s, [fill]))
        if sooner > 1e-9:
            tight[sys_of[j]].append((sooner, n[j]))

    # Inputs bought on the market, delivered to the drop-off. Never more than the factories use: the
    # planner doesn't trade, it only fills what your own colonies don't make.
    # One variable per market channel: each market has its own price and its own limit.
    via = {(t, ch): pulp.LpVariable(f"b{t}_{ch}", lowBound=0)
           for t in consumed for ch, cost in (buy.get(t) or {}).items() if cost > 0}
    bought = {}
    for (t, ch), v in via.items():
        bought.setdefault(t, []).append(v)
    bought = {t: pulp.lpSum(vs) for t, vs in bought.items()}
    for t, v in bought.items():
        prob += v <= pulp.lpSum(consumed[t])
    for (t, ch), v in via.items():
        cap = (buy_cap.get(t) or {}).get(market_of(ch))
        if cap is not None:
            same = [w for (u, c), w in via.items() if u == t and market_of(c) == market_of(ch)]
            if same[0] is v:    # one limit per market, shared by its instant buys and buy orders
                prob += pulp.lpSum(same) <= cap
    sold = {}
    for t in set(produced) | set(consumed):
        v = pulp.LpVariable(f"s{t}", lowBound=0)
        prob += v == pulp.lpSum(produced.get(t, [])) + (bought[t] if t in bought else 0) \
            - pulp.lpSum(consumed.get(t, []))
        sold[t] = v
    # #509: products you use yourself. Up to what you use (units a day), what's left of one is kept, at what buying it
    # would cost you (selling.keep_values); only the rest (`market`) goes to the selling channels. Never bought to keep:
    # bought inputs stay within what the factories use.
    kept_vars, market = {}, dict(sold)
    for t, (cap, value) in (getattr(s, "keep", None) or {}).items():
        if t in sold and cap > 0:
            k = pulp.LpVariable(f"k{t}", lowBound=0, upBound=cap)
            prob += k <= sold[t]
            kept_vars[t] = (k, value)
            market[t] = sold[t] - k
    spend = pulp.lpSum(buy[t][ch] * v for (t, ch), v in via.items())
    if bought and s.input_budget_isk > 0:
        prob += spend * capital_days(s) <= float(s.input_budget_isk)
    # Your own trip to Jita / Amarr (#386), charged per round trip (#448): one trip costs its time and a jump
    # freighter's isotopes whether it carries 20,000 m³ or a full load, so each hub gets a whole number of trips
    # (`trips`), at least enough loads for the products sold there and for the inputs bought there. A product
    # whose best channel is your own trip is split between that hub and its best other channel, so a trip that
    # doesn't pay for itself sends the products elsewhere. Only the objective pays it: income and spending shown
    # on the plan stay market prices (isotopes come off later, as cash: service.py).
    # A courier route priced per contract (#474: a jump freighter's flat price, a public courier's tier) is charged
    # the same way: a whole number of contracts per batch on that leg ("out_<market>" for products, "in_<hub>" for
    # bought inputs), each at its price, so a batch too small to pay for a contract goes another way or isn't made.
    # Those channels' values carry no courier cost (selling.channel_values / buy_channels, carrier.unit_cost).
    own_trips = w.get("self_haul_trips") or {}
    contract_legs = w.get("contract_legs") or {}
    legs = {**own_trips, **contract_legs}
    days = max(1.0, float(s.ship_every_days))

    def leg_out(c: str) -> Optional[str]:
        if c.endswith("_self"):
            return c.split("_", 1)[0] if c.split("_", 1)[0] in own_trips else None
        k = "out_" + c.split("_", 1)[0]
        return k if k in contract_legs and selling.courier_channel(c) else None

    def leg_in(c: str) -> Optional[str]:
        if c.endswith("_self"):
            return c.split("_", 1)[0] if c.split("_", 1)[0] in own_trips else None
        k = "in_" + market_of(c)
        return k if k in contract_legs else None

    worth, hub_out, hub_in, hub_coll = [], defaultdict(list), defaultdict(list), defaultdict(list)
    splits = {}   # product -> ([(value, part)], rest value, rest), for products a contract leg could carry
    worth += [value * k for k, value in kept_vars.values()]
    # #515: buyers take only so much of a product a day (demand.volume_caps, set by the demand re-plan): the units
    # above that cap earn its next-best buyer's value, not the quoted one. One penalty per product, whatever channel.
    for t, (cap, alt) in (getattr(s, "sell_caps", None) or {}).items():
        lost = prices.get(t, 0.0) - alt
        if t in market and lost > 0:
            excess = pulp.LpVariable(f"x{t}", lowBound=0)
            prob += excess >= market[t] - cap
            worth.append(-lost * excess)
    for t, v in market.items():
        ch = (sell_channels or {}).get(t) or {}
        on_leg: Dict[str, float] = {}
        for c, val in ch.items():
            k = leg_out(c)
            if k:
                on_leg[k] = max(on_leg.get(k, val), val)
        if not on_leg:
            worth.append(prices.get(t, 0.0) * v)
            continue
        split = []
        for hub, val in on_leg.items():
            part = pulp.LpVariable(f"o{t}_{hub}", lowBound=0)
            split.append((val, part))
            worth.append(val * part)
            hub_out[hub].append(pi.volume(t) * part)
            hub_coll[hub].append(val * part)
        rest = pulp.LpVariable(f"r{t}", lowBound=0)
        rest_value = max((val for c, val in ch.items() if not leg_out(c)), default=0.0)
        worth.append(rest_value * rest)
        prob += pulp.lpSum(p for _, p in split) + rest == v
        if any(k in contract_legs for k in on_leg):
            splits[t] = (split, rest_value, rest)
    for (t, ch), v in via.items():
        k = leg_in(ch)
        if k:
            hub_in[k].append(pi.volume(t) * v)
            hub_coll[k].append(buy[t][ch] * v)
    trip_cost, contract_n = [], {}
    for hub in sorted(set(hub_out) | set(hub_in)):
        # A contract leg offers several contracts (#546, carrier.contract_options: each courier's ship classes and
        # collateral steps), a whole number of each; an own trip is one kind. "trips_<leg>" is the first kind.
        kinds = legs[hub].get("options") or [legs[hub]]
        n_kind = [pulp.LpVariable(f"trips_{hub}" + (f"_{i}" if i else ""), lowBound=0, cat="Integer")
                  for i in range(len(kinds))]
        room = pulp.lpSum(n * float(o["load"]) for n, o in zip(n_kind, kinds))
        prob += room >= days * pulp.lpSum(hub_out[hub])
        prob += room >= days * pulp.lpSum(hub_in[hub])
        if all(float(o.get("max_collateral") or 0) > 0 for o in kinds):
            prob += (pulp.lpSum(n * float(o["max_collateral"]) for n, o in zip(n_kind, kinds))
                     >= days * pulp.lpSum(hub_coll[hub]))
        trip_cost.append(pulp.lpSum(n * float(o["isk"]) for n, o in zip(n_kind, kinds)) / days)
        if hub in contract_legs:
            contract_n[hub] = list(zip(n_kind, kinds))
    travel, loads = _travel(prob, w, dist, scope, y, by_planet, by_system, tight, n_chars, max_slots, per_planet)
    # Hauling beyond the load each character's round carries anyway (compare.HAULER_LOAD_M3, #497)
    haul_extra = pulp.LpVariable("haul_extra", lowBound=0)
    prob += haul_extra >= pulp.lpSum(m3) - w["free_m3_per_visit"] * loads
    # The round trip to a courier pickup a few gates from the drop-off (#475): products that go by courier out to it,
    # couriered inputs collected there, a whole number of round trips per batch in the self-haul ship's loads.
    stage = w.get("stage_trip") or {}
    if stage:
        def by_courier(ch: Dict[str, float]) -> bool:
            best = max(ch, key=ch.get) if ch else ""
            return selling.courier_channel(best)
        stage_out = [pi.volume(t) * v for t, v in market.items() if by_courier((sell_channels or {}).get(t) or {})]
        stage_in = [pi.volume(t) * v for (t, ch), v in via.items()
                    if market_of(ch) in ("jita", "amarr") and not ch.endswith("_self")]
        if stage_out or stage_in:
            n_stage = pulp.LpVariable("trips_stage", lowBound=0, cat="Integer")
            prob += n_stage * float(stage["load"]) >= days * pulp.lpSum(stage_out)
            prob += n_stage * float(stage["load"]) >= days * pulp.lpSum(stage_in)
            trip_cost.append(stage["isk"] / days * n_stage)
    keep = 1.0  # values are already net of taxes, courier and buyback cuts
    prob += (pulp.lpSum(worth) * keep
             - spend - pulp.lpSum(trip_cost) - pulp.lpSum(tax) - w["isk_per_m3"] * haul_extra
             - travel
             - w["isk_per_restock"] * pulp.lpSum(fac)
             - (w["isk_per_colony"] + 1.0) * pulp.lpSum(n.values()))  # pickups; +1: never place a colony that adds nothing
    for vars_ in by_planet.values():   # miners only: factories are counted per system
        prob += pulp.lpSum(vars_) <= per_planet
    # The factories of a system fit on its planets exactly when they fit in the room the miners leave, one colony
    # per character on a planet: P4 factories on the high-tech planets, all factories on the planets that may host
    # one. (The high-tech planets are among those, so these two counts are all it takes; `_place_factories` then
    # always fits.)
    # A factory on a planet beyond `per_planet` of yours needs one more character there (one colony each), so
    # stage 2 spreads characters over more systems: between plans that earn the same, prefer the one that stacks
    # fewer factories (`stacked`, 1 ISK a day each, like the +1 on colonies).
    fac_in = defaultdict(lambda: {"all": [], "ht": []})
    for j, (sid, elig) in sites.items():
        fac_in[sid]["all"].append(n[j])
        if pi.tier(cands[j][1].product) == 4:
            fac_in[sid]["ht"].append(n[j])
    stacked = []
    for sid, groups in fac_in.items():
        for kind in ("all", "ht"):
            if groups[kind]:
                room_left = [per_char - pulp.lpSum(by_planet.get(pid, [])) for pid in fac_sites[sid][kind]]
                prob += pulp.lpSum(groups[kind]) <= pulp.lpSum(room_left)
                if per_char > per_planet:
                    over = pulp.LpVariable(f"stack_{kind}{sid}", lowBound=0)
                    spare = [per_planet - pulp.lpSum(by_planet.get(pid, [])) for pid in fac_sites[sid][kind]]
                    prob += pulp.lpSum(groups[kind]) <= pulp.lpSum(spare) + over
                    stacked.append(over)
    if stacked:
        prob.setObjective(prob.objective - pulp.lpSum(stacked))
    for sid, vars_ in by_system.items():
        prob += pulp.lpSum(vars_) <= per_char * len(scope[sid]["planets"]) * y[sid]
    prob += pulp.lpSum(n.values()) <= total_slots
    for lvl in sorted({st.min_ccu for _, st, _ in cands}):
        # colonies needing at least this CCU level must fit in the slots of characters that have it
        cap = sum(v for c, v in slots_by_ccu.items() if c >= lvl)
        prob += pulp.lpSum(n[j] for j, (_, st, _) in enumerate(cands) if st.min_ccu >= lvl) <= cap
    if not s.cross_character and z:
        # Each factory plus everything feeding it must fit in one character's slots.
        typical = defaultdict(list)
        for _, st, _ in cands:
            for t, q in st.out.items():
                typical[t].append(q)
        avg_out = {t: sum(v) / len(v) for t, v in typical.items()}
        feeders = []
        for j in z:
            st = cands[j][1]
            need = sum(q / avg_out[t] for t, q in st.inputs.items() if avg_out.get(t))
            feeders.append(need * z[j])
        # bought inputs need no feeder colony
        supplied = pulp.lpSum(v / avg_out[t] for t, v in bought.items() if avg_out.get(t))
        prob += pulp.lpSum(feeders) - supplied <= (max_slots - 1) * pulp.lpSum(n[j] for j in z)
    if s.max_systems > 0:
        prob += pulp.lpSum(y.values()) <= s.max_systems

    # A node limit, not a clock, ends the search: the same inputs always give the same plan, however busy
    # the machine is. The plan is found early; the rest of a long search only proves it within SOLVER_GAP.
    # The time limit is a safety net that a normal solve never reaches; when it does, the plan says so (`timed_out`).
    limit = max(SOLVER_SAFETY_SECONDS, int(s.solver_time_limit))
    with tempfile.TemporaryDirectory() as tmp:
        log = os.path.join(tmp, "cbc.log")
        status = prob.solve(pulp.PULP_CBC_CMD(msg=False, maxNodes=SOLVER_MAX_NODES, threads=1, gapRel=SOLVER_GAP,
                                              timeLimit=limit, logPath=log))
        timed_out = cbc_timed_out(log)
    if prob.objective is None or pulp.value(prob.objective) is None:
        return None, planets, scope, {}, f"Solver: {pulp.LpStatus[status]}", {}, {}, {"timed_out": timed_out}
    if not whole_solution(prob):
        return None, planets, scope, {}, NO_WHOLE_PLAN, {}, {}, {"timed_out": timed_out}
    instances = []
    for j, (pid, st, share) in enumerate(cands):
        k = int(round(n[j].value() or 0))
        if k <= 0:
            continue
        util = ((z[j].value() or 0.0) / k) if j in z else 1.0
        if util < 0.02:
            continue
        for _ in range(k):
            instances.append({"planet_id": pid, "setup": st, "util": util, "share": share, "_site": sites.get(j)})
    _place_factories(instances, per_char, pi)
    sources: Dict[int, Dict[str, float]] = defaultdict(dict)
    for (t, ch), v in via.items():
        if (v.value() or 0.0) > 1e-6:
            sources[t][ch] = v.value()
    # #474: what each product a contract leg could carry earns as the solve split it (the leg, or its best other way),
    # and the contracts it pays for per day, by direction
    realized = {}
    for t, (split, rest_value, rest) in splits.items():
        q = pulp.value(market[t]) or 0.0
        if q > 1e-6:
            realized[t] = (sum(val * (p.value() or 0.0) for val, p in split) + rest_value * (rest.value() or 0.0)) / q
    # The solve chose among the leg's contracts (carrier.contract_charge), an approximation for choosing; the headline
    # charges what the batch it carries really pays with its cheapest courier, ship class and collateral step included.
    contracts = {"out": 0.0, "in": 0.0}
    gap = {}   # leg -> what its batch really pays over what the solve charged (> 1: the solve was too cheap)
    extra = 0.0   # ISK a day the real fees add to what the solve charged
    for k, chosen in contract_n.items():
        charged = sum(round(n.value() or 0.0) * float(o["isk"]) for n, o in chosen)
        if charged <= 0:
            continue
        fee = charged
        if contract_legs[k].get("routes"):
            m3 = days * (pulp.value(pulp.lpSum(hub_out[k] + hub_in[k])) or 0.0)
            coll = days * (pulp.value(pulp.lpSum(hub_coll[k])) or 0.0)
            fee = max(fee, carrier.leg_fee(contract_legs[k], m3, coll))
        if fee > charged * (1 + REPRICE_TOLERANCE):
            gap[k] = fee / charged
            extra += (fee - charged) / days
        contracts[k.split("_", 1)[0]] += fee / days
    rounds_bound = _rounds_cost_more(pi, s, w, cands, planets, dist, instances, prices, poco,
                                     max_slots, total_slots)
    return (instances, planets, scope, dict(sources), None, realized, contracts,
            {"rounds_bound": rounds_bound, "timed_out": timed_out, "contract_gap": gap,
             "loses_at_real_fees": bool(gap) and (pulp.value(prob.objective) or 0.0) - extra <= 0,
             "kept": {t: (k.value() or 0.0, value) for t, (k, value) in kept_vars.items() if (k.value() or 0.0) > 1e-6}})


def whole_solution(prob) -> bool:
    """Whether the solve ended with a whole-number plan. CBC can stop on its node limit before it finds one; pulp
    still says "Optimal" and hands back the relaxed answer: fractions of colonies and of courier contracts (which
    round to none and leave their fees unpaid), its objective at CBC's 1e50 "no solution" mark."""
    value = pulp.value(prob.objective)
    if value is None or abs(value) >= 1e40:
        return False
    return all(v.varValue is None or abs(v.varValue - round(v.varValue)) <= 1e-6
               for v in prob.variables() if v.cat == pulp.LpInteger)


def cbc_timed_out(log_path: str) -> bool:
    """Whether CBC itself stopped on its time limit, from its log ("Result - Stopped on time limit"). Not from the
    wall clock: writing the model and starting CBC count there, so a solve that ended on its node limit or proved
    optimal could look timed out on a busy server."""
    try:
        with open(log_path, errors="replace") as f:
            return any(line.startswith("Result - Stopped on time") for line in f)
    except OSError:
        return False


def _rounds_cost_more(pi: PIData, s: Settings, w: dict, cands: List[tuple], planets: Dict[int, dict],
                      dist: Dict[int, int], instances: List[dict], prices: Dict[int, float], poco: dict,
                      max_slots: int, total_slots: int) -> bool:
    """Whether slots stay empty because a round costs more than it earns: some miners the plan leaves out earn
    more than their hauling, yet in no system would one character's slots of the best of them (on planets the
    plan leaves free, sold as they are) pay for a stop there and the round trip from the drop-off at the visit
    rhythm. Cheap and approximate: it doesn't re-plan, so it can't tell what another rhythm would earn."""
    room = min(max_slots, total_slots - len(instances))
    if room <= 0 or w["isk_per_system"] <= 0:
        return False
    used = {x["planet_id"] for x in instances}
    best: Dict[int, Dict[int, float]] = defaultdict(dict)    # system -> free planet -> best miner's ISK/day
    for pid, st, k in cands:
        if pid is None or k or pid in used or st.inputs:
            continue
        sid = planets[pid]["system_id"]
        # its cargo rides along in the round's hauler load (compare.HAULER_LOAD_M3); its pickup counts with the stop
        value = (sum(prices.get(t, 0.0) * q for t, q in st.out.items())
                 - eco.export_tax(pi, s, st.out, poco.get(sid)))
        best[sid][pid] = max(value, best[sid].get(pid, value))
    pods = {sid: sorted((v for v in vals.values() if v > 0), reverse=True)[:room] for sid, vals in best.items()}
    return (any(pods.values())
            and all(sum(v) <= w["isk_per_system"] + w["isk_per_jump"] * 2 * dist[sid] + w["isk_per_colony"] * len(v)
                    for sid, v in pods.items()))


def _travel(prob, w: dict, dist: Dict[int, int], scope: Dict[int, dict], y: dict, by_planet: dict,
            by_system: dict, tight: dict, n_chars: int, max_slots: int, per_planet: int):
    """The characters' visit rounds as ISK a day for the objective (compare.travel_minutes at the goal's value),
    and the hauler loads they carry each round (one per character stop, below).

    Every character flies a round from the drop-off through the systems of its colonies, once per batch.
    Stage 1 has no characters yet, so it counts them from below (as a fraction: whole counts made the solve slower
    and its plans no better): a system holds at least as many characters as its fullest planet has colonies (one
    each: its miners on a planet, and its colonies spread evenly over its planets, as factories are counted per
    system, #520) and as its colonies fill whole characters' slots (`max_slots`).
    Each of them is charged a round trip from the drop-off to that system: exact for a character that stays in
    one system, more than it flies when it strings two systems on one round. A system with a colony that must
    be collected or restocked before the batch (`tight`: extra rounds a day, colony count) gets the extra rounds
    of its tightest colony, for one character, however many colonies share that rhythm (a yes/no per system and
    rhythm, a few rows per system).
    Stage 2 (`_tighten`) keeps each character in as few and as near systems as it can, and the plan's time
    estimate counts the real rounds. (Counting shared gates one by one made the solve about twice as slow
    without better plans.)

    Characters that fly together (`w["together"]`, #499) make one stop per system with colonies, whoever's they
    are, and one round trip to it from the drop-off; each of them still carries a load, so there are as many loads
    as characters with a colony (no more than the plan has colonies)."""
    if w.get("together"):
        loads = pulp.LpVariable("loads", lowBound=0, upBound=max(1, n_chars))
        prob += loads <= pulp.lpSum(v for vs in by_system.values() for v in vs)
        return (w["isk_per_system"] * pulp.lpSum(y.values())
                + w["isk_per_jump"] * pulp.lpSum(2 * dist[sid] * y[sid] for sid in scope)
                + _sooner(prob, w, dist, scope, tight, n_chars)), loads
    visits = {sid: pulp.LpVariable(f"v{sid}", lowBound=0, upBound=max(1, n_chars)) for sid in scope}
    for sid in scope:
        prob += visits[sid] >= y[sid]
        prob += visits[sid] * max_slots >= pulp.lpSum(by_system.get(sid, []))
        if 0 < len(scope[sid]["planets"]) < max_slots:   # fewer planets than slots: factories stack on them (#520)
            prob += visits[sid] * len(scope[sid]["planets"]) >= pulp.lpSum(by_system.get(sid, []))
        if per_planet > 1:   # with one miner per planet, y covers it
            for p in scope[sid]["planets"]:
                if by_planet.get(p["planet_id"]):
                    prob += visits[sid] >= pulp.lpSum(by_planet[p["planet_id"]])
    sooner = _sooner(prob, w, dist, scope, tight, n_chars)
    return (w["isk_per_system"] * pulp.lpSum(visits.values())
            + w["isk_per_jump"] * pulp.lpSum(2 * dist[sid] * visits[sid] for sid in scope) + sooner,
            pulp.lpSum(visits.values()))


def _sooner(prob, w: dict, dist: Dict[int, int], scope: Dict[int, dict], tight: dict, n_chars: int):
    """The extra rounds to systems with a colony that must be collected or restocked before the batch (`_travel`),
    as ISK a day: one character's round trip there, at its tightest colony's rhythm."""
    sooner = []
    for sid, rows in tight.items():
        if sid not in scope or w.get("isk_per_minute", 0) <= 0:
            continue
        extra = pulp.LpVariable(f"e{sid}", lowBound=0)    # extra rounds a day to this system
        rhythms: Dict[float, list] = defaultdict(list)      # extra rounds a day -> colony counts with that rhythm
        for rate, count in rows:
            rhythms[round(rate, 6)].append(count)
        room = max(1, n_chars) * len(scope[sid]["planets"])   # the solve never puts more colonies in the system
        for k, (rate, counts) in enumerate(sorted(rhythms.items())):
            used = pulp.LpVariable(f"t{sid}_{k}", cat="Binary")    # one yes/no per system and rhythm
            prob += pulp.lpSum(counts) <= (room or sum(c.upBound or 1 for c in counts)) * used
            prob += extra >= rate * used
        sooner.append(w["isk_per_minute"] * compare.travel_minutes(1, 2 * dist[sid]) * extra)
    return pulp.lpSum(sooner)


# ----------------------------------------------------------------------------- stage 2
def _place_factories(instances: List[dict], per_char: int, pi: PIData) -> None:
    """Give each factory copy a planet of its system: P4 first (they need a high-tech planet), each on the
    allowed planet with the most room left, lowest planet id on a tie. `per_char`: the colonies a planet may hold,
    one per character (#520: the pilot's `per_planet` limits miners only). The solve's capacity rows guarantee
    room for all of them."""
    used = defaultdict(int)
    for x in instances:
        if x["planet_id"] is not None:
            used[x["planet_id"]] += 1
    todo = [x for x in instances if x["planet_id"] is None]
    todo.sort(key=lambda x: (pi.tier(x["setup"].product) != 4, x["_site"][0]))
    for x in todo:
        _, elig = x["_site"]
        free = [pid for pid in elig if used[pid] < per_char] or list(elig)
        pid = min(free, key=lambda p: (used[p], p))
        x["planet_id"] = pid
        used[pid] += 1
    for x in instances:
        x.pop("_site", None)


def without_top_ups(instances: List[dict], pool: Dict[int, float]) -> Dict[int, float]:
    """The bought inputs (units/day per item) less those that only top up own production by a sliver: under
    TOP_UP_MIN_SHARE of what the planned factories use of that item. An input the plan mostly buys stays."""
    use: Dict[int, float] = defaultdict(float)
    for x in instances:
        for t, q in x["setup"].inputs.items():
            use[t] += q * x["util"]
    return {t: q for t, q in pool.items() if q >= TOP_UP_MIN_SHARE * use.get(t, 0.0)}


def _draw(c: int, need: Dict[int, float], links: List, pool: Dict[int, float]) -> None:
    """Fill factory `c`'s open `need` (units/day per item) from the bought pool (both in place)."""
    for t, q in need.items():
        give = min(q, pool.get(t, 0.0))
        if give > 1e-6:
            links.append([MARKET, c, t, give])
            pool[t] -= give
            need[t] = q - give


class _Slots:
    """Bookkeeping for assigning colony instances to characters."""

    def __init__(self, instances: List[dict], characters: List[dict], planets: Dict[int, dict]):
        self.inst, self.planets = instances, planets
        self.free = {c["character_id"]: int(c["slots"]) for c in characters}
        self.ccu = {c["character_id"]: int(c.get("ccu_level", 0)) for c in characters}
        self.used_planets = defaultdict(set)
        self.systems_of = defaultdict(set)
        self.owner: Dict[int, int] = {}
        self.allow_factories = True
        self.kept: set = set()     # colonies that already exist on their character: never moved

    def sys(self, i: int) -> int:
        return self.planets[self.inst[i]["planet_id"]]["system_id"]

    def can(self, i: int, cid: int) -> bool:
        return (self.free[cid] > 0 and self.inst[i]["planet_id"] not in self.used_planets[cid]
                and self.ccu[cid] >= self.inst[i]["setup"].min_ccu)

    def place(self, i: int, cid: int) -> None:
        self.owner[i] = cid
        self.free[cid] -= 1
        self.used_planets[cid].add(self.inst[i]["planet_id"])
        self.systems_of[cid].add(self.sys(i))

    def unplace(self, i: int) -> None:
        cid = self.owner.pop(i)
        self.free[cid] += 1
        self.used_planets[cid].discard(self.inst[i]["planet_id"])
        self.systems_of[cid] = {self.sys(j) for j, c in self.owner.items() if c == cid}

    def keep_existing(self, pi: PIData, characters: List[dict]) -> None:
        for c in characters:
            for col in c.get("colonies", []):
                prod = existing_product(pi, col)
                for i, inst in enumerate(self.inst):
                    if i not in self.owner and inst["planet_id"] == col["planet_id"] \
                            and inst["setup"].product == prod and self.can(i, c["character_id"]):
                        self.place(i, c["character_id"])
                        self.kept.add(i)
                        break

    def place_rest(self) -> None:
        """Remaining (non-chain) colonies: stick to systems a character already visits."""
        rest = sorted((i for i in range(len(self.inst)) if i not in self.owner
                       and (self.allow_factories or not self.inst[i]["setup"].inputs)),
                      key=lambda i: (self.planets[self.inst[i]["planet_id"]]["system"], self.inst[i]["planet_id"]))
        for i in rest:
            sid = self.sys(i)
            opts = [c for c in self.free if self.can(i, c)]
            if opts:
                self.place(i, max(opts, key=lambda c: (sid in self.systems_of[c], -len(self.systems_of[c]), self.free[c])))


    def repair(self, movable=lambda i: True) -> None:
        """Place colonies the greedy pass left over by moving one already placed colony to another
        character (e.g. the only character with a free slot already has a colony on that planet)."""
        for i in range(len(self.inst)):
            if i in self.owner or (not self.allow_factories and self.inst[i]["setup"].inputs):
                continue
            pid = self.inst[i]["planet_id"]
            done = False
            for c in self.free:
                if done or self.ccu[c] < self.inst[i]["setup"].min_ccu:
                    continue
                if self.can(i, c):
                    self.place(i, c)
                    break
                # colonies of c that block i: the one on the same planet, or any (if c is full)
                blockers = [j for j, o in self.owner.items() if o == c and movable(j)
                            and (self.inst[j]["planet_id"] == pid if pid in self.used_planets[c]
                                 else self.free[c] == 0)]
                for j in blockers:
                    dest = [d for d in self.free if d != c and self.can(j, d)]
                    if not dest:
                        continue
                    self.unplace(j)
                    self.place(j, max(dest, key=lambda d: (self.sys(j) in self.systems_of[d], self.free[d])))
                    if self.can(i, c):
                        self.place(i, c)
                        done = True
                        break
                    # moving j didn't free c for i (other blocker): leave it moved, try the next


class Rounds:
    """Minutes a week of a character's visit round through a set of systems, as the time estimate counts them
    (compare.travel_minutes, as often as compare.visit_every_days says for the character's colonies), and of a
    transfer between characters. `fill(instance)`: days until that colony must be collected or restocked.
    `together` (compare.flies_together, #499): the characters fly fleet rounds, so only all of them at once
    (`total`) say how long the rounds take."""

    def __init__(self, d: routing.Distance, hub_id: int, s: Settings, fill=lambda inst: None):
        self.d, self.hub, self.s, self.fill = d, hub_id, s, fill
        self.together = compare.flies_together(s)
        self.per_transfer = compare.MIN_PER_TRANSFER * 7 / max(1.0, float(s.ship_every_days))
        self._jumps: Dict[frozenset, int] = {}

    def jumps(self, systems: frozenset) -> int:
        """Gate jumps of one round from the drop-off through these systems and back (routing.tour)."""
        if systems not in self._jumps:
            _, out, back = routing.tour(self.d, self.hub, systems)
            self._jumps[systems] = out + back
        return self._jumps[systems]

    def fleet_jumps(self, systems: Dict[int, frozenset], group: List[int]) -> int:
        """Gate jumps of a fleet round of these characters: their route through all their systems, or each
        character's own route when that adds up to fewer (the nearest-neighbour tour isn't always shorter)."""
        return min(self.jumps(frozenset().union(*(systems[c] for c in group))),
                   sum(self.jumps(systems[c]) for c in group))

    def minutes(self, systems: frozenset, fills=()) -> float:
        if not systems:
            return 0.0
        return compare.travel_minutes(len(systems), self.jumps(systems)) * 7 / compare.visit_every_days(self.s, fills)

    def total(self, rounds: Dict[int, Tuple[frozenset, list]]) -> float:
        """Minutes a week of all the characters' rounds ({character: (systems, fills)}), as the time estimate counts
        them (compare.rounds_per_week): each its own round, or fleet rounds (compare.fleet_layers) when together."""
        mine = {c: v for c, v in rounds.items() if v[0]}
        if not self.together or len(mine) < 2:
            return sum(self.minutes(*v) for v in mine.values())
        systems = {c: v[0] for c, v in mine.items()}
        return sum(per_week * compare.travel_minutes(len(frozenset().union(*(systems[c] for c in group))),
                                                     self.fleet_jumps(systems, group))
                   for group, per_week in compare.fleet_layers({c: v[1] for c, v in mine.items()}, self.s))

    def fleet_routes(self, systems: Dict[int, frozenset], fills: Dict[int, list]) -> List[dict]:
        """The fleet's round for each leading group of compare.fleet_order, kept with the plan so the time estimate
        can count characters flying together under any batch rhythm (compare.rounds_per_week)."""
        mine = {c: v for c, v in systems.items() if v}
        if len(mine) < 2:
            return []
        order = compare.fleet_order({c: fills.get(c) or [] for c in mine})
        return [{"characters": order[:k], "round_trip_jumps": self.fleet_jumps(mine, order[:k])}
                for k in range(2, len(order) + 1)]


def _tighten(sl: _Slots, rounds: Rounds, movable=lambda i: True, transfers=None) -> None:
    """Move colonies to a character with a free slot, or swap two between characters, while that shortens the
    characters' visit rounds (fewer systems each, fewer jumps) by more minutes than the transfers it adds
    (`transfers(owner)` counts them; None: the change can't add any). Colonies that already exist stay put.

    A change that saves no minutes yet but gathers a character's colonies into fewer systems (`gathers`), without
    adding a transfer, is taken too: two characters that each hold half of two systems need two swaps before
    either system drops off a round, and the first saves nothing on its own."""
    count: Dict[int, Dict[int, int]] = {c: defaultdict(int) for c in sl.free}
    fill = {i: rounds.fill(x) for i, x in enumerate(sl.inst)}
    mine: Dict[int, set] = {c: set() for c in sl.free}
    for i, c in sl.owner.items():
        count[c][sl.sys(i)] += 1
        mine[c].add(i)

    def systems(c: int, out: Optional[int] = None, into: Optional[int] = None) -> frozenset:
        have = {x for x, k in count[c].items() if k > (1 if out is not None and x == sl.sys(out) else 0)}
        return frozenset(have | ({sl.sys(into)} if into is not None else set()))

    def fills(c: int, out: Optional[int] = None, into: Optional[int] = None) -> List[Optional[float]]:
        return [fill[j] for j in mine[c] if j != out] + ([fill[into]] if into is not None else [])

    def gain(a: int, b: int, i: int, k: Optional[int]) -> float:
        """Minutes saved when colony i moves from a to b (and colony k, if any, from b to a)."""
        if rounds.together:   # fleet rounds (#499): what a move saves depends on every character's round
            before = {c: (systems(c), fills(c)) for c in sl.free}
            after = {**before, a: (systems(a, i, k), fills(a, i, k)), b: (systems(b, k, i), fills(b, k, i))}
            return rounds.total(before) - rounds.total(after)
        before = rounds.minutes(systems(a), fills(a)) + rounds.minutes(systems(b), fills(b))
        return (before - rounds.minutes(systems(a, i, k), fills(a, i, k))
                - rounds.minutes(systems(b, k, i), fills(b, k, i)))

    def gathers(a: int, b: int, i: int, k: Optional[int]) -> int:
        """How much more the colonies bunch up by system (the sum of each character's count per system, squared)."""
        si = sl.sys(i)
        more = 2 * (count[b][si] - count[a][si]) + 2
        if k is not None:
            sk = sl.sys(k)
            more += 2 * (count[a][sk] - count[b][sk]) + 2
        return more

    def fits(i: int, a: int, k: int, b: int) -> bool:
        """Whether a and b can swap colonies i and k: no character gets a second colony on one planet."""
        pi_, pk = sl.inst[i]["planet_id"], sl.inst[k]["planet_id"]
        return (sl.ccu[a] >= sl.inst[k]["setup"].min_ccu and sl.ccu[b] >= sl.inst[i]["setup"].min_ccu
                and (pk == pi_ or (pk not in sl.used_planets[a] and pi_ not in sl.used_planets[b])))

    def apply(moves: List[Tuple[int, int]]) -> None:
        for i, _ in moves:
            count[sl.owner[i]][sl.sys(i)] -= 1
            mine[sl.owner[i]].discard(i)
            sl.unplace(i)
        for i, c in moves:
            sl.place(i, c)
            count[c][sl.sys(i)] += 1
            mine[c].add(i)

    held = transfers(sl.owner) if transfers else 0
    for _ in range(4 * len(sl.inst) + 1):
        options = []
        free = [i for i in sorted(sl.owner) if i not in sl.kept and movable(i)]
        for n, i in enumerate(free):
            a = sl.owner[i]
            for c in sl.free:
                if c != a and sl.can(i, c):
                    options.append((gain(a, c, i, None), gathers(a, c, i, None), [(i, c)]))
            for k in free[n + 1:]:
                b = sl.owner[k]
                if b != a and sl.sys(k) != sl.sys(i) and fits(i, a, k, b):
                    options.append((gain(a, b, i, k), gathers(a, b, i, k), [(i, b), (k, a)]))
        done = False
        saving = sorted((o for o in options if o[0] > 1e-6), key=lambda o: (-o[0], -o[1]))
        bunching = sorted((o for o in options if -1e-9 <= o[0] <= 1e-6 and o[1] > 0), key=lambda o: -o[1])
        for saved, _, moves in saving + bunching:
            if transfers:
                trial = {**sl.owner, **dict(moves)}
                after = transfers(trial)
                if saved <= (after - held) * rounds.per_transfer + 1e-6 and (saved > 1e-6 or after > held):
                    continue
                held = after
            apply(moves)
            done = True
            break
        if not done:
            return


def _transfer_count(pi: PIData, instances: List[dict], pool: Optional[Dict[int, float]]):
    """Counts the plan's transfers (from character, to character, item) for an assignment of colonies."""
    def count(owner: Dict[int, int]) -> int:
        return len({(owner[p], owner[c], t) for p, c, t, q in _owner_links(pi, instances, owner, pool)
                    if p != MARKET and owner[p] != owner[c]})
    return count


def _assign_teamwork(pi: PIData, instances: List[dict], characters: List[dict], planets: Dict[int, dict],
                     pool: Optional[Dict[int, float]] = None, rounds: Optional[Rounds] = None
                     ) -> Tuple[Dict[int, int], List[Tuple[int, int, int, float]]]:
    """Teamwork: characters may supply each other, but only for what a chain can't do on one character.

    Each factory, highest tier first, goes to a character with room for its whole chain, preferring one already in
    its system (free slots only break ties, so factories without feeders never spread over everyone). That
    character fills its other slots with the factory's feeders, one input at a time: an input made in full on the
    character needs no transfer, while spreading every input thinly would need one for each. Colonies outside a
    chain go to a character already in their system, then to one whose factories lack what they make. Feeder
    links are drawn only once everyone has their colonies (`_owner_links`), so a character's own output feeds
    its own factories first and two characters never swap the same goods."""
    sl = _Slots(instances, characters, planets)
    sl.keep_existing(pi, characters)
    free_out = {(i, t): q * x["util"] for i, x in enumerate(instances) for t, q in x["setup"].out.items()}
    chain: set = set()
    factories = sorted((i for i, x in enumerate(instances) if x["setup"].inputs),
                       key=lambda i: (-pi.tier(instances[i]["setup"].product), i))
    for f in factories:
        if f in chain:
            continue
        if f in sl.owner:
            cid = sl.owner[f]
        else:
            opts = [c for c in sl.free if sl.can(f, c)]
            if not opts:
                continue
            # Room for the whole chain first (free slots count only up to its size), then a character already in
            # this system, then one with fewer systems: a factory without feeders never opens a new stop.
            size = _chain_size(instances, sl, f)
            sid = sl.sys(f)
            cid = max(opts, key=lambda c: (min(sl.free[c], size), sid in sl.systems_of[c],
                                           -len(sl.systems_of[c]), sl.free[c]))
            sl.place(f, cid)
        chain.add(f)
        queue = [f]
        while queue:
            c = queue.pop(0)
            inst = instances[c]
            need = {t: q * inst["util"] for t, q in inst["setup"].inputs.items()}
            mine = [p for p, o in sorted(sl.owner.items()) if o == cid and p != c]
            for t in need:   # what the character already makes (kept colonies, earlier chains) comes first
                for p in mine:
                    take = min(need[t], free_out.get((p, t), 0.0))
                    if take > 1e-6:
                        free_out[(p, t)] -= take
                        need[t] -= take
                        if instances[p]["setup"].inputs and p not in chain:
                            chain.add(p)
                            queue.append(p)
            for t in sorted(need, key=lambda t: (-need[t], t)):
                while need[t] > 1e-6 and sl.free[cid] > 0:
                    cand = [p for p in range(len(instances)) if p not in sl.owner
                            and t in instances[p]["setup"].out and sl.can(p, cid)]
                    if not cand:
                        break
                    p = max(cand, key=lambda p: (sl.sys(p) == sl.sys(f), sl.sys(p) in sl.systems_of[cid],
                                                 free_out[(p, t)], -p))
                    sl.place(p, cid)
                    take = min(need[t], free_out[(p, t)])
                    free_out[(p, t)] -= take
                    need[t] -= take
                    if instances[p]["setup"].inputs:
                        chain.add(p)
                        queue.append(p)
    # What each character's factories still lack (> 0) or its colonies make beyond them (< 0), per item.
    lack: Dict[Tuple[int, int], float] = defaultdict(float)
    for i, cid in sl.owner.items():
        x = instances[i]
        for t, q in x["setup"].inputs.items():
            lack[(cid, t)] += q * x["util"]
        for t, q in x["setup"].out.items():
            lack[(cid, t)] -= q * x["util"]
    rest = sorted((i for i in range(len(instances)) if i not in sl.owner),
                  key=lambda i: (sorted(instances[i]["setup"].out), sl.sys(i), instances[i]["planet_id"]))
    for i in rest:
        out = instances[i]["setup"].out
        sid = sl.sys(i)
        opts = [c for c in sl.free if sl.can(i, c)]
        if not opts:
            continue
        cid = max(opts, key=lambda c: (sid in sl.systems_of[c], any(lack[(c, t)] > 1e-6 for t in out),
                                       any(lack[(c, t)] < -1e-6 for t in out), -len(sl.systems_of[c]), sl.free[c]))
        sl.place(i, cid)
        for t, q in out.items():
            lack[(cid, t)] -= q * instances[i]["util"]
        for t, q in instances[i]["setup"].inputs.items():
            lack[(cid, t)] += q * instances[i]["util"]
    sl.repair(movable=lambda j: j not in chain)   # rather not pull a feeder away from its factory
    sl.repair()
    if rounds:
        _tighten(sl, rounds, transfers=_transfer_count(pi, instances, pool))
    links = _owner_links(pi, instances, sl.owner, pool)
    _fit_utilisation(pi, instances, links, list(sl.owner))
    for c in [i for i in list(sl.owner) if instances[i]["setup"].inputs and instances[i]["util"] < 0.02]:
        sl.unplace(c)   # a factory its inputs can't reach: its feeders' output is sold instead
        links = [lk for lk in links if c not in (lk[0], lk[1])]
    return sl.owner, [tuple(lk) for lk in links]


def _chain_size(instances: List[dict], sl: "_Slots", f: int) -> int:
    """Slots factory `f` and the unplaced feeders that would cover its inputs take (largest feeders first; an
    input nobody in the plan makes is bought and takes none)."""
    size = 1
    x = instances[f]
    for t, q in x["setup"].inputs.items():
        need = q * x["util"]
        outs = sorted((instances[p]["setup"].out[t] * instances[p]["util"] for p in range(len(instances))
                       if p not in sl.owner and p != f and t in instances[p]["setup"].out), reverse=True)
        for o in outs:
            if need <= 1e-6:
                break
            size += 1
            need -= o
    return size


def _owner_links(pi: PIData, instances: List[dict], owner: Dict[int, int],
                 pool: Optional[Dict[int, float]] = None) -> List[List]:
    """Feeder links [producer idx, consumer idx, item, units/day] once colonies have their characters.

    Every factory first takes what its own character makes, then what other characters make beyond their own
    factories' needs, then bought inputs (`pool`, used up; links from MARKET). A character only sends goods its
    own factories don't use, so no two characters swap the same item. A factory short of an item takes it from
    a character that already sends it that item, else from the one with the most to spare, so each item moves
    between as few pairs of characters as it can."""
    pool = dict(pool or {})
    left: Dict[Tuple[int, int], float] = {}
    makers: Dict[int, List[int]] = defaultdict(list)
    for i in sorted(owner):
        for t, q in instances[i]["setup"].out.items():
            left[(i, t)] = q * instances[i]["util"]
            makers[t].append(i)
    factories = sorted((i for i in owner if instances[i]["setup"].inputs),
                       key=lambda i: (-pi.tier(instances[i]["setup"].product), i))
    need = {c: {t: q * instances[c]["util"] for t, q in instances[c]["setup"].inputs.items()} for c in factories}
    links: List[List] = []

    def give(p: int, c: int, t: int) -> None:
        q = min(need[c][t], left[(p, t)])
        if q > 1e-6:
            links.append([p, c, t, q])
            left[(p, t)] -= q
            need[c][t] -= q

    for c in factories:   # 1. your own colonies, the same planet's first
        for t in need[c]:
            for p in sorted((p for p in makers[t] if owner[p] == owner[c] and p != c),
                            key=lambda p: (instances[p]["planet_id"] != instances[c]["planet_id"], -left[(p, t)], p)):
                give(p, c, t)
    sends = set()   # (from character, to character, item) already on the transfer list
    for c in factories:   # 2. what other characters have to spare
        for t in need[c]:
            while need[c][t] > 1e-6:
                spare: Dict[int, float] = defaultdict(float)
                for p in makers[t]:
                    if owner[p] != owner[c] and left[(p, t)] > 1e-6:
                        spare[owner[p]] += left[(p, t)]
                if not spare:
                    break
                o = max(spare, key=lambda o: ((o, owner[c], t) in sends, spare[o], -o))
                sends.add((o, owner[c], t))
                for p in sorted((p for p in makers[t] if owner[p] == o), key=lambda p: (-left[(p, t)], p)):
                    give(p, c, t)
    for c in factories:   # 3. bought inputs
        _draw(c, need[c], links, pool)
    return links


def _fit_utilisation(pi: PIData, instances: List[dict], links: List[List], placed: List[int]) -> None:
    """Bottom-up, a factory runs only as fast as its inputs arrive (in place): its utilisation drops to the
    input it gets least of, surplus inputs are left to be sold, and what it hands upward shrinks with it."""
    for tier in (2, 3, 4):
        for c in [i for i in placed if instances[i]["setup"].inputs
                  and pi.tier(instances[i]["setup"].product) == tier]:
            st = instances[c]["setup"]
            got = defaultdict(float)
            for lk in links:
                if lk[1] == c:
                    got[lk[2]] += lk[3]
            ratio = min((got[t] / q for t, q in st.inputs.items()), default=0.0)
            if ratio >= instances[c]["util"] * (1 - 1e-6):
                continue
            new_util = min(instances[c]["util"], ratio)
            old = instances[c]["util"] or 1.0
            instances[c]["util"] = new_util
            for t, q in st.inputs.items():  # surplus inputs are simply sold
                for lk in links:
                    if lk[1] == c and lk[2] == t:
                        lk[3] = min(lk[3], q * new_util)
            for lk in links:  # what this factory hands upward shrinks too
                if lk[0] == c:
                    lk[3] *= new_util / old


def _assign_self_contained(pi: PIData, instances: List[dict], characters: List[dict],
                           planets: Dict[int, dict], pool: Optional[Dict[int, float]] = None,
                           rounds: Optional[Rounds] = None
                           ) -> Tuple[Dict[int, int], List[Tuple[int, int, int, float]]]:
    """No transfers between characters: every factory gets its feeders on the same character, and
    bought inputs (`pool`, units/day) for whatever they don't make. Factory utilisation is reduced
    to what that can actually supply."""
    pool = dict(pool or {})
    sl = _Slots(instances, characters, planets)
    sl.keep_existing(pi, characters)
    links: List[List] = []
    factories = sorted((i for i, x in enumerate(instances) if x["setup"].inputs),
                       key=lambda i: -pi.tier(instances[i]["setup"].product))
    in_chain = set()
    for f in factories:
        if f in in_chain:
            continue
        if f in sl.owner:
            cid = sl.owner[f]
        else:
            opts = [c for c in sl.free if sl.can(f, c)]
            if not opts:
                continue
            cid = max(opts, key=lambda c: (sl.free[c], sl.sys(f) in sl.systems_of[c]))
            sl.place(f, cid)
        in_chain.add(f)
        queue = [f]
        while queue:
            c = queue.pop(0)
            inst = instances[c]
            total = {t: q * inst["util"] for t, q in inst["setup"].inputs.items()}
            need = dict(total)
            stuck = set()
            # Feed all inputs evenly: always top up the input that is relatively the most short.
            while sl.free[cid] > 0:
                open_ = [t for t in need if need[t] > 1e-6 and t not in stuck]
                if not open_:
                    break
                t = max(open_, key=lambda t: need[t] / total[t])
                cand = [p for p in range(len(instances)) if p not in sl.owner
                        and t in instances[p]["setup"].out and sl.can(p, cid)]
                if not cand:
                    stuck.add(t)
                    continue
                p = max(cand, key=lambda p: (sl.sys(p) == sl.sys(f),
                                             instances[p]["setup"].out[t] * instances[p]["util"]))
                sl.place(p, cid)
                give = min(need[t], instances[p]["setup"].out[t] * instances[p]["util"])
                links.append([p, c, t, give])
                need[t] -= give
                if instances[p]["setup"].inputs:
                    in_chain.add(p)
                    queue.append(p)
            _draw(c, need, links, pool)

    _fit_utilisation(pi, instances, links, list(sl.owner))
    for c in [i for i in list(sl.owner) if instances[i]["setup"].inputs and instances[i]["util"] < 0.02]:
        sl.unplace(c)  # factory that can't be fed on one character: drop it
        links = [lk for lk in links if c not in (lk[0], lk[1])]
    sl.allow_factories = False  # a factory without its own feeders is never worth a slot here
    sl.place_rest()
    linked = {x for lk in links for x in (lk[0], lk[1])}
    sl.repair(movable=lambda j: j not in linked)   # never pull a feeder away from its factory
    if rounds:   # a factory that runs on bought inputs alone may move too: its inputs come with it
        chained = {x for lk in links if lk[0] != MARKET for x in (lk[0], lk[1])}
        _tighten(sl, rounds, movable=lambda j: j not in chained)
    return sl.owner, [tuple(lk) for lk in links]


def add_feeds(pi: PIData, colonies: List[dict], links: List[tuple], prices: Dict[int, float]) -> None:
    """Which factories each colony supplies, from the feeder links (producer idx, consumer idx, type, units/day):
    `feeds` = [{character, product, item, units}] per colony. `value_at_factory` marks a feeder whose own
    market value is 0 or not meaningful (product not priced, e.g. after a thin-market re-plan): its ISK is
    counted at the factory it feeds, so it shouldn't read as a worthless colony."""
    by_idx = {c["idx"]: c for c in colonies}
    feeds: Dict[int, Dict[tuple, float]] = defaultdict(lambda: defaultdict(float))
    for p, c, t, q in links:
        if p in by_idx and c in by_idx and q > 0:
            fac = by_idx[c]
            feeds[p][(fac["character"], fac["product"], pi.name(t))] += q
    for col in colonies:
        rows = feeds.get(col["idx"], {})
        col["feeds"] = [{"character": ch, "product": prod, "item": item, "units": round(q, 1)}
                        for (ch, prod, item), q in sorted(rows.items(), key=lambda kv: -kv[1])]
        priced = prices.get(col["product_id"], 0) > 0
        col["value_at_factory"] = bool(col["feeds"]) and (col["value_per_day"] <= 0 or not priced)


VALUE_ADDED_BASIS = ("value added: output less every input at what it sells for at the drop-off, "
                     "before customs (bought inputs at sale value, not what they cost)")
PLAN_BASIS = ("plan: output at what it sells for at the drop-off, less own inputs at that value, "
              "bought inputs at their quoted cost and customs; colony rows add up to the plan total")


def plan_basis(colonies: List[dict], links: List[tuple], prices: Dict[int, float],
               unit_cost: Dict[int, float]) -> None:
    """Each colony's share of the plan headline (`net_per_day`), in place (#407).

    `value_per_day` values every input at its drop-off price, which is the right measure for a feeder
    chain, but bought inputs cost what the market asks, and customs are paid too: the plan total charges
    both. Here a colony's bought inputs count at their quoted cost (`bought_cost_per_day`) and its customs
    (`tax_per_day`) come off, so the colonies add up to `totals.isk_per_day` up to rounding and small
    leftovers the plan doesn't sell."""
    gap: Dict[int, float] = defaultdict(float)   # quoted cost less sale value of a colony's bought inputs
    cost: Dict[int, float] = defaultdict(float)
    for p, c, t, q in links:
        if p == MARKET and q > 0:
            cost[c] += unit_cost.get(t, 0.0) * q
            gap[c] += (unit_cost.get(t, 0.0) - prices.get(t, 0.0)) * q
    for col in colonies:
        i = col["idx"]
        col["bought_cost_per_day"] = round(cost.get(i, 0.0))
        col["net_per_day"] = round(col["value_per_day"] - gap.get(i, 0.0) - col["tax_per_day"])


def export_rows(res: dict) -> dict:
    """The per-colony figures a plan export shows, with a reconciling row so they add up to the headline.

    Plans saved before `net_per_day` was kept only have the value-added figure: their colony rows are
    that less customs, and the difference to the headline (mostly bought inputs at cost rather than sale
    value) goes in the reconciling row, which says so."""
    cols = res.get("colonies", [])
    has_plan_basis = bool(cols) and all("net_per_day" in c for c in cols)
    rows = []
    for c in cols:
        net = c["net_per_day"] if has_plan_basis else round(c["value_per_day"] - c.get("tax_per_day", 0))
        rows.append({"colony": c, "isk_per_day": net, "value_added_per_day": c["value_per_day"],
                     "customs_per_day": c.get("tax_per_day", 0),
                     "bought_inputs_per_day": c.get("bought_cost_per_day") if has_plan_basis else None})
    total = (res.get("totals") or {}).get("isk_per_day", 0) or 0
    fuel = round((res.get("totals") or {}).get("fuel_isk_per_day") or 0)   # a jump freighter's isotopes (#448)
    unpaid = round((res.get("totals") or {}).get("unpaid_isk_per_day") or 0)   # no courier pays to ship it (#473)
    contracts = round(sum((res.get("totals") or {}).get(k) or 0
                          for k in ("contract_out_isk_per_day", "contract_in_isk_per_day")))   # #474
    rest = round(total + fuel + unpaid + contracts - sum(r["isk_per_day"] for r in rows))
    if has_plan_basis:
        rest_label = "Not split by colony: rounding and small leftovers the plan doesn't sell"
    else:
        rest_label = ("Not split by colony: bought inputs at quoted cost instead of sale value, rounding "
                      "and leftovers (this plan was saved before AstraCore kept per-colony costs)")
    return {"rows": rows, "rest": rest, "rest_label": rest_label, "total": total, "fuel": -fuel,
            "fuel_label": "Not split by colony: jump freighter isotopes for your own trips",
            "unpaid": -unpaid, "unpaid_label": "Not split by colony: products no courier pays to ship, not counted as income",
            "contracts": -contracts, "contracts_label": "Not split by colony: courier contracts priced per contract",
            "basis": PLAN_BASIS if has_plan_basis else
            "plan, older save: value added less customs; bought-input costs are in the reconciling row"}


# ----------------------------------------------------------------------------- public API
# A factory stage 2 runs at less than this share of what stage 1 planned for it counts as a chain it couldn't keep.
KEPT_SHARE = 0.75
PLAN_RETRIES = 1   # plans made again without such chains, at most (each is one more solve; a second found no more)


def plan(pi: PIData, s: Settings, area: dict, systems: Dict[int, dict], characters: List[dict],
         prices: Dict[int, float], templates: List[dict], overrides: Optional[dict] = None,
         head_yield: Optional[float] = None, buy: Optional[BuyCosts] = None,
         buy_cap: Optional[BuyCaps] = None, sell_channels: Optional[Dict[int, Dict[str, float]]] = None) -> dict:
    """The plan for these settings (`_plan_once`). Stage 1 pools every character's slots, so a factory chain it
    plans may not fit one character: stage 2 then drops that factory or runs it slower, and its slots can stay
    empty (#505). Then the plan is made once more without those chains, and the one worth more at the goal's
    ISK per hour of trips wins (as `areas.utility` weighs it), so a goal that weighs trips less never loses ISK
    to a chain it can't keep."""
    from .areas import utility
    args = (pi, s, area, systems, characters, prices, templates, overrides, head_yield, buy, buy_cap, sell_channels)
    best = _plan_once(*args)
    cut, drop = best.pop("_cut", None), frozenset()
    if "error" not in best:
        best = _without_cut_chains(args, best, cut, utility)
    return _lower_tier_fallback(args, best, utility)


def _gave_up(res: dict) -> bool:
    """Whether the search stopped before it finished: no whole plan within its node limit, or out of time."""
    return res.get("error") == NO_WHOLE_PLAN or any(w.get("code") == "solver_time" for w in res.get("warnings") or [])


def _lower_tier_fallback(args: tuple, best: dict, utility) -> dict:
    """A search that gave up (`_gave_up`) on these answers can leave no plan at all, or a worse one than the answer
    a tier lower would make: P1-P4 chains and bought inputs make far more combinations than CBC can search in its
    limits, in a large highsec area with every planet type. Plans up to one tier lower, down to P1, while the search
    keeps giving up, and keeps the plan worth most at the goal (as `plan` weighs it): every lower-tier plan is one these
    answers allow. The plan says when it came from a lower tier (notices.lower_tier)."""
    pi, s = args[0], args[1]
    if not _gave_up(best) or int(s.max_tier) <= 1:
        return best
    for tier in range(int(s.max_tier) - 1, 0, -1):
        ss = copy.copy(s)
        ss.max_tier = tier
        other = _plan_once(pi, ss, *args[2:])
        other.pop("_cut", None)
        gave_up = _gave_up(other)
        if "error" not in other and ("error" in best or utility(other, s) > utility(best, s) + 1.0):
            best = mark_lower_tier(other, int(s.max_tier), tier)
        if not gave_up:
            break   # this tier's search finished: the tiers below it are plans it already weighed
    return best


def mark_lower_tier(res: dict, allowed: int, tier: int) -> dict:
    """A plan made up to `tier` for answers that allow up to `allowed` (`_lower_tier_fallback`), in place: the pilot's
    answer and why the plan stops below it (`tier_need`, AC.tierHelp), and its note. Drops the notes a lower-tier
    solve makes that don't hold for the answer: solver_time (that search finished) and keep_tier (it names the lower
    tier as the one allowed)."""
    if res.get("tier_need"):
        res["tier_need"].update(allowed=allowed, fallback=tier)
    res["warnings"] = [w for w in res.get("warnings") or [] if w.get("code") not in ("solver_time", "keep_tier", "lower_tier")]
    res["warnings"].append(notices.lower_tier(allowed, tier))
    return res


def _without_cut_chains(args: tuple, best: dict, cut, utility) -> dict:
    """The plan made again without the factory chains stage 2 couldn't keep, if that one is worth more (#505)."""
    s, drop = args[1], frozenset()
    for _ in range(PLAN_RETRIES):
        if not cut:
            break
        drop |= {n.lower() for n in cut}
        other = _plan_once(*args, drop=drop)
        cut = other.pop("_cut", None)
        if "error" in other:
            break
        if utility(other, s) > utility(best, s) + 1.0:
            best = other
    return best


def _plan_once(pi: PIData, s: Settings, area: dict, systems: Dict[int, dict], characters: List[dict],
               prices: Dict[int, float], templates: List[dict], overrides: Optional[dict] = None,
               head_yield: Optional[float] = None, buy: Optional[BuyCosts] = None,
               buy_cap: Optional[BuyCaps] = None, sell_channels: Optional[Dict[int, Dict[str, float]]] = None,
               drop: frozenset = frozenset()) -> dict:
    """`prices` = net ISK per unit sold at the drop-off; `buy` = ISK per unit for an input bought and
    delivered there, per channel (selling.buy_costs; empty or None = own production only); `buy_cap` =
    units/day each market can supply (demand.buy_limits; a market not listed has no limit);
    `sell_channels` = what each product sells for per channel (selling.sell_channels), so a self-haul trip
    can be charged (none = the trip to the hub isn't charged on products)."""
    t0 = time.time()
    overrides = overrides or {}
    head_yield = head_yield or s.head_yield_per_hour
    eligible = [c for c in characters if setups.can_plan(c)]
    warnings = notices.low_ccu(characters, MINER_CCU)
    if not characters:
        return {"error": NO_CHARACTERS}
    if not eligible:
        return {"error": "None of your characters can place the templates yet (Command Center Upgrades too low).",
                "warnings": warnings}
    if not systems:
        return {"error": "No area selected yet. Choose where your characters do PI first.", "error_steps": ["area"]}
    hub = resolve_hub(area, s, systems, overrides)
    if not hub:
        return {"error": "Could not determine a drop-off system.", "error_steps": ["area"]}
    if s.hub_system and hub["name"].lower() != s.hub_system.strip().lower():
        warnings.append(notices.note(
            "hub_fallback", f"Your drop-off {s.hub_system} isn't in the selected area, so {hub['name']} is used "
            "instead. Pick another drop-off or add its constellation.", steps=["area"]))

    total_slots = sum(int(c["slots"]) for c in eligible)
    max_slots = max(int(c["slots"]) for c in eligible)
    slots_by_ccu: Dict[int, int] = defaultdict(int)
    for c in eligible:
        slots_by_ccu[int(c["ccu_level"])] += int(c["slots"])
    def solve_with(settings: Settings):
        return _solve(pi, settings, systems, hub["system_id"], area, len(eligible), total_slots, max_slots,
                      slots_by_ccu, prices, templates, overrides, head_yield, eligible, buy or {}, buy_cap or {},
                      sell_channels, drop)

    instances, planets, scope, sources, err, realized, contracts, flags = solve_with(s)
    # #546: the solve prices a leg's contracts at their class's first collateral step (carrier.contract_options);
    # the headline charges the batch's real fee, its collateral step and cheapest courier included. When the plan
    # no longer pays for itself at those real fees, solve again with the legs that came out dearer priced that much
    # higher, so the solve never keeps a plan its own headline shows losing. A re-solve that finds no whole plan
    # keeps the one before.
    for _ in range(REPRICE_ROUNDS):
        if err or not (flags or {}).get("loses_at_real_fees"):
            break
        repriced = copy.copy(s)
        repriced.contract_legs = {k: ({**leg, "options": [{**o, "isk": o["isk"] * flags["contract_gap"][k]}
                                                          for o in leg["options"]]}
                                      if k in flags["contract_gap"] and leg.get("options") else leg)
                                  for k, leg in (getattr(s, "contract_legs", None) or {}).items()}
        again = solve_with(repriced)
        if again[4]:
            break
        timed_out = flags.get("timed_out")   # a search that didn't finish stays so: lower tiers get their try
        s = repriced
        instances, planets, scope, sources, err, realized, contracts, flags = again
        flags["timed_out"] = bool(flags.get("timed_out") or timed_out)
    if err:
        return {"error": err, "warnings": warnings, **({"error_steps": ["area"]} if err == NO_FIT else {})}
    # #474: a product a per-contract courier leg could carry is worth what the solve's split of it earns (the leg, or
    # its best other way): colony values, sold rows and `counted_values` all use that one value.
    prices = {**prices, **realized}
    pool = without_top_ups(instances, {t: sum(chs.values()) for t, chs in sources.items()})
    known = {pi.name(t).lower(): pi.name(t) for t in pi.items}
    unknown = sorted(b for b in s.product_blacklist if b.strip() and b.strip().lower() not in known)
    never = sorted({known[b.strip().lower()] for b in s.product_blacklist if b.strip().lower() in known})
    if unknown:
        warnings.append(notices.note(
            "unknown_product", f"Never produce: {notices.names(unknown)} isn't a PI product name, so nothing was "
            "left out for it. Check the spelling (for example Coolant, Mechanical Parts).", level="info"))
    odd = selling.keep_unknown(pi, s)
    if odd:
        warnings.append(notices.note(
            "unknown_keep", f"Products you use yourself: {notices.names(odd)} {'is not a PI product name' if len(odd) == 1 else 'are not PI product names'}, so "
            f"{'it is' if len(odd) == 1 else 'they are'} not kept. "
            "Check the spelling (for example Coolant, Mechanical Parts).", steps=["sell"], level="info"))
    far = len(systems) - len(scope)
    if far > 0:
        warnings.append(notices.note(
            "out_of_reach", f"{notices.plural(far, 'selected system')} {'is' if far == 1 else 'are'} more than "
            f"{notices.plural(s.max_jumps, 'jump')} from the drop-off {hub['name']} and not used. Raise max jumps "
            "or pick a closer drop-off.",
            guided=f"{notices.plural(far, 'system')} in your area {'is' if far == 1 else 'are'} too far from the "
                   f"drop-off {hub['name']} for your answer and not used.", steps=["area"], level="info"))

    d = routing.distances(area)
    rounds = Rounds(d, hub["system_id"], s, lambda x: upkeep.setup_fill_days(pi, x["setup"], x["util"] or 1.0))
    stage1_util = [x["util"] for x in instances]   # what stage 1 planned for each factory, before stage 2 fits it
    if s.cross_character:
        owner, links = _assign_teamwork(pi, instances, eligible, planets, pool, rounds)
    else:
        owner, links = _assign_self_contained(pi, instances, eligible, planets, pool, rounds)
    by_id = {c["character_id"]: c for c in eligible}
    poco = skills.customs_rates(eligible)
    keep = 1.0  # values are already net of taxes, courier and buyback cuts

    existing = {(c["character_id"], col["planet_id"]): existing_product(pi, col)
                for c in eligible for col in c.get("colonies", [])}
    colonies = []
    check_in_game, other_type = defaultdict(set), set()
    for i, inst in enumerate(instances):
        if i not in owner:
            continue
        st, u, pl = inst["setup"], inst["util"], planets[inst["planet_id"]]
        cid = owner[i]
        out = {t: q * u for t, q in st.out.items()}
        inp = {t: q * u for t, q in st.inputs.items()}
        had = existing.get((cid, pl["planet_id"]), "none")
        action = "new" if had == "none" else ("keep" if had == st.product else "rebuild")
        notes = []
        if inst.get("share"):
            others = notices.plural(inst["share"], "other colony", "other colonies")
            notes.append(f"Shares its {', '.join(pi.name(t) for t in st.p0)} with {others} "
                         f"of yours on this planet: yield estimated at {s.stack_yield_pct ** inst['share'] / 100 ** (inst['share'] - 1):.0f}% "
                         f"of the first. Place heads on a different hotspot.")
        tpl_lvl = st.template.get("ccu_level")
        if tpl_lvl and tpl_lvl > int(by_id[cid].get("ccu_level", 0)):
            check_in_game[by_id[cid]["name"]].add((tpl_lvl, int(by_id[cid].get("ccu_level", 0))))
        tpl_type = PLANET_TYPES.get(st.template.get("planet_type_id"))
        if tpl_type and pl["type"] and tpl_type != pl["type"]:
            other_type.add((tpl_type, pl["type"]))
        rate = poco.get(pl["system_id"])
        colonies.append({
            "idx": i, "character_id": cid, "character": by_id[cid]["name"],
            "system": pl["system"], "system_id": pl["system_id"], "security": pl["security"],
            "planet_id": pl["planet_id"], "planet": pl["name"], "planet_type": pl["type"],
            "richness": round(pl["richness"], 2), "kind": st.kind,
            "product": pi.name(st.product), "product_id": st.product, "tier": pi.tier(st.product),
            "p0": [pi.name(t) for t in st.p0],
            "template": st.template["file"][:-5], "template_file": st.template["file"],
            "template_url": dalshooth.file_url(st.template), "layout": st.layout, "min_ccu": st.min_ccu,
            "utilisation": round(u, 3),
            "storage_share": dropouts.storage_share(pi, st, s.cycle_days) if st.inputs else None,
            "out_per_day": {pi.name(t): round(q, 1) for t, q in out.items()},
            "in_per_day": {pi.name(t): round(q, 1) for t, q in inp.items()},
            "value_per_day": round(sum(prices.get(t, 0) * q for t, q in out.items())
                                   - sum(prices.get(t, 0) * q for t, q in inp.items())),
            "m3_per_week": round((eco.m3(pi, out) + eco.m3(pi, inp)) * 7, 1),
            "tax_per_day": round(eco.export_tax(pi, s, out, rate) + eco.import_tax(pi, s, inp, rate)),
            "poco_pct": s.poco_tax_pct if rate is None else rate, "poco_from_esi": rate is not None,
            "action": action, "notes": notes,
        })
    colonies.sort(key=lambda c: (c["character"], c["system"], c["planet"]))
    add_feeds(pi, colonies, links, prices)
    from_market: Dict[int, Dict[str, float]] = defaultdict(lambda: defaultdict(float))
    for p, c, t, q in links:
        if p == MARKET and q > 0:
            from_market[c][pi.name(t)] += q
    for col in colonies:   # the part of a factory's inputs that is bought, per item
        col["bought_per_day"] = {k: round(q, 1) for k, q in sorted(from_market.get(col["idx"], {}).items())}
    for c in colonies:
        c["upkeep"] = upkeep.plan_buffer(pi, c, s.cycle_days)
    upkeep.align_feeders(colonies, links)   # a feeder is emptied as often as the factory it feeds is restocked
    tight = [c for c in colonies if c["upkeep"]["issues"]]
    if tight:
        warnings.append(notices.storage([(c["planet"], c["product"]) for c in tight], s.cycle_days))
    if check_in_game:
        warnings.append(notices.ccu_check_in_game(check_in_game))
    if other_type:
        warnings.append(notices.note(
            "planet_type_check", "Check in game: some templates go on a different planet type than they were "
            "saved on (" + ", ".join(f"{a} → {b}" for a, b in sorted(other_type))
            + "). Apply one and check that every structure lands before relying on the plan."))

    # removals: existing colonies not in the plan
    planned = {(c["character_id"], c["planet_id"]) for c in colonies}
    names = operate.planet_names(area)
    removals = [{"character": by_id[cid]["name"], "character_id": cid, "planet_id": pid,
                 "planet": names.get(pid, {}).get("name", ""), "system": names.get(pid, {}).get("system", ""),
                 "current": pi.name(prod) if prod else "?"}
                for (cid, pid), prod in existing.items() if (cid, pid) not in planned]

    # transfers between characters
    idx_owner = {c["idx"]: c["character"] for c in colonies}
    transfers = defaultdict(float)
    for p, c, t, q in links:
        a, b = idx_owner.get(p), idx_owner.get(c)
        if a and b and a != b:
            transfers[(a, b, pi.name(t))] += q
    transfer_rows = [{"from": a, "to": b, "item": it, "units_per_day": round(q, 1)}
                     for (a, b, it), q in sorted(transfers.items())]
    if transfer_rows and not s.cross_character:
        warnings.append(notices.note(
            "transfers", "Some factory chains don't fit on one character, so a few goods must be contracted "
            "between your characters (see Transfers). Allow trading between characters, or set a lower max tier.",
            guided="Some factory chains don't fit on one character, so a few goods must be contracted between "
                   "your characters (see Transfers). Let your characters supply each other, or process less far.",
            steps=("chain", "tier")))

    # sales
    produced, consumed = defaultdict(float), defaultdict(float)
    for i, inst in enumerate(instances):
        if i not in owner:
            continue
        for t, q in inst["setup"].out.items():
            produced[t] += q * inst["util"]
        for t, q in inst["setup"].inputs.items():
            consumed[t] += q * inst["util"]
    bought_units = defaultdict(float)
    for p, c, t, q in links:
        if p == MARKET and c in owner and q > 0:
            bought_units[t] += q
    for t, q in bought_units.items():
        produced[t] += q
    net = {t: produced[t] - consumed[t] for t in produced}
    # #509: what you use yourself stays home, at what buying it would cost you; only the rest is sold
    kept = []
    for t, (units, value) in sorted((flags.get("kept") or {}).items()):
        q = min(units, max(0.0, net.get(t, 0.0)))
        if q > 0.05:
            net[t] -= q
            kept.append({"type_id": t, "item": pi.name(t), "tier": pi.tier(t), "units_per_day": round(q, 1),
                         "units_per_week": round(q * 7), "isk_per_unit": round(value, 2),
                         "isk_per_day": round(value * q), "m3_per_week": round(q * pi.volume(t) * 7, 1)})
    sold = sorted(({"type_id": t, "item": pi.name(t), "tier": pi.tier(t), "units_per_day": round(net[t], 1),
                    "isk_per_day": round(prices.get(t, 0.0) * keep * net[t]),
                    "m3_per_week": round(net[t] * pi.volume(t) * 7, 1)}
                   for t in produced if net[t] > 0.5), key=lambda r: -r["isk_per_day"])
    # Stage 2 may use less than stage 1 bought (a factory runs slower): scale each market's share alike.
    bought, buy_day, unit_cost = [], 0.0, {}
    for t, q in bought_units.items():
        chs = sources.get(t) or {}
        scale = q / (sum(chs.values()) or 1.0)
        split = {ch: v * scale for ch, v in chs.items()}
        isk_day = sum((buy or {})[t][ch] * v for ch, v in split.items())
        buy_day += isk_day
        unit_cost[t] = isk_day / q if q > 0 else 0.0
        if q > 0.05:
            bought.append({"type_id": t, "item": pi.name(t), "tier": pi.tier(t), "units_per_day": round(q, 1),
                           "isk_per_unit": round(isk_day / q, 2), "isk_per_day": round(isk_day),
                           "m3_per_week": round(q * pi.volume(t) * 7, 1),
                           "sources": [{"channel": ch, "units_per_day": round(v, 1),
                                        "isk_per_unit": round((buy or {})[t][ch], 2)}
                                       for ch, v in sorted(split.items(), key=lambda kv: -kv[1])]})
    bought.sort(key=lambda r: -r["isk_per_day"])
    plan_basis(colonies, links, prices, unit_cost)

    # per-character summary + routes
    chars_out = []
    for c in eligible:
        mine = [x for x in colonies if x["character_id"] == c["character_id"]]
        sys_ids = sorted({x["system_id"] for x in mine})
        route = routing.pickup_route(area, hub["system_id"], sys_ids, d) if sys_ids else None
        chars_out.append({
            "character_id": c["character_id"], "name": c["name"], "slots": int(c["slots"]),
            "used": len(mine), "value_per_day": sum(x["value_per_day"] for x in mine),
            "m3_per_week": round(sum(x["m3_per_week"] for x in mine)),
            "systems": [planets_name for planets_name in sorted({x["system"] for x in mine})],
            "route": route,
        })

    # #499: the fleet's rounds, for characters that fly together (compare.rounds_per_week)
    fleet_systems: Dict[int, set] = defaultdict(set)
    fleet_fills: Dict[int, list] = defaultdict(list)
    for x in colonies:
        fleet_systems[x["character_id"]].add(x["system_id"])
        fleet_fills[x["character_id"]].append((x.get("upkeep") or {}).get("fill_days"))
    fleet_routes = rounds.fleet_routes({c: frozenset(v) for c, v in fleet_systems.items()}, fleet_fills)

    contract_day = sum(contracts.values())   # #474: per-contract courier prices the solve paid for, per day
    kept_day = sum(r["isk_per_day"] for r in kept)
    revenue = sum(r["isk_per_day"] for r in sold) + kept_day - buy_day - contract_day
    tax_day = sum(x["tax_per_day"] for x in colonies)
    used_sys = sorted({x["system_id"] for x in colonies})
    miners = sum(1 for x in colonies if x["kind"] == "miner")
    totals = {
        "isk_per_day": round(revenue - tax_day),
        "isk_per_week": round((revenue - tax_day) * 7),
        "m3_per_week": round(sum(x["m3_per_week"] for x in colonies)),
        "systems": len(used_sys),
        "system_visits": sum(len(c["systems"]) for c in chars_out),
        "route_jumps": sum(c["route"]["round_trip_jumps"] for c in chars_out if c["route"]),
        "colonies": len(colonies),
        "slots_total": total_slots,
        "miners": miners,
        "factories": len(colonies) - miners,
        "restarts_per_week": round(miners * 7 / max(0.5, s.cycle_days), 1),
        "transfers": len(transfer_rows),
        "max_tier_used": max((x["tier"] for x in colonies), default=0),
        "buy_isk_per_day": round(buy_day),
        "capital_isk": round(buy_day * capital_days(s)),
    }
    if kept:
        totals["kept_isk_per_day"] = round(kept_day)
    missing = sorted({pi.name(t) for t in (getattr(s, "keep", None) or {})} - {r["item"] for r in kept})
    if missing:
        high = [n for n in missing if pi.tier(pi.by_name[n.lower()]) > s.max_tier]
        rest = [n for n in missing if n not in high]
        if high:
            warnings.append(notices.note(
                "keep_tier", f"You use {notices.names(high)} yourself, but {'it is' if len(high) == 1 else 'they are'} above the tier this "
                f"plan may make. "
                f"Allow Up to P{max(pi.tier(pi.by_name[n.lower()]) for n in high)} at Products to make {'it' if len(high) == 1 else 'them'}.",
                steps=["tier"], level="info"))
        if rest:
            warnings.append(notices.note(
                "keep_none", f"You use {notices.names(rest)} yourself, but this plan doesn't make {'it' if len(rest) == 1 else 'them'}: "
                "the inputs don't fit your slots and planets here, or other products pay more even at what buying "
                f"{'it' if len(rest) == 1 else 'them'} would cost you.",
                steps=["sell"], level="info"))   # #509: in the headline, at what buying it would cost you
    if contract_day:
        totals["contract_out_isk_per_day"] = round(contracts.get("out", 0.0))
        totals["contract_in_isk_per_day"] = round(contracts.get("in", 0.0))
    # #410: name the cap that actually holds each factory below full speed (space, market, budget or inputs)
    caps = {t: sum(v.values()) for t, v in (buy_cap or {}).items() if v}
    saturated = {t for t, q in bought_units.items() if t in caps and caps[t] > 0 and q >= 0.99 * caps[t]}
    budget_bound = s.input_budget_isk > 0 and buy_day * capital_days(s) >= 0.99 * float(s.input_budget_isk)
    for col in colonies:
        st = instances[col["idx"]]["setup"]
        own_buy = {t: from_market.get(col["idx"], {}).get(pi.name(t), 0.0) for t in st.inputs}
        room = col.pop("storage_share", None)
        col["limit"] = None if col["kind"] == "miner" else dropouts.row_limit(
            col["utilisation"], room, own_buy, saturated, budget_bound)
    free = total_slots - len(colonies)
    if free > 0:
        room = sorted((len(x["planets"]) for x in scope.values()), reverse=True)[:s.max_systems or None]
        warnings.append(notices.unused_slots(free, s.max_systems, s.max_jumps, s.per_planet, sum(room), len(colonies),
                                             characters=len(eligible),   # the solve's cap: one per character
                                             miners=sum(c["kind"] == "miner" for c in colonies),
                                             rounds_every=compare.visit_every_days(s) if flags["rounds_bound"] else None))
    if flags["timed_out"]:
        warnings.append(notices.solver_timed_out())
    if not prices or not any(prices.values()):
        warnings.append(notices.note("no_prices", "No market prices loaded, so ISK values are 0. Refresh prices."))
    return {
        "hub": hub["name"], "hub_id": hub["system_id"], "systems_in_scope": len(scope),
        "solve_seconds": round(time.time() - t0, 2), "head_yield": head_yield,
        "colonies": colonies, "characters": chars_out, "fleet_routes": fleet_routes, "removals": removals,
        "transfers": transfer_rows, "sold": sold, "kept": kept, "bought": bought, "totals": totals, "warnings": warnings,
        "templates_needed": sorted({x["template_file"] for x in colonies}),
        # not downloaded here: the zip can't include them, so the page says so (#543)
        "templates_missing": dalshooth.missing([x["template_file"] for x in colonies]),
        "tier_need": {**tier_need(pi, s, templates, colonies, prices, buy, buy_cap=buy_cap, characters=eligible,
                                  planet_types={p["type"] for p in planets.values()
                                                if p["system_id"] in scope and p.get("type")},
                                  per_colony=(revenue - tax_day) / len(colonies) if colonies else None),
                      # #555: the customs tax the higher tiers were judged at, and whether it's the fallback
                      # (Assumptions) rather than a rate read from your customs offices
                      "customs": {"pct": float(s.poco_tax_pct), "assumed": any(sid not in poco for sid in scope)}},
        "never_produce": never,     # "Never produce", as PI product names (the plan result's checkboxes)
        # factories stage 2 dropped or slowed below KEPT_SHARE of their plan (`plan` tries once without them)
        "_cut": sorted({pi.name(x["setup"].product) for i, x in enumerate(instances)
                                        if x["setup"].inputs and stage1_util[i]
                                        and (i not in owner or (x["util"] or 0) < stage1_util[i] * KEPT_SHARE)}),
        # #474: per-unit values the sold rows count that differ from the values the plan was solved with
        "counted_values": {t: round(v, 2) for t, v in realized.items()},
    }


def step_margins(pi: PIData, s: Settings, prices: Dict[int, float],
                 buy: Optional[BuyCosts] = None) -> Dict[str, dict]:
    """Per tier, the product whose factory step pays best: its value over what its inputs cost, after
    customs. Each input counts at the cheaper of buying it (when the pilot buys) and what it would sell
    for (the ISK your own input could have made instead). {tier: {product, pct, buying}}."""
    def unit(t: int) -> float:
        own = prices.get(t, 0.0)
        bought = min((buy or {}).get(t, {}).values(), default=0.0)
        return min(own, bought) if own > 0 and bought > 0 else (own or bought)
    out: Dict[str, dict] = {}
    for tier in (2, 3, 4):
        best = None
        for t in pi.of_tier(tier):
            r = pi.recipe(t)
            if not r or prices.get(t, 0) <= 0:
                continue
            cost = sum(q * unit(x) for x, q in r.inputs.items())
            if cost <= 0 or any(unit(x) <= 0 for x in r.inputs):
                continue
            gain = (r.output_qty * prices[t] - cost - eco.export_tax(pi, s, {t: r.output_qty})
                    - eco.import_tax(pi, s, dict(r.inputs)))
            if best is None or gain / cost > best[1]:
                best = (t, gain / cost)
        if best:
            out[str(tier)] = {"product": pi.name(best[0]), "pct": round(best[1] * 100), "buying": bool(buy)}
    return out


def tier_need(pi: PIData, s: Settings, templates: List[dict], colonies: List[dict],
              prices: Optional[Dict[int, float]] = None, buy: Optional[BuyCosts] = None,
              buy_cap: Optional[BuyCaps] = None, characters: Optional[List[dict]] = None,
              planet_types: Optional[set] = None, per_colony: Optional[float] = None) -> dict:
    """Why a plan stops below the tier it may use: what one factory of each higher tier eats, in miners,
    and how much the best factory step of each tier pays over its inputs.

    `factory_miners[tier]` is how many of this plan's average miners one typical factory of that tier
    needs at full speed; `miners` how many miners the plan has; `margins[tier]` = step_margins. Empty
    values where it can't be told. `dropouts[tier]` (#410, when `characters` and `planet_types` are given) says
    where that tier's most promising candidates dropped out (planner/dropouts.py)."""
    miners = [x for x in colonies if x["kind"] == "miner"]
    p1 = sum(sum(x["out_per_day"].values()) for x in miners)
    per_miner = p1 / len(miners) if miners else 0.0
    out = {"allowed": int(s.max_tier), "used": max((x["tier"] for x in colonies), default=0),
           "miners": len(miners), "factory_miners": {}, "buying": bool(buy),
           "teamwork": bool(s.cross_character), "margins": step_margins(pi, s, prices or {}, buy)}
    if characters is not None and planet_types is not None and out["used"] >= 1:
        out["dropouts"] = dropouts.explain(pi, s, out["used"], templates, characters, planet_types, prices or {},
                                           buy, buy_cap, capital_days(s), per_colony)
    if per_miner <= 0:
        return out
    for tier in range(2, 5):
        need = setups.factory_p1_need(pi, templates, tier)
        if need:
            out["factory_miners"][str(tier)] = max(1, round(need / per_miner))
    return out


ALTERNATIVES = [
    ("least", "Set and forget", 0),
    ("balanced", "Balanced", 50),
    ("max", "Max ISK", 100),
]


def alternatives(pi: PIData, s: Settings, area: dict, systems: Dict[int, dict], characters: List[dict],
                 prices: Dict[int, float], templates: List[dict], overrides: Optional[dict] = None,
                 head_yield: Optional[float] = None, buy: Optional[BuyCosts] = None,
                 buy_cap: Optional[BuyCaps] = None, sell_channels: Optional[dict] = None) -> List[dict]:
    """The same settings planned for each goal, each at its default value of the pilot's time."""
    out = []
    for code, name, effort in ALTERNATIVES:
        ss = copy.deepcopy(s)
        ss.effort, ss.hour_isk = effort, -1.0   # same time limit as the live plan, so the cards match it
        res = plan(pi, ss, area, systems, characters, prices, templates, overrides, head_yield, buy, buy_cap,
                   sell_channels)
        out.append({"code": code, "name": name, "effort": effort, "error": res.get("error"),
                    "totals": res.get("totals", {}),
                    "mix": _mix(res.get("colonies", []))})
    return mark_dominated(out)


def mark_dominated(out: List[dict]) -> List[dict]:
    """Goal cards (ALTERNATIVES order, in place): valuing time lower must never show less ISK. Stage 2 (fitting
    chains onto characters) and the solver's small optimality gap can make such a plan come out a little lower; in
    that case show the better plan for that option and point its card at that goal."""
    best = None
    for a in out:
        isk = a["totals"].get("isk_per_day")
        if isk is None:
            continue
        if best is not None and isk <= best["totals"]["isk_per_day"]:
            a.update(totals=best["totals"], mix=best["mix"], effort=best["effort"], same_as=best["name"],
                     dominated=True)
        else:
            a["dominated"] = False
            best = a
    return out


def yield_sensitivity(pi: PIData, s: Settings, area: dict, systems: Dict[int, dict], characters: List[dict],
                      prices: Dict[int, float], templates: List[dict], overrides: Optional[dict] = None,
                      head_yield: Optional[float] = None, buy: Optional[BuyCosts] = None,
                      buy_cap: Optional[BuyCaps] = None, factors=(0.5, 2.0),
                      sell_channels: Optional[dict] = None) -> List[dict]:
    """The same settings re-planned at other P0 yields: shows how much the estimate matters."""
    base = head_yield or s.head_yield_per_hour
    out = []
    for f in factors:
        res = plan(pi, s, area, systems, characters, prices, templates, overrides, base * f, buy, buy_cap,
                   sell_channels=sell_channels)
        out.append({"factor": f, "head_yield": round(base * f), "error": res.get("error"),
                    "isk_per_day": res.get("totals", {}).get("isk_per_day"),
                    "colonies": len(res.get("colonies", [])),     # 0: nothing pays for the time it takes
                    "mix": _mix(res.get("colonies", []))})
    return out


def _mix(colonies: List[dict]) -> str:
    c = defaultdict(int)
    for x in colonies:
        c[f"P{x['tier']} {'factory' if x['kind'] == 'factory' else 'miner'}"] += 1
    return ", ".join(f"{v}× {k}" for k, v in sorted(c.items()))
