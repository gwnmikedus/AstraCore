"""Courier prices and contracts as each courier states them (#546): ship class and collateral step per batch, the
courier cheapest for the real batch, each courier's contract terms, split contracts spelled out, PushX's freighter
collateral limit and low-sec service, a minimum fee per contract, and each hub's own broker fee.

Offline: routes are built from the recorded tariffs (no calculator is asked); system names are fictional.
"""
import time

import pytest

from astracore import config, db
from astracore.modules.pi.planner import selling, skills
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import carrier

M, BN = 1e6, 1e9
HOME = "Fictional Highsec"
LOW = "Fictional Lowsec"


@pytest.fixture(autouse=True)
def no_stored_couriers(monkeypatch):
    monkeypatch.setattr(config, "COURIERS", [])
    for p in carrier.PROVIDERS:
        db.kv_set(p.routes_key, {})
        db.kv_set(p.quotes_key, {})
    carrier.use_own([])
    yield
    for p in carrier.PROVIDERS:
        db.kv_set(p.quotes_key, {})


def quote(p, *routes):
    """Store `routes` as what courier `p`'s calculator answered today, both directions included."""
    db.kv_set(p.quotes_key, {"routes": {f"{r['origin']}|{r['dest']}": {"at": time.time(), "route": r} for r in routes}})


def tagged(p, r):
    return {**r, "provider": p.id}


# --- 1. the solve pays the ship class a batch needs -----------------------------------------------------------
def test_a_small_batch_is_offered_a_pushx_small_ship_not_a_freighter_load():
    pushx = tagged(carrier.PUSHX, carrier.pushx_route("Dodixie", carrier.JITA, warps=16))
    options = carrier.contract_charge(pushx)["options"]
    # small ship 1.5M a warp up to 62,500 m³ and 10 bn, freighter 2.25M a warp up to 950,000 m³ and 5 bn, each at
    # its first collateral step's price
    assert [(o["load"], o["max_collateral"], o["isk"]) for o in options] == \
        [(62_500.0, 10 * BN, 24 * M), (950_000.0, 5 * BN, 36 * M)]
    # a leg keeps two kinds of contract: the cheapest, and the cheapest per m³ of the bigger ones
    red = tagged(carrier.RED_FROG, carrier.red_frog_route("Dodixie", carrier.JITA, 35 * M, 15))
    assert [o["provider"] for o in carrier.contract_charge([pushx, red])["options"]] == ["pushx", "pushx"]
    # the real fee: a 15,000 m³ batch worth 1 bn is one small-ship contract (was priced as a 36M freighter load)
    assert carrier.shipment_fee(pushx, 15_000, BN) == 24 * M
    assert carrier.leg_fee(carrier.contract_charge(pushx), 15_000, 3.26 * BN) == 84 * M     # ×3.5 step, live quote


