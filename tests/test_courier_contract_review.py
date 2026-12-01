"""Per-contract couriers (#474) after review: the demand check's fallbacks carry the contract, the split value is
the one every figure of a plan uses, and the headline charges the collateral step a batch really pays.

Fictional home and books (tests/test_courier_reach.py); synthetic Black Frog quotes. Offline.
"""
import time

import pytest

from astracore import config, db
from astracore.modules.pi import service
from astracore.modules.pi.planner import courier_reach, demand, optimizer, selling
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import carrier
from test_courier_reach import BOOKS as _BOOKS, HOME, METADATA, PI, area

M, BN = 1e6, 1e9
P4, WATER = METADATA["target"], 3645


def flat_quotes(out_price, in_price=None):
    db.kv_set(carrier.BLACK_FROG.quotes_key, {"routes": {
        f"{a}|{b}": {"at": time.time(), "route": carrier.black_frog_route(a, b, price)}
        for hub in (carrier.JITA, carrier.AMARR)
        for a, b, price in ((HOME, hub, out_price), (hub, HOME, in_price or out_price))}})


@pytest.fixture(autouse=True)
def flat_only(monkeypatch):
    monkeypatch.setattr(config, "COURIERS", ["humpback", "blackfrog"])
    monkeypatch.setattr(config, "HOME_REGIONS", ["Fictional region"])
    for p in carrier.PROVIDERS:
        db.kv_set(p.routes_key, {})
        db.kv_set(p.quotes_key, {})
    carrier.use_own([])
    db.kv_set(courier_reach._key(HOME), None)
    yield
    db.kv_set(carrier.BLACK_FROG.quotes_key, {})


def test_a_thin_home_batch_isnt_floored_at_a_contract_it_cant_pay_for():
    """Water sold at home, buyers there for 100 units, a 70,000-unit batch: the fallback "courier to Jita" has to pay
    a 925M contract for 26,600 m³ worth 31.5M, so it is no fallback and the batch is cut to what it fetches."""
    flat_quotes(925 * M)
    books = {WATER: {"jita_buy": 450.0, "jita_buy_depth": [[450.0, 10_000_000]],
                     "home_buy": 400.0, "home_buy_depth": [[400.0, 100]]}}
    s = Settings(hub_system=HOME, use_amarr=False, use_buyback=False, use_sell_orders=False, use_local=True,
                 use_coalition=False, ship_every_days=7)
    units = {WATER: 10_000}
    rows = selling.compare_table(PI, s, books, HOME, [WATER], local=True, origin=HOME, units_per_day=units)
    assert "jita_buy" not in rows[0]["channels"] and "local_buy" in rows[0]["channels"]
    sp = {"every_days": 7, "batches": [{"channel": "local_buy", "items": {PI.name(WATER): 70_000}}]}
    a = demand.assess(PI, s, books, {}, sp, rows, units)
    assert a["rows"][0]["alternative"] is None
    solved_with = max(selling.channel_values(PI, s, books, WATER, HOME, local=True, origin=HOME).values())
    real = demand.realistic_values(a, {WATER: solved_with})
    assert real and real[WATER] < 0.01 * solved_with
    # without a batch size the table spreads the contract over a full one, as before #474: still more than Water earns
    full = carrier.courier_variable_per_unit(carrier.route(HOME, carrier.JITA), PI.volume(WATER), 450.0)
    assert full > 450.0
    assert "jita_buy" not in selling.compare_table(PI, s, books, HOME, [WATER], local=True, origin=HOME)[0]["channels"]
    # a dearer product the full contract doesn't eat keeps the channel, less its share of the contract
    books[WATER] = {**books[WATER], "jita_buy": 45_000.0}
    spread = selling.compare_table(PI, s, books, HOME, [WATER], local=True, origin=HOME)[0]["channels"]["jita_buy"]
    full = carrier.courier_variable_per_unit(carrier.route(HOME, carrier.JITA), PI.volume(WATER), 45_000.0)
    assert spread == pytest.approx(45_000.0 * (1 - s.sales_tax_pct / 100) - full, abs=0.01)


