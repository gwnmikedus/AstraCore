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
    assert [h.get("step") or h.get("link") for h in res["error_help"]] == ["home", "own_couriers", "sell"]
    assert "(Couriers)" not in res["error"] and "(Selling)" not in res["error"]
