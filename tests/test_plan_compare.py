"""Plan comparisons: effort and uncertainty facts, saved-plan tables, multi-character and multi-system plans.

Fake characters, systems and plans only.
"""
from __future__ import annotations

import re

import pytest

from astracore import db
from astracore.core import fmt
from astracore.core.web import templates
from astracore.modules.pi import service, store
from astracore.modules.pi.planner import compare
from astracore.modules.pi.settings import Settings

from test_core import browser, csrf, eve, me, new_id, sso_login  # noqa: F401 (fixtures)
from test_planner import _plan, pi  # noqa: F401 (fixture)

THREE_CHARS = [{"character_id": i, "name": f"Pilot {i}", "slots": 2, "ccu_level": 5, "colonies": []} for i in (1, 2, 3)]


def _fake_plan(chars=3, systems=("HUB", "NEXT", "FAR", "EDGE", "RIM"), calibrated=False, batches=()):
    colonies = [{"character_id": i % chars + 1, "system": systems[i % len(systems)], "kind": "miner", "tier": 1}
                for i in range(6)]
    return {
        "hub": "HUB", "colonies": colonies,
        "characters": [{"character_id": i + 1, "name": f"Pilot {i + 1}", "used": 2} for i in range(chars)]
        + [{"character_id": 99, "name": "Idle alt", "used": 0}],
        "totals": {"isk_per_day": 46_200_000, "isk_per_week": 323_400_000, "m3_per_week": 120_000, "systems": len(systems),
                   "colonies": 6, "slots_total": 8, "factories": 1, "restarts_per_week": 11.7, "transfers": 2},
        "selling": {"net_per_day": 40_000_000, "batches": list(batches), "unsellable": []},
        "yield": {"calibrated": calibrated, "head_yield": 9000},
    }


def test_duration_is_readable_and_never_shows_60_minutes():
    assert fmt.duration(45) == "45 min"
    assert fmt.duration(119.6) == "2 h 00 min"
    assert fmt.duration(65) == "1 h 05 min"
    assert fmt.duration(None) == "–" and fmt.duration(float("inf")) == "–" and fmt.duration(-3) == "0 min"


def test_effort_counts_restarts_logins_rounds_hauling_and_contracts():
    totals = {"colonies": 6, "systems": 3, "factories": 1, "restarts_per_week": 10, "m3_per_week": 195000,
              "transfers": 2}
    s = Settings(cycle_days=7, ship_every_days=7, use_sell_orders=True)
    # 10*1 restarts + 1*3 logins + 1*(6 + 3*3) round + 20 for the 60,000 m3 beyond 3 rounds' 45,000 m3 loads
    # + 3 restock + 2*2 transfers + 5 batch + 20 orders
    assert compare.effort_minutes(totals, s, characters=3) == 10 + 3 + 15 + 20 + 3 + 4 + 5 + 20
    assert compare.effort_minutes(totals, {"cycle_days": 7, "ship_every_days": 7}, 3) == 10 + 3 + 15 + 20 + 3 + 4 + 5
    assert compare.effort_minutes({**totals, "m3_per_week": 135000}, s, characters=3) == 10 + 3 + 15 + 3 + 4 + 5 + 20
    assert compare.effort_minutes({}, s, 3) is None


def test_time_splits_into_logins_and_trips():
    # #497: restarts, logins, buying and sell-order upkeep fit in a login; everything needing a place is a trip
    totals = {"colonies": 6, "systems": 3, "factories": 1, "restarts_per_week": 10, "m3_per_week": 0,
              "transfers": 2, "buy_isk_per_day": 1e6}
    s = Settings(cycle_days=7, ship_every_days=7, use_sell_orders=True)
    parts = compare.effort_parts(totals, s, 3)
    assert compare.login_minutes(parts) == 10 + 3 + 5 + 20
    assert sum(parts.values()) - compare.login_minutes(parts) == 6 + 3 * 3 + 3 + 4 + 5
    facts = compare.plan_facts(_fake_plan(), s)
    assert facts["minutes_in_logins"] + facts["minutes_on_trips"] == pytest.approx(facts["minutes_per_week"])
    assert facts["minutes_on_trips"] > 0 and facts["minutes_in_logins"] > 0


