"""One shipping path for every courier batch: a flat-priced jump-freight contract never stands in for a cheap
courier a few jumps away, and a batch no courier pays to ship isn't counted as income.

Offline and fictional: the home is made up; the fixed pickups are Humpback's (R-ARKN, O4T-Z5), reached through
the cached gate distances, and the jump-freight price is a synthetic Black Frog quote kept like a real one.
"""
import asyncio
import copy
import json
import time
from pathlib import Path

import pytest

from astracore import config, db
from astracore.modules.pi import service
from astracore.modules.pi.planner import courier_reach, selling
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import carrier
from astracore.modules.pi.static_data.sde_loader import PIData

HOME = "Fictional deep null"
M, BN = 1e6, 1e9
METADATA = json.loads((Path(__file__).parent / "fixtures/sterile_conduits_metadata.json").read_text())
PI = PIData.from_json(METADATA["pi"])
P4, WATER = METADATA["target"], 3645          # 50 m³ and 0.38 m³ a unit


@pytest.fixture(autouse=True)
def humpback_and_black_frog(monkeypatch):
    monkeypatch.setattr(config, "COURIERS", ["humpback", "blackfrog"])
    for p in carrier.PROVIDERS:
        db.kv_set(p.routes_key, {})
        db.kv_set(p.quotes_key, {})
    carrier.use_own([])
    db.kv_set(courier_reach._key(HOME), None)
    # Black Frog quotes a flat price per contract from the home itself, about a billion ISK from deep null-sec.
    now = time.time()
    db.kv_set(carrier.BLACK_FROG.quotes_key, {"routes": {
        f"{HOME}|{hub}": {"at": now, "route": carrier.black_frog_route(HOME, hub, price)}
        for hub, price in ((carrier.JITA, 925 * M), (carrier.AMARR, 800 * M))}})
    yield
    db.kv_set(carrier.BLACK_FROG.quotes_key, {})
    db.kv_set(courier_reach._key(HOME), None)


def pickup_in_reach(jumps=8):
    db.kv_set(courier_reach._key(HOME), {"checked": ["O4T-Z5", "R-ARKN"], "jumps": {"R-ARKN": jumps, "O4T-Z5": jumps + 1}})


def settings(**kw):
    base = dict(max_tier=4, hub_system=HOME, use_buyback=False, use_sell_orders=False, use_local=False,
                use_coalition=False, ship_every_days=7)
    return Settings(**{**base, **kw})


# --- where couriers start -----------------------------------------------------------------------------------
def test_a_pickup_in_reach_beats_a_jump_freighter_that_picks_up_at_home():
    s = settings()
    assert carrier.quoted_from(HOME)
    assert selling.courier_origin(HOME, None, s) == (HOME, 0)          # nothing else known: the jump freighter
    pickup_in_reach(8)
    assert selling.courier_origin(HOME, None, s) == ("R-ARKN", 8)
    # the staging trip is part of the comparison: 8 jumps there and back at your hour, plus the courier's fee
    assert selling.shipping_cost("R-ARKN", 8, s) < selling.shipping_cost(HOME, 0, s) == 800 * M
    assert selling.coverage(HOME, None, s)["stage"] == {"pickup": "R-ARKN", "jumps": 8, "provider": "Humpback"}


def test_a_cheap_courier_at_home_still_beats_a_long_staging_trip():
    db.kv_set(carrier.BLACK_FROG.quotes_key, {"routes": {
        f"{HOME}|{carrier.JITA}": {"at": time.time(), "route": carrier.black_frog_route(HOME, carrier.JITA, 20 * M)}}})
    pickup_in_reach(14)
    assert selling.courier_origin(HOME, None, settings()) == (HOME, 0)


def test_plans_look_for_a_pickup_even_when_a_quoting_courier_serves_the_home(monkeypatch):
    calls = []

    async def ensure(esi, dropoff, a=None):
        calls.append(dropoff)
        pickup_in_reach(8)

    monkeypatch.setattr(courier_reach, "ensure", ensure)
    loop = asyncio.new_event_loop()
    try:
        loop.run_until_complete(service.courier_reach(HOME, None))
        loop.run_until_complete(service.courier_reach(HOME, None))   # known now: not asked again
    finally:
        loop.close()
    assert calls == [HOME]
    assert selling.courier_origin(HOME, None, settings()) == ("R-ARKN", 8)