def test_the_solve_charges_a_small_pushx_batch_at_the_small_ship_rate():
    """A whole solve: the products' leg to Jita goes by PushX, and the headline pays a small ship's price."""
    from test_courier_reach import BOOKS, HOME as AREA_HOME, METADATA, PI as P4_PI, area
    from astracore.modules.pi.planner import optimizer
    config.COURIERS[:] = ["pushx"]
    quote(carrier.PUSHX, *carrier._both_ways(carrier.pushx_route(AREA_HOME, carrier.JITA, warps=16)))
    s = Settings(max_tier=4, effort=100, hour_isk=0, per_planet=1, cycle_days=1, max_jumps=1, max_systems=1,
                 hub_system=AREA_HOME, use_amarr=False, use_buyback=False, use_sell_orders=False, use_local=False,
                 use_coalition=False, ship_every_days=3, buy_inputs=False)
    s.contract_legs = selling.contract_legs(s, AREA_HOME, AREA_HOME)
    assert "out_jita" in s.contract_legs
    books = {**BOOKS, METADATA["target"]: {**BOOKS[METADATA["target"]], "jita_buy": 1_000_000.0}}   # under 1.5 bn a batch
    values = selling.best_values(P4_PI, s, books, AREA_HOME, local=False, origin=AREA_HOME)
    chars = [{"character_id": 1, "name": "Fictional pilot", "slots": 6, "ccu_level": 5, "colonies": []}]
    a = area()
    res = optimizer.plan(P4_PI, s, a, {1: a["systems"]["1"]}, chars, values, METADATA["templates"], head_yield=3000,
                         sell_channels=selling.sell_channels(P4_PI, s, books, AREA_HOME, False, AREA_HOME))
    m3 = sum(x["units_per_day"] * P4_PI.volume(x["type_id"]) for x in res["sold"]) * 3
    coll = sum(x["units_per_day"] * books[x["type_id"]]["jita_buy"] for x in res["sold"]) * 3
    assert 0 < m3 <= 62_500 and coll <= 1.5 * BN         # a small ship's batch at the first collateral step
    # one small-ship contract a batch: 1.5M × 16 warps (a freighter load's 36M before #546)
    assert res["totals"]["contract_out_isk_per_day"] * 3 == pytest.approx(24 * M)


# --- 2. the courier cheapest for the real batch -------------------------------------------------------------
def test_a_big_batch_goes_with_the_courier_cheapest_for_it():
    config.COURIERS[:] = ["redfrog", "pushx"]
    quote(carrier.PUSHX, *carrier._both_ways(carrier.pushx_route(HOME, carrier.JITA, warps=16)))
    quote(carrier.RED_FROG, *carrier._both_ways(carrier.red_frog_route(HOME, carrier.JITA, 35 * M, 15)))
    assert carrier.route(HOME, carrier.JITA)["provider"] == "pushx"                     # 10,000 m³ worth 1 bn: 24M
    big = carrier.route(HOME, carrier.JITA, None, 154_000, 3.26 * BN)
    assert big["provider"] == "redfrog" and carrier.shipment_fee(big, 154_000, 3.26 * BN) == 105 * M   # PushX: 144M


def test_sell_plan_names_the_courier_and_contracts_for_the_batch_itself():
    from test_own_couriers import P4, PI
    config.COURIERS[:] = ["redfrog", "pushx"]
    quote(carrier.PUSHX, *carrier._both_ways(carrier.pushx_route(HOME, carrier.JITA, warps=16)))
    quote(carrier.RED_FROG, *carrier._both_ways(carrier.red_frog_route(HOME, carrier.JITA, 35 * M, 15)))
    s = Settings(max_tier=4, effort=100, hour_isk=0, hub_system=HOME, use_amarr=False, use_buyback=False,
                 use_sell_orders=False, use_local=False)
    units = 154_000 / PI.volume(P4)
    plan = selling.sell_plan(PI, s, {P4: {"jita_buy": 3.26 * BN / units}}, HOME, {P4: units}, per_day=False,
                             local=False)
    b = next(b for b in plan["batches"] if b["channel"] == "jita_buy")
    c = b["contract"]
    assert c["courier"] == "Red Frog" and c["reward"] == 105 * M and c["contracts_needed"] == 3
    # 4. what to type into each of the three contracts
    assert c["each"] == {"reward": 35 * M, "collateral": round(3.26 * BN / 3), "volume": round(154_000 / 3, 1)}
    # 3. Red Frog's own terms
    assert (c["expiration"], c["completion"]) == ("7 days", "7 days") and b["speed"] == "courier, up to 7 days"