def test_a_plan_without_colonies_takes_no_time():
    # an empty plan has no batch to ship: it must not show minutes of trips
    parts = compare.effort_parts({"colonies": 0, "systems": 0, "m3_per_week": 0}, Settings(use_sell_orders=True), 2,
                                 stage_jumps=3)
    assert parts and set(parts.values()) == {0.0}


def test_restocks_follow_the_visits_not_the_extractor_cycle():
    # a factory whose storage lasts 10 days is restocked once per weekly batch, even on 1-day extractor programs
    res = {"colonies": [{"character_id": 1, "system": "A", "kind": "factory", "upkeep": {"fill_days": 10}},
                        {"character_id": 1, "system": "A", "kind": "factory", "upkeep": {"fill_days": 2}},
                        {"character_id": 1, "system": "A", "kind": "miner", "upkeep": {"fill_days": 30}}]}
    s = Settings(cycle_days=1, ship_every_days=7)
    assert compare.restocks_per_week(res, s) == pytest.approx(1 + 3.5)
    assert compare.character_rounds_per_week(res, s) == pytest.approx(3.5)   # the 2-day factory sets its round


def test_uncertainty_names_its_reasons():
    sure = compare.uncertainty(True, False, False, 0, 0)
    assert sure["level"] == "lower" and sure["reasons"] == ["Measured yield and instant sales"]
    shaky = compare.uncertainty(False, True, True, 2, 0)
    assert shaky["level"] == "higher"
    assert any("estimate" in r for r in shaky["reasons"]) and any("Sell orders" in r for r in shaky["reasons"])
    assert "2 batches held" in "; ".join(shaky["reasons"])
    assert compare.uncertainty(None, False, False, 0, 0)["level"] == "medium"   # old saved plan: source unknown


def test_facts_for_a_multi_character_plan_across_systems(pi):
    res = _plan(pi, chars=THREE_CHARS, max_jumps=2)
    assert "error" not in res, res
    facts = compare.plan_facts(res, Settings(cycle_days=3, ship_every_days=7))
    used = {c["character_id"] for c in res["colonies"]}
    assert facts["characters_used"] == len(used) >= 2 and facts["characters_total"] == 3
    assert facts["system_names"] == sorted({c["system"] for c in res["colonies"]})
    assert len(facts["system_names"]) == res["totals"]["systems"] >= 2
    assert facts["minutes_per_week"] == compare.effort_minutes(res["totals"], Settings(cycle_days=3), len(used))
    assert facts["yield_measured"] is None                              # optimizer output alone has no yield source
    summary = service.whatif_summary(res, Settings())
    assert summary["facts"]["characters_used"] == facts["characters_used"]
    assert summary["self_haul"] is False
    res["self_haul"] = True
    assert service.whatif_summary(res, Settings())["self_haul"] is True


def test_courier_sell_orders_and_holds_raise_uncertainty():
    batches = [{"channel": "jita_sell", "hold": False}, {"channel": "buyback", "hold": False},
               {"channel": "amarr_buy", "hold": True}]
    facts = compare.plan_facts(_fake_plan(batches=batches), {"use_sell_orders": True})
    assert facts["sell_orders"] and facts["courier"] and facts["held_batches"] == 1
    assert facts["uncertainty"]["level"] == "higher"
    calm = compare.plan_facts(_fake_plan(calibrated=True, batches=[{"channel": "buyback"}]), {})
    assert calm["uncertainty"]["level"] == "lower"
    assert compare.plan_facts({"error": "nothing fits"}) == {}


def test_saved_plans_list_facts_even_for_old_plans():
    pid = db.create_profile("Compare saved")
    try:
        store.save_plan_run(pid, "old", Settings(), {"totals": {}}, active=True)
        store.save_plan_run(pid, "three pilots", Settings(cycle_days=2, ship_every_days=14), _fake_plan())
        plans = {p["label"]: p for p in store.list_plan_runs(pid)}
        assert plans["old"]["facts"]["minutes_per_week"] is None
        new = plans["three pilots"]["facts"]
        assert new["characters_used"] == 3 and new["characters_total"] == 4
        assert new["system_names"] == ["EDGE", "FAR", "HUB", "NEXT", "RIM"]
        saved = {"cycle_days": 2, "ship_every_days": 14}
        stops, jumps = compare.rounds_per_week(_fake_plan(), saved)     # each character's own systems, per batch
        assert stops == 6 * 7 / 14 and jumps == 0
        assert new["minutes_per_week"] == compare.effort_minutes(
            {**_fake_plan()["totals"], "round_stops_per_week": stops, "round_jumps_per_week": jumps,
             "round_loads_per_week": compare.character_rounds_per_week(_fake_plan(), saved),
             "restocks_per_week": compare.restocks_per_week(_fake_plan(), saved)}, saved, 3)
    finally:
        db.delete_profile(pid)