# --- the batch ships the way the plan valued it -------------------------------------------------------------
BOOKS = {P4: {"jita_buy": 3_000_000.0, "amarr_buy": 3_100_000.0}}


def test_the_batch_ships_from_the_pickup_the_values_were_priced_from():
    pickup_in_reach(8)
    s = settings()
    origin, jumps = selling.courier_origin(HOME, None, s)
    values = selling.channel_values(PI, s, BOOKS, P4, HOME, origin=origin)
    plan = selling.sell_plan(PI, s, BOOKS, HOME, {P4: 100}, per_day=False, local=False, origin=origin,
                             origin_jumps=jumps)
    [batch] = plan["batches"]
    assert batch["channel"] == max(values, key=values.get) == "amarr_buy"        # the planned hub
    c = batch["contract"]
    assert (c["courier"], c["from"], c["to"]) == ("Humpback", "R-ARKN", carrier.AMARR)
    assert c["reward"] == pytest.approx(5000 * 1250 + 0.01 * 300 * M)        # per m³ + 1%, nowhere near 800M
    assert not batch.get("hold") and plan["net_per_cycle"] == batch["net"] > 0
    assert "R-ARKN first (8 jumps)" in c["move_first"]


def test_a_jump_freight_contract_that_costs_more_than_the_batch_is_not_income():
    s = settings()
    plan = selling.sell_plan(PI, s, BOOKS, HOME, {P4: 100}, per_day=False, local=False, origin=HOME)
    [batch] = plan["batches"]
    # The planned hub stays (it used to swap Jita and Amarr until the loop ran out, ending at Jita).
    assert batch["channel"] == "amarr_buy" and batch["contract"]["reward"] == 800 * M
    assert batch["hold"] and batch["unpaid"] and batch["net"] < 0 and plan["net_per_cycle"] == 0
    assert batch["note"].startswith("No courier pays for this batch: Black Frog charges 800.0M")
    assert "about 0 m³" not in batch["note"]


def test_a_batch_a_later_shipment_pays_for_says_how_much_to_wait_for():
    pickup_in_reach(8)
    s = settings(use_amarr=False)
    plan = selling.sell_plan(PI, s, BOOKS, HOME, {P4: 2}, per_day=False, local=False, origin="R-ARKN",
                             origin_jumps=8)
    [batch] = plan["batches"]                              # 100 m³ worth 6M against a 5M minimum fee
    assert batch["hold"] and not batch.get("unpaid")
    assert batch["note"].startswith("Too small for Humpback's minimum fee (5.0M)")
    need = float(batch["note"].split("about ")[1].split(" m³")[0].replace(",", ""))
    assert 100 < need <= selling.HOLD_MAX_BATCHES * 100
    assert carrier.shipment_fee(carrier.route("R-ARKN", carrier.JITA), need, need * 60_000) <= 0.25 * need * 60_000


def test_cheap_bulky_goods_ship_when_a_bigger_batch_would_not_help():
    # #435: the fee per m³ is the problem, not the minimum fee, so waiting for more never helps.
    pickup_in_reach(8)
    s = settings(use_amarr=False)
    books = {WATER: {"jita_buy": 1000.0}}
    plan = selling.sell_plan(PI, s, books, HOME, {WATER: 200_000}, per_day=False, local=False, origin="R-ARKN",
                             origin_jumps=8)
    [batch] = plan["batches"]
    assert not batch.get("hold") and batch["net"] > 0 and plan["net_per_cycle"] == batch["net"]
    assert "a bigger batch wouldn't change that" in batch["note"] and "about" not in batch["note"]


def test_paying_m3_finds_the_smallest_shipment_that_pays():
    hump = carrier.route("O4T-Z5", carrier.JITA)
    # 5M minimum fee, 1,250 ISK/m³ + 1%: goods worth 10,000 ISK/m³ pay from 5M / (0.25 × 10,000) = 2,000 m³
    assert carrier.paying_m3(hump, 10_000, 9_000, 0.25, 10_000) == pytest.approx(2000, abs=100)
    assert carrier.paying_m3(hump, 2_000, 1_500, 0.25, 1e6) is None     # 1,270 ISK/m³ is over a quarter at any size
    flat = carrier.black_frog_route(HOME, carrier.JITA, 925 * M)
    assert carrier.paying_m3(flat, 28_000, 26_000, 0.25, 4 * 21_500) is None