# --- 3. each courier's terms ----------------------------------------------------------------------------------
def test_contract_terms_follow_each_courier_and_a_weekly_route():
    red = tagged(carrier.RED_FROG, carrier.red_frog_route(HOME, carrier.JITA, 35 * M, 15))
    black = tagged(carrier.BLACK_FROG, carrier.black_frog_route(LOW, carrier.JITA, 250 * M))
    pushx = tagged(carrier.PUSHX, carrier.pushx_route(HOME, carrier.JITA, warps=16))
    jf = tagged(carrier.PUSHX, carrier.pushx_route(LOW, carrier.JITA, cynos=2))
    daily = {"origin": "O4T-Z5", "dest": carrier.JITA, "frequency": "Daily", "provider": "humpback"}
    weekly = {**daily, "dest": carrier.AMARR, "frequency": "Weekly"}
    assert carrier.contract_terms(red) == carrier.contract_terms(black) == (7, 7)
    assert carrier.contract_terms(pushx) == (3, 3) and carrier.contract_terms(jf) == (7, 3)
    assert carrier.contract_terms(daily) == (7, 3) and carrier.contract_terms(weekly) == (7, 7)
    assert carrier.speed_text(weekly) == "weekly courier, up to 7 days"
    assert carrier.speed_text(pushx) == "courier, up to 3 days"
    assert "~3 days" not in selling.SPEED.values()


# --- 5. PushX's collateral limits ----------------------------------------------------------------------------
def test_pushx_steps_match_its_quotes_and_a_freighter_carries_at_most_5_bn():
    r = carrier.pushx_route("Dodixie", carrier.JITA, warps=16)
    # the quote API on 1 December 2026, small ship (15,000 m³) and freighter (154,000 m³)
    assert [carrier.shipment_fee(r, 15_000, c * BN) / M for c in (1.5, 2, 2.5, 3, 3.26, 4, 5, 6, 10)] == \
        [24, 48, 60, 72, 84, 96, 120, 140, 220]
    assert [carrier.shipment_fee(r, 154_000, c * BN) / M for c in (1.5, 3, 4, 5)] == [36, 72, 144, 144]
    # above 5 bn a freighter load is split (PushX would quote jump freight for it as one)
    assert carrier.contracts_needed(r, 154_000, 7 * BN) == 2
    assert carrier.shipment_fee(r, 154_000, 7 * BN) == 2 * 144 * M
    assert carrier.contracts_needed(r, 154_000, 5 * BN) == 1
    # a small-ship batch keeps its 10 bn limit
    assert carrier.contracts_needed(r, 15_000, 10 * BN) == 1 and carrier.contracts_needed(r, 15_000, 11 * BN) == 2


# --- 6. PushX in low-sec ------------------------------------------------------------------------------------
def test_pushx_low_sec_small_ships_are_read_and_priced():
    answer = ('{"ServiceType": "Lowsec (X-Small)", "StartSystemName": "Fictional Lowsec", "EndSystemName": "Jita",'
              ' "HighsecSystems": 4, "LowsecSystems": 1, "NullsecSystems": 0, "LowsecCynos": 0, "NullsecCynos": 0,'
              ' "PriceNormal": 9750000, "PriceError": null, "GeneralError": null}')
    r = carrier.parse_pushx(answer)
    assert r["origin"] == LOW and r["max_m3"] == 12_500 and r["max_collateral"] == 5 * BN
    assert carrier.courier_fee(r, 10_000, BN) == 9.75 * M                  # the answer's own price
    assert carrier.shipment_fee(r, 10_000, 3 * BN) == 3 * 9.75 * M        # small-ship steps (live: 29.25M)
    assert carrier.contracts_needed(r, 15_000, BN) == 2                    # 12,500 m³ a contract
    null = answer.replace('"NullsecSystems": 0', '"NullsecSystems": 2')
    assert carrier.parse_pushx(null) is None                               # not a low-sec small-ship route
    # the recorded routes give a low-sec home a courier far below Black Frog's 250M
    tama = carrier.route("Tama", carrier.JITA, carrier.provider_routes(carrier.PUSHX, quotes=False))
    assert carrier.shipment_fee(tama, 10_000, BN) == 9.75 * M