def test_saved_plan_slots_use_stored_eligible_characters():
    pid = db.create_profile("Legacy slots")
    try:
        result = _fake_plan()
        for ch in result["characters"]:
            ch["slots"] = 2
        result["totals"]["slots_total"] = 20
        rid = store.save_plan_run(pid, "legacy", Settings(), result, active=True)
        assert store.get_plan_run(pid, rid)["result"]["totals"]["slots_total"] == 8
        assert store.active_plan(pid)["result"]["totals"]["slots_total"] == 8
        assert store.list_plan_runs(pid)[0]["totals"]["slots_total"] == 8
    finally:
        db.delete_profile(pid)


def test_removing_character_updates_saved_plan_counts_and_invalidates_income(pi):
    pid = db.create_profile("Removed pilot")
    try:
        result = _plan(pi, chars=THREE_CHARS, max_jumps=2)
        result["selling"] = {"net_per_day": 100, "batches": [{"net": 700}]}
        removed = result["colonies"][0]["character_id"]
        rid = store.save_plan_run(pid, "active", Settings(cycle_days=3), result, active=True)
        store.strip_character(pid, removed)
        saved = store.get_plan_run(pid, rid)["result"]
        t = saved["totals"]
        assert t["slots_total"] == 4
        assert t["colonies"] == len(saved["colonies"]) < len(result["colonies"])
        assert t["systems"] == len({c["system"] for c in saved["colonies"]})
        assert t["miners"] == sum(c["kind"] == "miner" for c in saved["colonies"])
        assert t["factories"] == t["colonies"] - t["miners"]
        assert t["restarts_per_week"] == round(t["miners"] * 7 / 3, 1)
        assert t["transfers"] == len(saved["transfers"])
        assert t["m3_per_week"] == round(sum(c["m3_per_week"] for c in saved["colonies"]))
        assert t["isk_per_day"] is None and t["isk_per_week"] is None
        assert not saved["sold"] and not saved["selling"]
        assert "Recalculate" in saved["warnings"][-1]["text"]
        for ch in saved["characters"]:
            mine = [c for c in saved["colonies"] if c["character_id"] == ch["character_id"]]
            assert ch["used"] == len(mine)
            assert ch["value_per_day"] == sum(c["value_per_day"] for c in mine)
        store.strip_character(pid, removed)
        assert store.get_plan_run(pid, rid)["result"] == saved
        assert store.list_plan_runs(pid)[0]["totals"] == t
        html = str(templates.env.get_template("pi/_plan_compare.html").module.plan_compare_table(
            store.list_plan_runs(pid), "csrf-test"))
        assert "Character removed · recalculate income" in html
        assert "of 4 slots" in html
    finally:
        db.delete_profile(pid)


def test_removing_idle_character_preserves_income_and_legacy_missing_slots():
    pid = db.create_profile("Idle removal")
    try:
        result = _fake_plan()
        rid = store.save_plan_run(pid, "legacy", Settings(), result)
        store.strip_character(pid, 99)
        saved = store.get_plan_run(pid, rid)["result"]
        assert saved["totals"]["isk_per_day"] == result["totals"]["isk_per_day"]
        assert saved["totals"]["slots_total"] is None
        assert saved["selling"] == result["selling"]
        for ch in saved["characters"]:
            ch["slots"] = 2
        # Remove all remaining pilots, including the final one with no remaining colonies.
        rid2 = store.save_plan_run(pid, "current", Settings(), saved)
        for cid in (1, 2, 3):
            store.strip_character(pid, cid)
        empty = store.get_plan_run(pid, rid2)["result"]
        assert empty["totals"]["slots_total"] == empty["totals"]["colonies"] == 0
        assert empty["totals"]["systems"] == empty["totals"]["restarts_per_week"] == 0
        assert not empty["characters"] and not empty["colonies"]
    finally:
        db.delete_profile(pid)