# --- the headline only counts what a shipment pays out ------------------------------------------------------
def test_unpaid_products_come_off_the_plan_and_the_income_check_adds_up():
    res = {"totals": {"isk_per_day": 41_000_000, "isk_per_week": 287_000_000},
           "sold": [{"item": "Fictional P2", "isk_per_day": 75_000_000}, {"item": "Fictional P1", "isk_per_day": 5_000_000}],
           "colonies": [{"tax_per_day": 9_000_000}], "warnings": [],
           "selling": {"every_days": 7, "net_per_day": 5_000_000 + 0, "origin": HOME, "dropoff": HOME, "batches": [
               {"channel": "jita_buy", "items": {"Fictional P2": 1}, "hold": True, "unpaid": True, "net": -300_000_000},
               {"channel": "amarr_buy", "items": {"Fictional P1": 1}, "net": 35_000_000}]}}
    res["totals"]["buy_isk_per_day"] = 30_000_000
    service.unpaid_off(res)
    assert res["totals"]["unpaid_isk_per_day"] == 75_000_000
    assert res["totals"]["isk_per_day"] == -34_000_000 and res["totals"]["isk_per_week"] == -238_000_000
    [note] = res["warnings"]
    assert note["code"] == "courier_unpaid" and "Fictional P2" in note["text"] and "75.0M" in note["text"]
    check = service.income_check(res)
    assert check["unpaid"] == 75_000_000 and check["held"] == 0
    assert check["paid"] == check["plan"] + check["customs"] + check["inputs"] + check["fuel"] - check["held"] + check["other"]
    assert check["other"] == 0


# --- the round trips to the pickup (#475) -------------------------------------------------------------------
def staged_plan(out_m3, in_m3, origin="R-ARKN", jumps=8):
    """A solved plan's selling and buying as haul.stage reads them: one courier batch from `origin`, one bought
    input a courier brings from Amarr (1 m³ a unit)."""
    return {"selling": {"dropoff": HOME, "origin": origin, "origin_jumps": jumps, "batches": [
                {"channel": "jita_buy", "m3": out_m3, "contract": {"type": "Courier", "from": origin, "to": carrier.JITA,
                                                                   "collateral": 10 * M}}]},
            "bought": [{"units_per_day": in_m3 / 7, "m3_per_week": in_m3, "sources": [
                {"channel": "amarr_order", "units_per_day": in_m3 / 7, "isk_per_unit": 1000.0}]}]}


def test_the_trip_to_the_pickup_is_counted_in_loads_of_the_self_haul_ship():
    from astracore.modules.pi.planner import compare, haul
    s = settings()
    one = haul.stage(staged_plan(100_000, 120_000), s)
    assert (one["trips"], one["trips_per_week"], one["ship"], one["capacity_m3"]) == (1, 1.0, "freighter", haul.TRIP_CAPACITY_M3)
    assert one["minutes_per_week"] == 2 * 8 * compare.MIN_PER_JUMP
    assert one["text"] == "≈ 1 trip of 8 jumps a week in a freighter"
    three = haul.stage(staged_plan(100_000, 3 * haul.TRIP_CAPACITY_M3 - 1), s)      # inputs back fill 3 loads
    assert three["trips"] == 3 and three["minutes_per_week"] == 3 * one["minutes_per_week"]
    assert haul.stage(staged_plan(100_000, 0), settings(ship_every_days=3.5))["trips_per_week"] == 2.0
    jf = haul.stage(staged_plan(400_000, 0), settings(self_haul_ship="Anshar"))
    assert jf["capacity_m3"] == haul.JF_CAPACITY_M3 and jf["trips"] == 2 and jf["text"].endswith("in an Anshar")
    assert haul.stage(staged_plan(100_000, 0, origin=HOME, jumps=0), s) is None             # couriers start at home
    # the time estimate counts those trips instead of one round trip per batch
    res = {**staged_plan(100_000, 3 * haul.TRIP_CAPACITY_M3 - 1), "colonies": [{"character_id": 1}],
           "totals": {"colonies": 1, "systems": 1, "restarts_per_week": 0}}
    base = compare.effort_minutes(res["totals"], s, 1)
    res["stage_trip"] = three
    facts = compare.plan_facts(res, s)
    assert facts["minutes_per_week"] == pytest.approx(base + three["minutes_per_week"])
    assert facts["stage_text"] == "≈ 3 trips of 8 jumps a week in a freighter"