# --- 7. a minimum fee per contract ---------------------------------------------------------------------------
def test_every_contract_of_a_split_per_m3_batch_pays_the_minimum_fee():
    hump = {"origin": "O4T-Z5", "dest": carrier.JITA, "min_fee": 5 * M, "per_m3": 50, "collateral_pct": 0,
            "max_m3": 60_000}
    assert carrier.shipment_fee(hump, 50_000, 0) == 5 * M
    assert carrier.shipment_fee(hump, 70_000, 0) == 2 * 5 * M             # two contracts, two minimum fees


# --- 8. each hub's own broker fee ---------------------------------------------------------------------------
def test_sell_orders_pay_each_hubs_own_broker_fee():
    from test_own_couriers import P4, PI
    seller = {"character_id": 1, "name": "Fictional seller", "skills": {"Accounting": 5, "Broker Relations": 5},
              "standings": [{"from_type": "faction", "from_id": 500001, "standing": 10.0}]}   # Caldari only
    rates = skills.character_rates(seller)
    assert rates["broker_by_hub"] == {"jita": 1.2, "amarr": 1.5} and rates["broker_fee_pct"] == 1.2
    config.COURIERS[:] = ["redfrog"]     # priced per contract: the channel values carry no courier cost
    quote(carrier.RED_FROG, carrier.red_frog_route(HOME, carrier.JITA, 35 * M, 15),
          carrier.red_frog_route(HOME, carrier.AMARR, 45 * M, 20))
    s = skills.apply(Settings(hub_system=HOME, use_sell_orders=True, use_buyback=False, use_local=False,
                              taxes_from_skills=True), rates)
    assert selling.broker_pct(s, "jita") == 1.2 and selling.broker_pct(s, "amarr") == 1.5
    books = {P4: {"jita_buy": 90.0, "jita_sell": 100.0, "amarr_buy": 90.0, "amarr_sell": 100.0}}
    ch = selling.channel_values(PI, s, books, P4, HOME, carrier.routes_cached(), local=False)
    tax = s.sales_tax_pct / 100
    assert ch["jita_sell"] == pytest.approx(100 * (1 - tax - 0.012))
    # Amarr's own fee, not Jita's lower one
    assert ch["amarr_sell"] == pytest.approx(100 * (1 - tax - 0.015))
    plain = Settings(broker_fee_pct=2.0)
    assert selling.broker_pct(plain, "amarr") == 2.0                       # typed by hand: the one setting


# --- the solve never keeps what its own headline shows losing ------------------------------------------------
def test_a_plan_that_loses_at_the_real_fees_is_priced_again_and_solved_again(monkeypatch):
    """The solve prices a contract at its first collateral step; when the batch's real fee makes the plan lose, it is
    solved again with that leg priced as dear as the real fee, so the solve never keeps a plan its headline shows
    losing. Synthetic: the leg's contract is offered at 1 ISK while its courier really asks 100 bn."""
    from test_courier_reach import BOOKS, HOME as AREA_HOME, METADATA, PI as P4_PI, area
    from astracore.modules.pi.planner import optimizer
    config.COURIERS[:] = ["blackfrog"]
    dear = tagged(carrier.BLACK_FROG, carrier.black_frog_route(AREA_HOME, carrier.JITA, 100 * BN))
    quote(carrier.BLACK_FROG, *carrier._both_ways(dear))
    s = Settings(max_tier=4, effort=100, hour_isk=0, per_planet=1, cycle_days=1, max_jumps=1, max_systems=1,
                 hub_system=AREA_HOME, use_amarr=False, use_buyback=False, use_sell_orders=False, use_local=False,
                 use_coalition=False, ship_every_days=3, buy_inputs=False)
    s.contract_legs = selling.contract_legs(s, AREA_HOME, AREA_HOME)
    s.contract_legs["out_jita"]["options"] = [{**o, "isk": 1.0} for o in s.contract_legs["out_jita"]["options"]]
    calls = []
    real = optimizer._solve

    def counted(pi, settings, *a, **k):
        out = real(pi, settings, *a, **k)
        calls.append((settings.contract_legs["out_jita"]["options"][0]["isk"], out[7].get("loses_at_real_fees")))
        return out

    monkeypatch.setattr(optimizer, "_solve", counted)
    values = selling.best_values(P4_PI, s, BOOKS, AREA_HOME, local=False, origin=AREA_HOME)
    chars = [{"character_id": 1, "name": "Fictional pilot", "slots": 6, "ccu_level": 5, "colonies": []}]
    a = area()
    res = optimizer.plan(P4_PI, s, a, {1: a["systems"]["1"]}, chars, values, METADATA["templates"], head_yield=3000,
                         sell_channels=selling.sell_channels(P4_PI, s, BOOKS, AREA_HOME, False, AREA_HOME))
    assert calls[0] == (1.0, True)                       # the first solve shipped a batch its real fee makes lose
    assert len(calls) == 2 and calls[1][0] >= 100 * BN and not calls[1][1]
    assert not res["totals"].get("contract_out_isk_per_day") and res["totals"]["isk_per_day"] >= 0


