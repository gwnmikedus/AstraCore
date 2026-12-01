"""Upkeep and restock advice that a pilot can follow without idling a factory (#542).

Feeders are emptied as often as the factory they feed is restocked, inputs stop together when one runs out, Operate
restocks a paced factory at the plan's rhythm, and one buying round (and its real courier fee) is the same figure on
the plan and on Operate. Fake colonies, markets and tariffs only."""
import time

import pytest

from astracore.modules.pi import service
from astracore.modules.pi.planner import selling, upkeep
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import carrier
from test_core import browser, eve  # noqa: F401 (fixtures)
from test_planner import pi, LAUNCHPAD, CC  # noqa: F401

BIOFUELS, PRECIOUS, ELECTROLYTES, WATER, BIOCELLS = 2396, 2399, 2390, 3645, 2329
P1_M3 = 0.38


def _iso(t):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(t))


def _factory_colony(now, contents, hours_ago=0.0, biocells=12, coolant=0, planet=12):
    pins = [{"type_id": LAUNCHPAD, "contents": [{"type_id": t, "amount": q} for t, q in contents.items()]},
            {"type_id": CC, "contents": []}]
    pins += [{"type_id": 2474, "schematic_id": 70} for _ in range(biocells)]
    pins += [{"type_id": 2474, "schematic_id": 66} for _ in range(coolant)]
    return {"planet_id": planet, "last_update": _iso(now - hours_ago * 3600), "pins": pins}


# --- 1. feeders --------------------------------------------------------------------------------------------------
def _plan_cols(pi):
    factory = {"idx": 1, "character": "Pilot B", "product": "Biocells", "kind": "factory",
               "layout": {"advanced": 12, "launchpads": 1},
               "in_per_day": {"Biofuels": 11520, "Precious Metals": 11520}, "out_per_day": {"Biocells": 1440}}
    miner = {"idx": 0, "character": "Pilot A", "product": "Biofuels", "kind": "miner",
             "layout": {"launchpads": 1, "storage": 4}, "out_per_day": {"Biofuels": 300}}
    for c in (factory, miner):
        c["upkeep"] = upkeep.plan_buffer(pi, c, 3)
    return miner, factory


def test_a_miner_feeding_a_factory_is_collected_as_often_as_that_factory_is_restocked(pi):
    miner, factory = _plan_cols(pi)
    alone = miner["upkeep"]["visit_every_days"]
    assert alone > 50 and factory["upkeep"]["visit_every_days"] < 2      # 58,000 m³ of space for 114 m³/day
    upkeep.align_feeders([miner, factory], [(0, 1, BIOFUELS, 300.0)])
    assert miner["upkeep"]["visit_every_days"] == factory["upkeep"]["visit_every_days"]
    assert miner["upkeep"]["why"] == "feeds Pilot B’s Biocells factory"
    assert "why" not in factory["upkeep"]


def test_a_feeder_follows_the_shortest_restock_and_down_a_chain(pi):
    miner, factory = _plan_cols(pi)
    slow = {**factory, "idx": 2, "character": "Pilot C", "layout": {"advanced": 12, "launchpads": 1, "storage": 4}}
    slow["upkeep"] = upkeep.plan_buffer(pi, slow, 3)
    top = {**factory, "idx": 3, "product": "Coolant", "upkeep": {**factory["upkeep"], "visit_every_days": 0.5}}
    upkeep.align_feeders([miner, factory, slow, top], [(0, 1, BIOFUELS, 100.0), (0, 2, BIOFUELS, 100.0),
                                                       (1, 3, BIOCELLS, 50.0), (-1, 1, PRECIOUS, 10.0)])
    assert slow["upkeep"]["visit_every_days"] > factory["upkeep"]["visit_every_days"] > 0
    # the factory supplies the Coolant one, restocked every 0.5 days; the miner follows it down the chain
    assert factory["upkeep"]["visit_every_days"] == 0.5 and factory["upkeep"]["why"] == "feeds Pilot B’s Coolant factory"
    assert factory["upkeep"]["restock"]["Biofuels"] == round(11520 * 0.5)
    assert miner["upkeep"]["visit_every_days"] == 0.5


def test_planned_feeders_never_wait_longer_than_their_factory():
    from test_market_inputs import solve
    res = solve(2_000_000.0)
    by_key = {(c["character"], c["product"]): c for c in res["colonies"] if c["kind"] != "miner"}
    feeders = [c for c in res["colonies"] if c["feeds"]]
    assert feeders
    for c in feeders:
        fed = [by_key[(f["character"], f["product"])]["upkeep"]["visit_every_days"] for f in c["feeds"]]
        assert c["upkeep"]["visit_every_days"] <= min(fed) and c["upkeep"]["why"].startswith("feeds ")