def solve(out_price, in_price):
    flat_quotes(out_price, in_price)
    books = {**_BOOKS, P4: {**_BOOKS[P4], "home_buy": 2_000_000.0}}   # a home buyer at 2/3 of Jita
    s = Settings(max_tier=4, effort=100, hour_isk=0, per_planet=1, cycle_days=1, max_jumps=1, max_systems=1,
                 hub_system=HOME, use_amarr=False, use_buyback=False, use_sell_orders=False, use_local=True,
                 use_coalition=False, ship_every_days=7)
    origin, _ = selling.courier_origin(HOME, area(), s)
    s.contract_legs = selling.contract_legs(s, HOME, origin)
    values = selling.best_values(PI, s, books, HOME, local=True, origin=origin)
    buy = selling.buy_costs(PI, s, books, HOME, local=True, origin=origin)
    chars = [{"character_id": 1, "name": "Fictional pilot", "slots": 6, "ccu_level": 5, "colonies": []}]
    a = area()
    res = optimizer.plan(PI, s, a, {1: a["systems"]["1"]}, chars, values, METADATA["templates"], head_yield=3000,
                         buy=buy, sell_channels=selling.sell_channels(PI, s, books, HOME, True, origin))
    return res, values


def test_the_split_value_is_the_one_the_colonies_the_rows_and_the_export_use():
    """A 4 bn contract to Jita doesn't pay, so P4 goes to the home buyer: every figure counts it there."""
    res, values = solve(4000 * M, 300 * M)
    row = next(x for x in res["sold"] if x["type_id"] == P4)
    counted = row["isk_per_day"] / row["units_per_day"]
    assert counted < 0.7 * values[P4]                                   # not the Jita value it was solved with
    assert res["counted_values"][P4] == pytest.approx(counted, rel=1e-3)
    ex = optimizer.export_rows(res)
    assert abs(ex["rest"]) <= max(5, 0.001 * abs(ex["total"]))           # colony rows add up to the headline
    assert sum(r["isk_per_day"] for r in ex["rows"]) + ex["rest"] + ex["contracts"] + ex["unpaid"] - ex["fuel"] \
        == ex["total"]


def test_the_headline_charges_the_collateral_step_the_batch_really_pays():
    res, _ = solve(925 * M, 925 * M)
    t = res["totals"]
    week = sum(x["isk_per_day"] for x in res["sold"] if x["type_id"] == P4) * 7
    assert week > 5 * BN                                                  # a batch worth billions
    assert t["contract_out_isk_per_day"] * 7 >= carrier.courier_fee(carrier.route(HOME, carrier.JITA), 1000, 5 * BN) - 7
    assert t["contract_out_isk_per_day"] * 7 > 925 * M                    # not the 1 bn price the solve chose with


def test_the_losing_plan_message_names_the_kept_plans_origin():
    flat_quotes(925 * M)
    ctx = {"dropoff": HOME, "origin": "Fictional elsewhere", "s": Settings(hub_system=HOME)}
    unused = {"code": "unused_slots", "text": "30 slots are unused: nothing else in your area pays enough."}
    replan = {"code": "replan", "text": "We left out X. Details under Market demand."}
    losing = {"colonies": [{}], "totals": {"isk_per_day": -1 * M}, "selling": {"origin": HOME},
              "warnings": [unused, replan]}
    res = service._never_negative(ctx, losing)
    assert f"a contract from {HOME}" in res["error"] and f"a contract from {HOME}" in res["error_lead"]
    # only this message and what would help: no unused-slots or re-plan notes, no pointer to a missing section
    assert res["warnings"] == []
    assert [h.get("step") or h.get("link") for h in res["error_help"]] == ["batch", "home", "own_couriers", "sell"]
    assert "(Couriers)" not in res["error"] and "(Selling)" not in res["error"]
    # a flat price per contract is spread over a bigger batch: suggested until batches are as big as Batches goes
    assert "a bigger batch less often, a home or drop-off" in res["error"]
    monthly = service._never_negative({**ctx, "s": Settings(hub_system=HOME, ship_every_days=28)}, losing)
    assert [h.get("step") or h.get("link") for h in monthly["error_help"]] == ["home", "own_couriers", "sell"]