def test_a_held_batch_pays_its_contract_once_per_shipment():
    from astracore.modules.pi import service
    contract = {"type": "Courier", "to": carrier.JITA, "reward": 24 * M}
    held = {"channel": "jita_buy", "hold": True, "ships_every": 3, "contract_per_batch": 8 * M, "contract": contract}
    res = {"selling": {"every_days": 7, "batches": [held]},
           "totals": {"isk_per_day": 10 * M, "contract_out_isk_per_day": round(24 * M / 7)}}
    service.held_contracts_off(res)
    assert res["totals"]["contract_out_isk_per_day"] == round(8 * M / 7)          # 24M every third batch
    assert res["totals"]["isk_per_day"] == round(10 * M + 16 * M / 7)
    # a batch that ships every time on the same leg already pays the contract: nothing comes off
    shipped = {"selling": {"every_days": 7, "batches": [held, {"channel": "jita_sell", "contract": contract}]},
               "totals": {"isk_per_day": 10 * M, "contract_out_isk_per_day": round(24 * M / 7)}}
    service.held_contracts_off(shipped)
    assert shipped["totals"]["isk_per_day"] == 10 * M


def test_sell_plan_says_how_often_a_held_batch_ships_and_its_contract_per_batch():
    from test_own_couriers import P4, PI
    config.COURIERS[:] = ["redfrog"]
    quote(carrier.RED_FROG, carrier.red_frog_route(HOME, carrier.JITA, 35 * M, 15))
    s = Settings(max_tier=4, effort=100, hour_isk=0, hub_system=HOME, use_amarr=False, use_buyback=False,
                 use_sell_orders=False, use_local=False)
    units = 100 / PI.volume(P4)
    plan = selling.sell_plan(PI, s, {P4: {"jita_buy": 50 * M / units}}, HOME, {P4: units}, per_day=False, local=False)
    b = next(b for b in plan["batches"] if b["channel"] == "jita_buy")
    assert b["hold"] and b["ships_every"] >= 2                            # 35M for a 50M batch: hold it
    assert b["contract_per_batch"] == round(35 * M / b["ships_every"])


def test_the_uncertainty_names_the_couriers_own_days_in_transit():
    from astracore.modules.pi.planner import compare
    red = {"contract": {"type": "Courier", "completion": "7 days"}}
    pushx = {"contract": {"type": "Courier", "completion": "3 days"}}
    assert compare.transit_days([pushx, red, {"channel": "buyback"}]) == 7 and compare.transit_days([]) is None
    u = compare.uncertainty(True, False, True, 0, 0, courier_share=1.0, transit_days=7)
    assert "prices can move during up to 7 days in transit" in " ".join(u["reasons"])