def test_operate_empties_a_feeder_when_the_factory_it_feeds_needs_it(pi):
    now = time.time()
    factory = _factory_colony(now, {BIOFUELS: 960, PRECIOUS: 20000}, biocells=2)      # Biofuels last 12 h
    miner = {"planet_id": 11, "last_update": _iso(now), "pins": [
        {"type_id": LAUNCHPAD, "contents": []}, {"type_id": CC},
        {"type_id": 2848, "extractor_details": {"product_type_id": 2288, "heads": [{}] * 10, "cycle_time": 3600,
                                                "qty_per_cycle": 1500},
         "install_time": _iso(now - 24 * 3600), "expiry_time": _iso(now + 48 * 3600)},
        {"type_id": 2473, "schematic_id": 121}]}
    ch = {"character_id": 1, "name": "Test Pilot", "synced_at": now, "colonies": [factory, miner]}
    plan = {"colonies": [
        {"character_id": 1, "planet_id": 12, "character": "Test Pilot", "planet": "P12", "product": "Biocells",
         "kind": "factory", "layout": {"advanced": 2, "launchpads": 1},
         "in_per_day": {"Biofuels": 1920, "Precious Metals": 1920}, "out_per_day": {"Biocells": 240}},
        {"character_id": 1, "planet_id": 11, "character": "Test Pilot", "planet": "P11", "product": "Biofuels",
         "kind": "miner", "layout": {"launchpads": 1}, "out_per_day": {"Biofuels": 960},
         "feeds": [{"character": "Test Pilot", "product": "Biocells", "item": "Biofuels", "units": 960}]}]}
    alone = upkeep.schedule(pi, Settings(cycle_days=3), [ch], {"colonies": plan["colonies"][:1]}, now=now)
    sch = upkeep.schedule(pi, Settings(cycle_days=3), [ch], plan, now=now)
    before = {r["planet"]: r for r in alone["colonies"]}["Planet 11"]
    rows = {r["planet"]: r for r in sch["colonies"]}
    f, m = rows["Planet 12"], rows["Planet 11"]
    assert before["visit_every_days"] > f["visit_every_days"] and before["next"] == "restart"
    assert m["visit_every_days"] == f["visit_every_days"] and m["why"] == "feeds Test Pilot’s Biocells factory"
    assert m["next"] == "collect" and m["next_hours"] == pytest.approx(12, abs=0.1) and m["state"] == "soon"
    assert f["why"] is None


# --- 2. run-down and the load to bring ---------------------------------------------------------------------------
def test_inputs_stop_together_when_the_first_one_runs_out(pi):
    """12,000 + 6,000 inputs at 11,520/day each, 20 h old: the factories stop when the second input runs out at
    12.5 h, so 6,000 of the first are still there (not 2,400), and the load to bring fits next to them."""
    now = time.time()
    u = upkeep.colony_upkeep(pi, _factory_colony(now, {BIOFUELS: 12000, PRECIOUS: 6000}, hours_ago=20), None, now)
    left = {s["item"]: s["have"] for s in u["shortages"]}
    assert left == {"Biofuels": 6000, "Precious Metals": 0}
    assert u["used_m3"] == pytest.approx(6000 * P1_M3 + 12.5 / 24 * 1440 * pi.volume(BIOCELLS), abs=1)
    load = u["restock"]["Precious Metals"]                     # one full load: none of it is left
    assert load == pytest.approx(11520 * u["fill_days"], rel=0.05)
    assert load - u["restock"]["Biofuels"] in (6000, 6001)     # topped up next to the 6,000 still there
    assert u["restock_m3"] + 6000 * P1_M3 <= u["capacity_m3"] and not u["restock_capped"]
    assert u["restock_room_m3"] == pytest.approx(10_000 - 6000 * P1_M3, abs=1)


def test_other_factories_keep_running_on_what_they_still_have(pi):
    now = time.time()
    col = _factory_colony(now, {BIOFUELS: 12000, PRECIOUS: 6000, ELECTROLYTES: 20000, WATER: 20000},
                          hours_ago=20, biocells=12, coolant=12)
    left = {s["item"]: s["have"] for s in upkeep.colony_upkeep(pi, col, None, now)["shortages"]}
    assert left["Biofuels"] == 6000 and left["Precious Metals"] == 0
    assert left["Electrolytes"] == left["Water"] == pytest.approx(20000 - 9600, abs=1)   # Coolant ran all 20 h