def test_the_solve_charges_each_trip_to_the_pickup():
    from astracore.modules.pi.planner import haul
    from astracore.modules.pi.settings import time_weights
    s = settings()
    assert time_weights(s)["stage_trip"] == {}
    s.stage_jumps = 8
    assert time_weights(s)["stage_trip"] == {"isk": haul.stage_trip_isk(s, 8), "load": haul.TRIP_CAPACITY_M3}
    assert haul.stage_trip_isk(s, 8) == pytest.approx(haul.charge_hour_isk(s) / 60 * 24)
    s.use_self_haul = True
    assert time_weights(s)["stage_trip"] == {}        # your own trip to the hub already carries it


def test_the_pickup_path_has_to_pay_for_its_trips_or_the_plan_ships_from_home(monkeypatch):
    pickup_in_reach(8)
    s = settings()
    ctx = {"s": s, "dropoff": HOME, "origin": "R-ARKN", "origin_jumps": 8, "solve_s": s, "local": False}
    cheap = staged_plan(10_000, 0)
    # Humpback from the pickup and one 8-jump round trip cost far less than Black Frog's 925M from home.
    assert service._courier_costs(ctx, cheap, "R-ARKN", 8) < service._courier_costs(ctx, cheap, HOME, 0)
    # A flat 20M a contract from home beats per-m³ fees plus six freighter round trips for 2,000,000 m³ of inputs.
    db.kv_set(carrier.BLACK_FROG.quotes_key, {"routes": {
        f"{a}|{b}": {"at": time.time(), "route": carrier.black_frog_route(a, b, 20 * M)}
        for hub in (carrier.JITA, carrier.AMARR) for a, b in ((HOME, hub), (hub, HOME))}})
    heavy = staged_plan(10_000, 2_000_000)
    assert service._courier_costs(ctx, heavy, HOME, 0) < service._courier_costs(ctx, heavy, "R-ARKN", 8)
    solved = []

    def plan_at(c):
        solved.append(c["origin"])
        return {**heavy, "colonies": [{}], "totals": {"isk_per_day": 50 * M if c["origin"] == HOME else 60 * M},
                "stage_trip": {"isk_per_day": 0} if c["origin"] == HOME else {"isk_per_day": 15 * M}}

    monkeypatch.setattr(service, "_plan_at", plan_at)
    monkeypatch.setattr(service, "_price_from", lambda c, origin, jumps: c.update(origin=origin, origin_jumps=jumps))
    res = service._run_plan(ctx)
    assert solved == ["R-ARKN", HOME] and res["totals"]["isk_per_day"] == 50 * M   # 60M less 15M of trips < 50M