# --- the contract the plan pays is charged once (review of 54a380f) -----------------------------------------
def volume_cut(quoted, share):
    """What a product selling `share` of a day's trades is planned at with no other buyer (#515): only up to the
    thin-market share counts; the contract isn't taken off again on top."""
    return quoted * demand.BUY_VOLUME_CAPTURE / round(share, 3)


def test_a_batch_on_the_contract_the_plan_pays_isnt_cut_by_that_contract_again():
    """A P4 batch the Jita book takes in full at the top price, on a 925M contract: the headline pays the contract
    (totals.contract_out_isk_per_day), so the demand check sees no shortfall to cut."""
    flat_quotes(925 * M)
    s = Settings(hub_system=HOME, use_amarr=False, use_buyback=False, use_sell_orders=False, use_local=False,
                 use_coalition=False, ship_every_days=7)
    books = {P4: {"jita_buy": 30 * M, "jita_buy_depth": [[30 * M, 1_000_000]]}}
    history = {"jita": {P4: {"avg_volume": 30.0, "days": 30, "window": 30, "price_cv": 0.01}}}   # thin by volume
    units = {P4: 10.0}
    solved = selling.channel_values(PI, s, books, P4, HOME, local=False, origin=HOME)["jita_buy"]
    sp = {"every_days": 7, "origin": HOME, "dropoff": HOME,
          "batches": [{"channel": "jita_buy", "items": {PI.name(P4): 70}}]}
    assert selling.contract_paid_legs(sp) == {"jita"}
    rows = selling.compare_table(PI, s, books, HOME, [P4], local=False, origin=HOME, history=history,
                                 units_per_day=units, paid_legs=selling.contract_paid_legs(sp))
    assert rows[0]["channels"]["jita_buy"] == pytest.approx(solved, abs=0.01)   # no contract a second time
    a = demand.assess(PI, s, books, history, sp, rows, units)
    assert demand.realistic_values(a, {P4: solved})[P4] == pytest.approx(volume_cut(solved, 10 / 30), rel=1e-6)
    # the same row without the paid leg (a fallback) would carry its contract
    fallback = selling.compare_table(PI, s, books, HOME, [P4], local=False, origin=HOME, units_per_day=units)
    assert fallback[0]["channels"]["jita_buy"] < solved - 925 * M / 70 + 1


def test_the_plans_own_sell_side_doesnt_cut_the_contract_it_paid_for():
    res, values = solve(925 * M, 925 * M)
    books = {**_BOOKS, P4: {**_BOOKS[P4], "home_buy": 2_000_000.0, "jita_buy_depth": [[3_000_000.0, 1_000_000]]}}
    s = Settings(max_tier=4, effort=100, hour_isk=0, per_planet=1, cycle_days=1, max_jumps=1, max_systems=1,
                 hub_system=HOME, use_amarr=False, use_buyback=False, use_sell_orders=False, use_local=True,
                 use_coalition=False, ship_every_days=7)
    row = next(x for x in res["sold"] if x["type_id"] == P4)
    history = {"jita": {P4: {"avg_volume": 3 * row["units_per_day"], "days": 30, "window": 30, "price_cv": 0.01}}}
    ctx = dict(pi=PI, s=s, books=books, dropoff=HOME, local=True, origin=HOME, origin_jumps=0, history=history,
               area=None)
    service._sell_side(ctx, res)
    assert res["totals"]["contract_out_isk_per_day"] > 0
    quoted = {**values, **res.get("counted_values", {})}
    real = demand.realistic_values(res["demand"], quoted)
    assert real[P4] == pytest.approx(volume_cut(quoted[P4], 1 / 3), rel=1e-6)   # the contract isn't taken off again


