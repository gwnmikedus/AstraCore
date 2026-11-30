"""#509: products you use yourself. Up to the amount you use, a product stays home at what buying it would cost you,
out of the selling batches; the rest sells as usual. Offline, fictional systems, characters and prices only."""
from __future__ import annotations

import pytest

from astracore.modules.pi import routes, service
from astracore.modules.pi.planner import optimizer, selling
from astracore.modules.pi.settings import KEEP_MAX, Settings, keep_amounts

from test_planner import PRICES, TEMPLATES, _area, pi  # noqa: F401 (fixture)

COOLANT, BIOCELLS = 9832, 2329


def test_the_list_reads_a_name_and_units_a_week_either_way_round():
    s = Settings()
    s.update({"keep_products": "Coolant 3000, 1.5k Mechanical Parts, Robotics, Water 0"})
    assert s.keep_products == ["Coolant 3000", "1.5k Mechanical Parts", "Robotics", "Water 0"]
    assert keep_amounts(s) == [("Coolant", 3000.0), ("Mechanical Parts", 1500.0)]   # no amount: left out
    s.update({"keep_products": [f"Coolant {i}" for i in range(1, 30)]})
    assert len(s.keep_products) == KEEP_MAX
    assert keep_amounts({"keep_products": ["Water 70"]}) == [("Water", 70.0)]


def test_it_is_a_plan_answer_the_wizard_and_advanced_page_can_set():
    assert Settings().keep_products == [] and keep_amounts(Settings()) == []
    assert "keep_products" in routes.LIVE_FIELDS
    assert Settings(keep_products=["Coolant 100"]).solve_json() != Settings().solve_json()


def test_a_kept_unit_is_worth_what_buying_it_would_cost_and_unknown_names_are_named(pi):
    books = {COOLANT: {"jita_sell": 12000.0, "jita_buy": 9000.0}}
    s = Settings(hub_system="Jita", use_jita=False, keep_products=["Coolant 700", "Unobtainium 5", "Biocells 70"])
    kv = selling.keep_values(pi, s, books, "Jita", values={COOLANT: 8000.0, BIOCELLS: 9500.0})
    # bought in Jita even when you don't sell there: 100 units a day at the Jita sell price
    assert kv[COOLANT] == (pytest.approx(100.0), pytest.approx(12000.0))
    # no market sells it to you: worth what it sells for, so keeping it earns nothing extra
    assert kv[BIOCELLS] == (pytest.approx(10.0), pytest.approx(9500.0))
    assert selling.keep_unknown(pi, s) == ["Unobtainium"]
    assert selling.keep_values(pi, Settings(), books, "Jita") == {}


def _plan(pi, keep, **kw):
    s = Settings(**{"hub_system": "HUB", "max_jumps": 2, "max_systems": 0, "effort": 100, "max_tier": 2,
                    "cross_character": True, **kw})
    s.keep = keep
    area = _area()
    chars = [{"character_id": i, "name": f"Fictional pilot {i}", "slots": 3, "ccu_level": 5, "colonies": []}
             for i in (1, 2)]
    return optimizer.plan(pi, s, area, {int(k): v for k, v in area["systems"].items()}, chars, PRICES, TEMPLATES)


def test_the_plan_makes_what_you_use_keeps_it_home_and_counts_it_in_the_headline(pi):
    base = _plan(pi, {})
    assert "error" not in base and not base["kept"]
    # a Coolant factory makes about 120 a day; buying that much would cost far more than its inputs sell for
    res = _plan(pi, {COOLANT: (100.0, 40000.0)})
    assert "error" not in res, res
    kept = {r["item"]: r for r in res["kept"]}
    assert set(kept) == {"Coolant"} and 0 < kept["Coolant"]["units_per_day"] <= 100.0
    assert kept["Coolant"]["isk_per_day"] == pytest.approx(40000.0 * kept["Coolant"]["units_per_day"], rel=0.01)
    made = sum(c["out_per_day"].get("Coolant", 0) for c in res["colonies"])
    sold = sum(r["units_per_day"] for r in res["sold"] if r["item"] == "Coolant")
    assert sold == pytest.approx(made - kept["Coolant"]["units_per_day"], abs=0.2)   # only the rest is sold
    t = res["totals"]
    assert t["kept_isk_per_day"] == sum(r["isk_per_day"] for r in res["kept"])
    assert t["isk_per_day"] == round(sum(r["isk_per_day"] for r in res["sold"]) + t["kept_isk_per_day"]
                                     - t["buy_isk_per_day"] - sum(c["tax_per_day"] for c in res["colonies"]))


def test_a_kept_product_the_plan_cannot_make_says_why(pi):
    left_out = _plan(pi, {COOLANT: (100.0, 40000.0)}, product_blacklist=["Coolant"])
    assert not left_out["kept"]
    assert "keep_none" in [w["code"] for w in left_out["warnings"] if isinstance(w, dict)]
    p1 = _plan(pi, {COOLANT: (100.0, 40000.0)}, max_tier=1)
    note = [w for w in p1["warnings"] if isinstance(w, dict) and w["code"] == "keep_tier"]
    assert note and "Allow Up to P2 at Products" in note[0]["text"]


def test_the_income_check_names_what_you_keep():
    res = {"selling": {"net_per_day": 70e6}, "totals": {"isk_per_day": 100e6, "kept_isk_per_day": 30e6},
           "colonies": [], "sold": []}
    c = service.income_check(res)
    assert c["kept"] == 30_000_000 and c["other"] == 0
    assert "kept" not in service.income_check({"selling": {"net_per_day": 1e6}, "totals": {"isk_per_day": 1e6},
                                              "colonies": [], "sold": []})