# --- every page names the pickup the planner chose (QA of #476) ---------------------------------------------
def test_every_page_names_the_planners_pickup_with_the_same_hour_value():
    """A pilot whose hour is worth 90M (the passive goal) and a 60M flat contract from home: the trip to a pickup
    8 jumps away costs more than it saves, so the planner ships from home. The home panel, the selling coverage,
    the decision panel, Operate's hangar advice and the purchase checklist all say the same with the same settings,
    not at the 40M/h floor a caller without settings would use."""
    from astracore.modules.pi.planner import bases, checklist, haul, operate
    from astracore.modules.pi.settings import hour_value
    db.kv_set(carrier.BLACK_FROG.quotes_key, {"routes": {
        f"{a}|{b}": {"at": time.time(), "route": carrier.black_frog_route(a, b, 60 * M)}
        for hub in (carrier.JITA, carrier.AMARR) for a, b in ((HOME, hub), (hub, HOME))}})
    pickup_in_reach(8)
    passive = settings(effort=0)
    assert hour_value(passive) == 90 * M
    # the floor would pick the pickup: that is why every caller has to pass the planner's settings
    assert selling.courier_origin(HOME, None, None) == ("R-ARKN", 8)
    planner = selling.courier_origin(HOME, None, passive)
    assert planner == (HOME, 0)
    assert "stage" not in selling.coverage(HOME, None, passive)
    assert bases.reach(HOME, None, passive)["courier"]["system"] == HOME
    assert checklist.hauling_routes(HOME, None, settings=passive.__dict__)["jita"]["to"] == HOME
    g = {"location": "Fictional station", "system": HOME}
    hauled = [{"channel": "jita_self", "m3": 1000.0, "jita_value": 50 * M}]
    assert operate._reality(g, hauled, None, passive)["carrier"]["origin"] == HOME
    # one hour value for the trip everywhere: the stage figure, the solve and the comparison use the floor
    floor = settings(effort=100, hour_isk=0)
    trip = haul.stage(staged_plan(10_000, 0), floor)
    assert trip["isk_per_day"] == round(haul.stage_trip_isk(floor, 8) / 7) > 0


def test_once_a_plan_exists_every_page_follows_its_origin():
    """When the planner switched a plan to ship from home after the solve, the pages read the plan's origin
    instead of working it out again."""
    from astracore.modules.pi.planner import bases, checklist, operate
    pickup_in_reach(8)
    s = settings()
    assert selling.courier_origin(HOME, None, s) == ("R-ARKN", 8)         # before the plan: the pickup
    plan = {"hub": HOME, "selling": {"dropoff": HOME, "origin": HOME, "origin_jumps": 0, "batches": []}}
    assert selling.courier_origin(HOME, None, s, plan) == (HOME, 0)
    assert "stage" not in selling.coverage(HOME, None, s, plan)
    assert bases.reach(HOME, None, s, plan)["courier"]["system"] == HOME
    assert checklist.hauling_routes(HOME, None, settings=s.__dict__, plan=plan)["jita"]["to"] == HOME
    g = {"location": "Fictional station", "system": HOME}
    assert operate._reality(g, [{"channel": "jita_self", "m3": 1000.0, "jita_value": 50 * M}], None, s,
                            plan)["carrier"]["origin"] == HOME
    # a plan for another drop-off doesn't apply; a plan without any courier says so
    assert selling.courier_origin(HOME, None, s, {"selling": {"dropoff": "Elsewhere", "origin": "Elsewhere"}}) == ("R-ARKN", 8)
    db.kv_set(carrier.BLACK_FROG.quotes_key, {})
    assert selling.courier_origin(HOME, None, s, plan) == (None, 0)


# --- a home whose only courier is priced per contract (#474) ------------------------------------------------
def flat_only_plan(price, legs=("out_jita", "in_jita")):
    """The solve for a fictional home whose only courier is a flat-priced jump freighter (`price` a contract, both
    ways), no pickup in reach: products valued without the courier, the contracts charged per batch. `legs` = the
    contract legs expected (none when a pilot's own per-m³ courier from home is cheaper)."""
    from test_courier_reach import BOOKS, HOME as AREA_HOME, METADATA, PI as P4_PI, area
    from astracore.modules.pi.planner import optimizer
    db.kv_set(carrier.BLACK_FROG.quotes_key, {"routes": {
        f"{a}|{b}": {"at": time.time(), "route": carrier.black_frog_route(a, b, price)}
        for hub in (carrier.JITA, carrier.AMARR) for a, b in ((AREA_HOME, hub), (hub, AREA_HOME))}})
    s = Settings(max_tier=4, effort=100, hour_isk=0, per_planet=1, cycle_days=1, max_jumps=1, max_systems=1,
                 hub_system=AREA_HOME, use_amarr=False, use_buyback=False, use_sell_orders=False, use_local=False,
                 use_coalition=False, ship_every_days=7)
    origin, _ = selling.courier_origin(AREA_HOME, area(), s)
    assert origin == AREA_HOME
    s.contract_legs = selling.contract_legs(s, AREA_HOME, origin)
    assert set(s.contract_legs) == set(legs)
    values = selling.best_values(P4_PI, s, BOOKS, AREA_HOME, local=False, origin=origin)
    buy = selling.buy_costs(P4_PI, s, BOOKS, AREA_HOME, local=False, origin=origin)
    chars = [{"character_id": 1, "name": "Fictional pilot", "slots": 6, "ccu_level": 5, "colonies": []}]
    a = area()
    return optimizer.plan(P4_PI, s, a, {1: a["systems"]["1"]}, chars, values, METADATA["templates"],
                          head_yield=3000, buy=buy,
                          sell_channels=selling.sell_channels(P4_PI, s, BOOKS, AREA_HOME, False, origin))