def test_a_product_riding_a_contract_the_plan_pays_costs_no_contract_more():
    """Water rides the Jita contract P4 already pays for: its channel stays at the full price, and a book that
    fills it leaves nothing to cut."""
    flat_quotes(925 * M)
    s = Settings(hub_system=HOME, use_amarr=False, use_buyback=False, use_sell_orders=False, use_local=False,
                 use_coalition=False, ship_every_days=7)
    books = {P4: {"jita_buy": 30 * M, "jita_buy_depth": [[30 * M, 1_000_000]]},
             WATER: {"jita_buy": 450.0, "jita_buy_depth": [[450.0, 10_000_000]]}}
    history = {"jita": {WATER: {"avg_volume": 10000.0, "days": 30, "window": 30, "price_cv": 0.01},
                        P4: {"avg_volume": 1000.0, "days": 30, "window": 30, "price_cv": 0.01}}}
    units = {P4: 10.0, WATER: 1000.0}
    sp = {"every_days": 7, "origin": HOME, "dropoff": HOME,
          "batches": [{"channel": "jita_buy", "items": {PI.name(P4): 70, PI.name(WATER): 7000}}]}
    rows = selling.compare_table(PI, s, books, HOME, [P4, WATER], local=False, origin=HOME, history=history,
                                 units_per_day=units, paid_legs=selling.contract_paid_legs(sp))
    water = next(r for r in rows if r["type_id"] == WATER)["channels"]
    assert water["jita_buy"] == pytest.approx(450.0 * (1 - s.sales_tax_pct / 100), abs=0.01)
    a = demand.assess(PI, s, books, history, sp, rows, units)
    solved = {t: selling.channel_values(PI, s, books, t, HOME, local=False, origin=HOME)["jita_buy"] for t in units}
    assert WATER not in demand.realistic_values(a, solved)


# Last pre-merge review: a held batch still has its leg's contract in the headline (the solve charges it), so its
# own channel must not be charged the contract again; only a batch no courier pays for (`unpaid`) is left out.
def _held_p4_case(batch_extra):
    flat_quotes(925e6)
    s = Settings(hub_system=HOME, use_amarr=False, use_buyback=False, use_sell_orders=False, use_local=False,
                 use_coalition=False, ship_every_days=7)
    books = {P4: {"jita_buy": 30e6, "jita_buy_depth": [[30e6, 1_000_000]]}}
    history = {"jita": {P4: {"avg_volume": 30.0, "days": 30, "window": 30, "price_cv": 0.01}}}
    units = {P4: 10.0}
    sp = {"every_days": 7, "origin": HOME, "dropoff": HOME,
          "batches": [{"channel": "jita_buy", "items": {PI.name(P4): 70}, **batch_extra}]}
    paid = selling.contract_paid_legs(sp)
    rows = selling.compare_table(PI, s, books, HOME, [P4], local=False, origin=HOME, history=history,
                                 units_per_day=units, paid_legs=paid)
    solved = selling.channel_values(PI, s, books, P4, HOME, local=False, origin=HOME)["jita_buy"]
    return paid, {**demand.realistic_values(demand.assess(PI, s, books, history, sp, rows, units), {P4: solved}),
                  "solved": solved}


def test_a_held_batch_on_a_paid_leg_is_not_charged_its_contract_again():
    paid, real = _held_p4_case({"hold": True})
    assert paid == {"jita"}
    solved = real["solved"]
    assert real[P4] == pytest.approx(volume_cut(solved, 10 / 30), rel=1e-6)   # the leg's contract isn't cut again


def test_an_unpaid_batch_does_not_make_its_leg_paid():
    flat_quotes(925e6)
    sp = {"origin": HOME, "batches": [{"channel": "jita_buy", "items": {"x": 1}, "hold": True, "unpaid": True}]}
    assert selling.contract_paid_legs(sp) == set()
    sp["batches"].append({"channel": "jita_sell", "items": {"y": 1}, "hold": True})
    assert selling.contract_paid_legs(sp) == {"jita"}