@pytest.mark.parametrize("hours", [0, 6, 20, 60])
def test_the_load_to_bring_always_fits_the_free_space(pi, hours):
    now = time.time()
    u = upkeep.colony_upkeep(pi, _factory_colony(now, {BIOFUELS: 9000, PRECIOUS: 3000}, hours_ago=hours), None, now)
    still = sum(s["have"] for s in u["shortages"]) * P1_M3
    assert u["restock_m3"] + still <= u["capacity_m3"] + 1


# --- 4. the plan's pace ------------------------------------------------------------------------------------------
def test_operate_restocks_a_paced_factory_at_the_plans_rhythm(pi):
    now = time.time()
    plan_col = {"character_id": 1, "planet_id": 12, "character": "Test Pilot", "planet": "P12",
                "product": "Biocells", "kind": "factory", "layout": {"advanced": 12, "launchpads": 1},
                "utilisation": 1086 / 1440, "in_per_day": {"Biofuels": 8688, "Precious Metals": 8688},
                "out_per_day": {"Biocells": 1086}}
    card = upkeep.plan_buffer(pi, plan_col, 3)
    u = upkeep.colony_upkeep(pi, _factory_colony(now, {}), plan_col, now)
    assert u["output"]["full_speed"] == 1440 and u["fill_days"] < card["visit_every_days"]
    assert u["visit_every_days"] == pytest.approx(card["visit_every_days"], abs=0.05)
    # the load is the same one launchpad of inputs; the plants finish it early, then wait
    assert u["restock_m3"] == pytest.approx(10_000, rel=0.01)
    assert f"busy {u['fill_days']:.1f} days" in u["pace"]
    unpaced = upkeep.colony_upkeep(pi, _factory_colony(now, {}), None, now)
    assert unpaced["visit_every_days"] == unpaced["fill_days"]


# --- 3. one buying round and its real courier fee ----------------------------------------------------------------
def _route(frequency, **kw):
    return {"origin": carrier.AMARR, "dest": "O4T-Z5", "min_fee": 5_000_000.0, "per_m3": 1250.0,
            "collateral_pct": 1.0, "max_m3": 340_000.0, "frequency": frequency, "provider": "humpback", **kw}


def _plan(channel="amarr", every=6.2):
    return {"hub": "O4T-Z5", "selling": {"dropoff": "O4T-Z5", "origin": "O4T-Z5", "origin_jumps": 0},
            "colonies": [{"kind": "factory", "bought_per_day": {"Biofuels": 1000}, "upkeep": {"visit_every_days": every, "issues": []},
                          "tax_per_day": 0},
                         {"kind": "factory", "bought_per_day": {}, "upkeep": {"visit_every_days": 2.0, "issues": []}}],
            "bought": [{"item": "Biofuels", "type_id": BIOFUELS, "units_per_day": 1000,
                        "sources": [{"channel": channel, "units_per_day": 1000, "isk_per_unit": 500 + 1250 * P1_M3 + 5,
                                     "goods_isk_per_unit": 500}]}],
            "totals": {"capital_isk": 1}}


@pytest.fixture()
def humpback(monkeypatch):
    routes = [_route("Weekly"), {**_route("Weekly"), "origin": "O4T-Z5", "dest": carrier.AMARR}]
    monkeypatch.setattr(carrier, "routes_cached", lambda: routes)
    return routes


def test_a_buying_round_is_the_factorys_restock_but_never_shorter_than_its_courier_runs(humpback, monkeypatch):
    weekly = selling.restock_round(_plan(), 3)
    assert weekly["days"] == 7.0 and weekly["factory_days"] == 6.2 and weekly["courier_days"] == 7.0
    assert weekly["courier"] == {"name": "Humpback", "frequency": "weekly"}
    assert selling.restock_round(_plan(every=9.5), 3)["days"] == 9.5      # restocks rarer than the courier runs
    assert selling.restock_round(_plan("amarr_self"), 3)["days"] == 6.2   # hauled yourself: no courier schedule
    monkeypatch.setattr(carrier, "routes_cached", lambda: [_route("Daily")] + humpback[1:])
    assert selling.restock_round(_plan(), 3)["days"] == 6.2
    assert selling.restock_round({"bought": []}, 3)["days"] == 3.0        # older plans: the extractor cycle
    assert [carrier.frequency_days({"frequency": f}) for f in ("Daily", "Weekly", "", "Every 3 days")] == [1, 7, None, 3]