def test_a_flat_contract_no_batch_pays_for_leaves_the_plan_empty_never_negative():
    res = flat_only_plan(100 * BN)               # no week of this plan is worth a 100 bn contract
    assert res["totals"]["isk_per_day"] >= 0
    assert not [c for c in res["colonies"] if c["product_id"] == METADATA["target"]]
    assert not res["totals"].get("contract_out_isk_per_day")


def test_a_flat_contract_a_batch_pays_for_is_charged_once_per_batch_both_ways():
    res = flat_only_plan(925 * M)                # a week of Sterile Conduits is worth billions: the contract pays
    t = res["totals"]
    assert [c for c in res["colonies"] if c["product_id"] == METADATA["target"]] and t["isk_per_day"] > 0
    # one contract a batch on each leg, taken off the headline at the collateral step the batch really pays:
    # products out (billions a week: above 925M), bought inputs back
    assert t["contract_out_isk_per_day"] > round(925 * M / 7) and t["contract_in_isk_per_day"] >= round(925 * M / 7)
    sales = sum(x["isk_per_day"] for x in res["sold"])
    assert abs(t["isk_per_day"] - (sales - t["buy_isk_per_day"] - t["contract_out_isk_per_day"]
                                   - t["contract_in_isk_per_day"] - sum(c["tax_per_day"] for c in res["colonies"]))) <= 3


def test_the_planner_never_presents_a_losing_plan_and_says_why():
    ctx = {"dropoff": HOME, "origin": HOME, "s": settings()}
    losing = {"colonies": [{}], "totals": {"isk_per_day": -33 * M}, "warnings": []}
    res = service._never_negative(ctx, losing)
    assert "error" in res and res["error"].startswith(f"Nothing pays from {HOME} with the couriers available: "
                                                      "Black Frog charges about 800.0M a contract")
    assert "your own courier rates" in res["error"] and res["error_steps"] == ["sell", "home", "area"]
    empty = {"colonies": [], "totals": {"isk_per_day": 0}, "warnings": []}
    assert "error" in service._never_negative(ctx, empty)          # empty because no flat contract pays
    paying = {"colonies": [{}], "totals": {"isk_per_day": 5 * M}}
    assert service._never_negative(ctx, paying) is paying
    pickup_in_reach(8)
    assert service._never_negative({**ctx, "origin": "R-ARKN"}, empty) is empty   # a per-m³ courier: not this case


def test_contract_legs_charge_a_full_contract_and_per_m3_routes_none():
    flat = carrier.black_frog_route(HOME, carrier.JITA, 925 * M)
    assert carrier.per_contract(flat) and carrier.unit_cost(flat, 1.0, 30_000) == 0
    charge = carrier.contract_charge(flat)
    assert charge["routes"] == [flat]
    # #546: one contract per collateral step, the 1 bn price first, up to Black Frog's 50 bn
    assert charge["options"][0] == {"load": 340_000.0, "max_collateral": 1 * BN, "isk": 925 * M, "provider": ""}
    assert charge["options"][-1]["max_collateral"] == 50 * BN and charge["options"][-1]["isk"] == 1925 * M
    pickup_in_reach(8)
    hump = carrier.route("R-ARKN", carrier.JITA)
    assert not carrier.per_contract(hump) and carrier.unit_cost(hump, 1.0, 30_000) == pytest.approx(1250 + 300)
    assert selling.contract_legs(settings(), HOME, "R-ARKN") == {}
    assert set(selling.contract_legs(settings(), HOME, HOME)) == {"out_jita", "out_amarr"}   # no way back quoted