def test_saved_plan_table_has_units_labels_and_one_activate_form_per_inactive_plan():
    pid = db.create_profile("Compare table")
    try:
        store.save_plan_run(pid, "Active <b>plan</b>", Settings(), _fake_plan(chars=2, systems=("HUB", "NEXT")), active=True)
        store.save_plan_run(pid, "Wide", Settings(use_sell_orders=True),
                            _fake_plan(batches=[{"channel": "jita_sell"}]))
        store.save_plan_run(pid, "legacy", Settings(), {"totals": {}})
        macro = templates.env.get_template("pi/_plan_compare.html").module.plan_compare_table
        html = str(macro(store.list_plan_runs(pid), "csrf-test"))
    finally:
        db.delete_profile(pid)
    assert "Active &lt;b&gt;plan&lt;/b&gt;" in html and "<b>plan</b>" not in html
    assert html.count('aria-current="true"') == 1
    assert html.count('/activate"') == 2 and html.count('/delete"') == 2 and 'value="csrf-test"' in html
    # Income and your time share one period (a week), plus ISK for each hour of that time.
    assert "ISK/day" not in html and "ISK an hour of trips</small>" in html
    for unit in ("323.4M ISK/week", "120,000 m³ / week", "12 / week", "6 of 8 slots",
                 "2 transfers between characters", "/ week"):
        assert unit in html, unit
    assert "3 of 4" in html and "2 of 3" in html                     # characters used of characters in the plan
    assert "EDGE, FAR, HUB, NEXT +1 more" in html and "drop-off HUB" in html
    for label in ("Income", "Your time", "Colonies", "Characters", "Systems", "Restarts", "Haul", "Uncertainty"):
        assert len(re.findall(f'data-label="{label}"', html)) == 3
    assert "Sell orders" in html and "Higher" in html
    assert "votes" not in html.lower() and "demand" not in html.lower()


def test_wizard_can_save_an_answer_while_jumping_to_a_later_step(browser, eve):  # noqa: F811
    c = browser()
    sso_login(c, eve, new_id(), "Jumper")
    pid = me(c)
    store.save_settings(pid, Settings(cycle_days=3, max_tier=2, answered=["goal", "cycle", "area", "tier"], guide_step=8))
    r = c.post("/pi/api/save", json={"cycle_days": 1, "answered": ["goal", "cycle", "area", "tier"], "guide_step": 3},
               headers={"X-CSRF-Token": csrf(c)})
    assert r.status_code == 200
    s = store.load_settings(pid)
    assert (s.cycle_days, s.max_tier, s.guide_step) == (1, 2, 3)      # later answers stay
    assert s.answered == ["goal", "cycle", "area", "tier"]


def _sales(sell=0, courier=0, buyback=0, held_value=0):
    """Batches worth these net ISK: Jita sell orders, Jita buy orders by courier, buyback, and one held batch."""
    batches = [{"channel": c, "net": v, "jita_value": v} for c, v in
               (("jita_sell", sell), ("jita_buy", courier), ("buyback", buyback)) if v]
    if held_value:
        batches.append({"channel": "amarr_buy", "net": -1, "jita_value": held_value, "hold": True})
    return batches