def test_operate_and_the_plan_buy_the_same_round_and_pay_the_couriers_minimum_fee(pi, humpback):
    plan = _plan()
    service._buy_side({"s": Settings(cycle_days=3), "books": {}, "dropoff": "O4T-Z5"}, plan)
    assert plan["buying"]["restock_days"] == 7.0 and plan["bought"][0]["per_restock"] == 7000
    quote = service.restock_purchases({"pi": pi, "books": {}, "area": None},
                                      {"result": plan, "settings": {"cycle_days": 3}})
    row = quote["rows"][0]
    assert quote["cycle_days"] == 7.0 and row["qty"] == 7000
    # 2,660 m³ at 1,250/m³ + 1% of 3.5M is 3.36M: the 5M minimum fee is what Humpback charges for this round
    assert quote["freight"] == [{"provider": "Humpback", "market": "Amarr VIII", "to": "O4T-Z5", "m3": 2660.0,
                                 "fee": 5_000_000, "contracts": 1, "minimum": True, "frequency": "weekly"}]
    assert row["haul_isk"] == quote["hauling"] == 5_000_000 and row["landed_isk"] == 3_500_000 + 5_000_000
    assert "minimum fee" in row["haul_note"]


def test_freight_keeps_the_saved_allowance_when_the_plan_says_nothing_about_couriers(pi, humpback):
    plan = _plan()
    plan.pop("selling")
    quote = service.restock_purchases({"pi": pi, "books": {}, "area": None},
                                      {"result": plan, "settings": {"cycle_days": 3}})
    assert quote["freight"] == [] and quote["cycle_days"] == 6.2
    assert quote["hauling"] == round((1250 * P1_M3 + 5) * 6200)


# --- the Operate page says all of it -----------------------------------------------------------------------------
def test_operate_page_names_the_fed_factory_the_couriers_round_and_its_fee(browser, eve, monkeypatch, humpback):
    from astracore import db
    from astracore.modules.pi import store
    from test_core import PI_SCOPES, me, new_id, sso_login
    from test_planner import pi as _pi_fixture

    pi_data = _pi_fixture.__wrapped__()
    now = time.time()
    c = browser()
    cid = new_id()
    sso_login(c, eve, cid, "Feeder Pilot")
    pid = me(c)
    db.save_token(cid, "rt", "at", 1199, PI_SCOPES)
    factory = _factory_colony(now, {BIOFUELS: 960, PRECIOUS: 20000}, biocells=2)
    miner = {"planet_id": 11, "last_update": _iso(now), "pins": [{"type_id": LAUNCHPAD, "contents": []}, {"type_id": CC}]}
    db.set_character(cid, colonies=[factory, miner], synced_at=now)
    s = Settings()
    plan = _plan()
    plan["colonies"] = [
        {"character_id": cid, "planet_id": 12, "character": "Feeder Pilot", "planet": "P12", "product": "Biocells",
         "kind": "factory", "action": "keep", "layout": {"advanced": 2, "launchpads": 1}, "tax_per_day": 0,
         "in_per_day": {"Biofuels": 1920, "Precious Metals": 1920}, "out_per_day": {"Biocells": 240},
         "bought_per_day": {"Precious Metals": 1000}, "upkeep": {"visit_every_days": 6.2, "issues": []}},
        {"character_id": cid, "planet_id": 11, "character": "Feeder Pilot", "planet": "P11", "product": "Biofuels",
         "kind": "miner", "action": "keep", "layout": {"launchpads": 1}, "out_per_day": {"Biofuels": 960},
         "feeds": [{"character": "Feeder Pilot", "product": "Biocells", "item": "Biofuels", "units": 960}]}]
    store.save_plan_run(pid, "feeders", s, plan, active=True)

    async def ctx(profile_id, *a, **kw):
        return {"chars": service.planning_characters(profile_id), "pi": pi_data, "s": s, "books": {}, "area": None,
                "tpl": []}

    monkeypatch.setattr(service, "planning_context", ctx)
    monkeypatch.setattr(service, "first_build", lambda *a, **k: None)   # the build checklist needs a full plan
    html = c.get("/pi/operate").text
    assert "collect every" in html and "(feeds Feeder Pilot’s Biocells factory)" in html
    assert "Humpback’s courier runs weekly, so one round covers 7.0 days: restock each factory from that stock" in html
    assert "Freight: Humpback from Amarr VIII" in html and "(its minimum fee)" in html