def test_a_dominated_per_contract_route_adds_no_integer_to_the_solve(monkeypatch):
    """A cheaper per-m³ courier from the same home (here the pilot's own, both ways) wins the route, so the flat
    jump freighter is no contract leg and the solve gets no contract-count integer for it."""
    from test_courier_reach import HOME as AREA_HOME
    from astracore.modules.pi.planner import optimizer
    made = []
    real = optimizer.pulp.LpVariable

    def record(name, *a, **k):
        made.append(name)
        return real(name, *a, **k)

    monkeypatch.setattr(optimizer.pulp, "LpVariable", record)
    flat_only_plan(925 * M)
    assert {"trips_out_jita", "trips_in_jita"} <= set(made)          # the flat legs, when they're the only courier
    made.clear()
    carrier.use_own([{"id": "cheap", "name": "Fictional Freight", "pickup": AREA_HOME, "dest": carrier.JITA,
                      "region": "", "min_fee": 1 * M, "per_m3": 500.0, "collateral_pct": 0.5, "max_m3": 340_000,
                      "both_ways": True, "per_jump": 0, "jumps": 0, "corp_name": "", "corp_id": 0}])
    try:
        assert not carrier.per_contract(carrier.route(AREA_HOME, carrier.JITA))
        res = flat_only_plan(925 * M, legs=())
    finally:
        carrier.use_own([])
    assert not [n for n in made if n.startswith("trips_")]           # no contract (or trip) integer at all
    assert res["totals"]["isk_per_day"] > 0


def test_a_small_batch_to_the_pickup_goes_in_a_deep_space_transport():
    """#534: nobody flies a freighter (or a jump freighter) 8 gates for 19,000 m³: a batch that fits in as many
    Deep Space Transport trips is flown in one; a bigger one keeps the self-haul ship's fewer loads."""
    from astracore.modules.pi.planner import haul
    small = haul.stage(staged_plan(19_000, 0), settings())
    assert (small["ship"], small["capacity_m3"], small["trips"]) == (haul.DST, haul.DST_CAPACITY_M3, 1)
    assert small["text"] == "≈ 1 trip of 8 jumps a week in a Deep Space Transport"
    big = haul.stage(staged_plan(70_000, 0), settings())         # 2 DST trips vs 1 freighter load
    assert (big["ship"], big["trips"]) == ("freighter", 1)


def test_the_courier_at_home_is_priced_for_this_plans_batch():
    """#534: the "picks up here too" note prices the plan's own courier batch, not a reference 10,000 m³ / 1B."""
    from astracore.modules.pi import service
    plan = {"selling": {"batches": [
        {"channel": "jita_buy", "m3": 12_000, "jita_value": 95 * M},
        {"channel": "amarr_buy", "m3": 500, "jita_value": 5 * M, "hold": True},          # held: not this batch
        {"channel": "jita_self", "m3": 9_000, "jita_value": 50 * M}]}}                   # own trip: no courier
    assert service.courier_batch(plan) == (12_000, 95 * M)
    assert service.courier_batch({"selling": {"batches": []}}) == (0, 0)


# --- "Nothing pays" only when nothing the answers allow pays (#545) ------------------------------------------
EMPTY = {"colonies": [], "totals": {"isk_per_day": 0}, "warnings": []}


def paying(isk_week):
    return {"colonies": [{}], "totals": {"isk_per_day": isk_week / 7}, "warnings": []}


def fallback_ctx(monkeypatch, plan_at, **kw):
    """A home a flat-priced courier serves, with `plan_at` standing in for the solve; records every solve's answers."""
    s = settings(**{"use_jita": True, "use_amarr": True, **kw})
    solved = []

    def solve(c):
        a = c["solve_s"]
        solved.append((a.use_jita, a.use_amarr, a.ship_every_days))
        return copy.deepcopy(plan_at(a))

    monkeypatch.setattr(service, "_plan_at", solve)
    monkeypatch.setattr(service, "_price_from", lambda c, origin, jumps: c.update(buy={}))
    monkeypatch.setattr(service.areas, "utility", lambda r, s: r["totals"]["isk_per_day"])
    return {"s": s, "solve_s": copy.deepcopy(s), "dropoff": HOME, "origin": HOME, "origin_jumps": 0,
            "local": False, "pi": PI, "books": {}, "history": {}}, solved