def test_uncertainty_grades_by_share_of_income_so_options_differ():
    # Every option has estimated yield: that shared baseline alone no longer decides the level.
    instant = compare.plan_facts(_fake_plan(batches=_sales(buyback=100)))["uncertainty"]
    some = compare.plan_facts(_fake_plan(batches=_sales(sell=20, buyback=80)), {"use_sell_orders": True})["uncertainty"]
    most = compare.plan_facts(_fake_plan(batches=_sales(sell=80, buyback=20)), {"use_sell_orders": True})["uncertainty"]
    trip = compare.plan_facts(_fake_plan(batches=_sales(courier=50, buyback=50)))["uncertainty"]
    assert (instant["level"], instant["score"]) == ("medium", 20)
    assert (some["level"], some["score"]) == ("medium", 20 + 20)
    assert (trip["level"], trip["score"]) == ("medium", 20 + 25)          # courier to buy orders counts half
    assert (most["level"], most["score"]) == ("higher", 20 + 80)
    assert "Sell orders: 20% of income; price and time to sell can change" in some["reasons"]
    assert "Courier: 50% of income; prices can move during about 3 days in transit" in trip["reasons"]
    assert instant["reasons"] == ["Yield is an estimate until your extractors have run"]
    assert [f["key"] for f in some["factors"]] == ["sell_orders", "courier", "yield_estimated"]
    assert some["factors"][0]["share"] == 0.2 and some["factors"][2]["share"] is None
    measured = compare.plan_facts(_fake_plan(calibrated=True, batches=_sales(buyback=100)))["uncertainty"]
    assert (measured["level"], measured["score"]) == ("lower", 0)


def test_held_batches_count_by_value_and_shares_never_round_to_all_or_nothing():
    held = compare.plan_facts(_fake_plan(calibrated=True, batches=_sales(buyback=75, held_value=25)))["uncertainty"]
    assert (held["level"], held["score"]) == ("medium", 25)
    assert "1 batch held until the courier fee is worth paying (about 25% of product value)" in held["reasons"]
    assert compare._pct(0.996) == "99%" and compare._pct(0.001) == "1%" and compare._pct(1) == "100%"
    assert compare.income_shares([{"channel": "jita_sell"}]) == {"sell": None, "courier": None, "held": None}
    assert compare.uncertainty(False, True, True, 0, 1)["score"] == 100   # capped


def test_saved_plan_table_mutes_reasons_every_plan_shares():
    pid = db.create_profile("Compare shared")
    try:
        store.save_plan_run(pid, "Mostly orders", Settings(use_sell_orders=True),
                            _fake_plan(batches=_sales(sell=80, buyback=20)))
        store.save_plan_run(pid, "Mostly buyback", Settings(use_sell_orders=True),
                            _fake_plan(batches=_sales(sell=20, buyback=80)))
        macro = templates.env.get_template("pi/_plan_compare.html").module.plan_compare_table
        html = str(macro(store.list_plan_runs(pid), "csrf-test"))
        alone = str(macro(store.list_plan_runs(pid)[:1], "csrf-test"))
    finally:
        db.delete_profile(pid)
    shared = ('<small class="uncert-shared">Same for every option: '
              'Yield is an estimate until your extractors have run</small>')
    assert html.count(shared) == 2
    assert html.count('class="uncert-own">Sell orders: ') == 2         # what differs comes first, in full ink
    assert "Sell orders: 80% of income" in html and "Sell orders: 20% of income" in html
    assert "score 100 of 100" in html and "score 40 of 100" in html
    assert "Higher" in html and "Medium" in html
    assert "uncert-shared" not in alone and "Yield is an estimate" in alone     # one plan: nothing to contrast


def test_factory_only_plan_omits_extractor_uncertainty_but_mixed_plan_keeps_it():
    factory = _fake_plan()
    factory['totals'].update(miners=0, factories=6)
    for colony in factory['colonies']:
        colony['kind'] = 'factory'
    facts = compare.plan_facts(factory)
    assert facts['uses_extraction'] is False
    assert facts['uncertainty']['score'] == 0
    assert not any(f['key'].startswith('yield_') for f in facts['uncertainty']['factors'])
    assert 'Measured yield' not in '; '.join(facts['uncertainty']['reasons'])
    # Older saved factory plans without a miner count still carry their explicit colony kinds.
    factory['totals'].pop('miners')
    factory.pop('yield')
    assert compare.plan_facts(factory)['uncertainty']['score'] == 0
    factory['colonies'][0]['kind'] = 'miner'
    mixed = compare.plan_facts(factory)
    assert mixed['uses_extraction'] is True
    assert any(f['key'] == 'yield_unknown' for f in mixed['uncertainty']['factors'])


def test_unknown_miner_count_keeps_extraction_assumptions_for_legacy_plans():
    assert compare.uses_extraction({"totals": {"miners": None}, "colonies": [{"kind": "miner"}]})
    assert compare.uses_extraction({"totals": {}})