def test_a_market_alone_that_pays_is_planned_when_both_markets_together_found_nothing(monkeypatch):
    """Perimeter, a jump from Jita: Jita alone made 44M a week, Jita and Amarr together "Nothing pays". A superset of
    markets never plans worse than one of them: each market alone is planned and the best one kept, and it says so."""
    alone = {(True, False): paying(44 * M), (False, True): paying(30 * M)}
    ctx, solved = fallback_ctx(monkeypatch, lambda a: alone.get((a.use_jita, a.use_amarr), EMPTY))
    res = service._run_plan(ctx)
    assert "error" not in res and res["totals"]["isk_per_day"] == pytest.approx(44 * M / 7)
    assert solved == [(True, True, 7), (True, False, 7), (False, True, 7)]      # the pilot's batch, never a bigger one
    note = next(w for w in res["warnings"] if w["code"] == "market_alone")
    assert note["text"].startswith("This plan ships only to Jita: with Amarr on as well") and note["steps"] == ["sell"]
    assert ctx["s"].use_amarr and ctx["solve_s"].use_amarr                      # the pilot's answers are unchanged


def test_a_plan_that_pays_takes_no_extra_solve(monkeypatch):
    ctx, solved = fallback_ctx(monkeypatch, lambda a: paying(10 * M))
    res = service._run_plan(ctx)
    assert solved == [(True, True, 7)]
    assert not [w for w in res["warnings"] if w["code"] in ("market_alone", "batch_assumed")]


def test_a_weekly_batch_no_contract_pays_for_plans_the_biggest_batch_and_says_so(monkeypatch):
    """One highsec character in Botane: a weekly batch doesn't pay for a flat contract, a batch every 28 days does.
    The plan is made with 28-day batches and says so, linking to Batches; the pilot's answer stays a week."""
    ctx, solved = fallback_ctx(monkeypatch, lambda a: paying(34 * M) if a.ship_every_days == 28 else EMPTY,
                               use_amarr=False)
    res = service._run_plan(ctx)
    assert "error" not in res and solved == [(True, False, 7), (True, False, 28)]   # one market: no market-alone solve
    note = res["warnings"][0]
    assert note["code"] == "batch_assumed" and note["steps"] == ["batch"] and note["level"] == "warn"
    assert note["text"].startswith("This plan ships a batch every 28 days: a batch every 7 days doesn't pay")
    assert res["batch_assumed"] == {"asked_days": 7, "planned_days": 28}
    assert ctx["s"].ship_every_days == ctx["solve_s"].ship_every_days == 7


def test_nothing_pays_only_once_every_market_and_the_biggest_batch_were_tried(monkeypatch):
    ctx, solved = fallback_ctx(monkeypatch, lambda a: EMPTY)
    res = service._run_plan(ctx)
    assert solved == [(True, True, 7), (True, False, 7), (False, True, 7),
                      (True, True, 28), (True, False, 28), (False, True, 28)]
    assert res["error_lead"].endswith("more than a batch every 28 days earns, and no cheaper courier picks up within "
                                      "reach.")
    assert "batch" not in [h.get("step") for h in res["error_help"]]            # already tried: not suggested
    # monthly batches already: no bigger one to try
    ctx, solved = fallback_ctx(monkeypatch, lambda a: EMPTY, use_amarr=False, ship_every_days=28)
    assert "error" in service._run_plan(ctx) and solved == [(True, False, 28)]
    # an error that markets or batches don't change passes straight through
    ctx, solved = fallback_ctx(monkeypatch, lambda a: {"error": "No area selected yet."})
    assert service._run_plan(ctx)["error"] == "No area selected yet." and solved == [(True, True, 7)]


def test_a_search_that_stopped_without_a_whole_plan_also_tries_each_market(monkeypatch):
    from astracore.modules.pi.planner import optimizer
    ctx, solved = fallback_ctx(monkeypatch, lambda a: {"error": optimizer.NO_WHOLE_PLAN} if a.use_amarr
                               else paying(5 * M))
    res = service._run_plan(ctx)
    assert res["totals"]["isk_per_day"] == pytest.approx(5 * M / 7)
    assert solved[:2] == [(True, True, 7), (True, False, 7)]
