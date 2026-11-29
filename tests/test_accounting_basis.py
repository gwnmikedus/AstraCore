"""Operate earnings, the Plan forecast and the plan exports use one accounting basis (#407).

Offline: fictional characters, planets and prices only."""
import astracore.app  # noqa: F401 - Python 3.9 module locks need an event loop before asyncio.run tests
import asyncio
import csv
import io
from datetime import datetime, timedelta, timezone

import pytest

from astracore.modules.pi.planner import operate, optimizer
from test_planner import pi  # noqa: F401 - shared SDE fixture
from test_core import browser, eve  # noqa: F401
from test_market_inputs import INPUT_COST, METADATA, P4, PI, SMARTFAB, VACCINES, WATER, scenario

SOLD_PI, BOUGHT_PI = 2875, 2351          # a P4 product sold and a P3 input bought (fictional trades)


def _iso(hours: float) -> str:
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).strftime("%Y-%m-%dT%H:%M:%SZ")


def _pilot(wallet: dict) -> dict:
    return {"character_id": 1, "name": "Fictional pilot", "colonies": [], "assets": [], "orders": [],
            "contracts": [], "wallet": wallet}


def _trades(**extra) -> dict:
    """320M of PI sales and 100M of PI goods bought, as in the audit's wallet fixture."""
    return {"balance": 3e9,
            "sales": [{"date": _iso(-12), "type_id": SOLD_PI, "qty": 100, "unit_price": 3_200_000.0,
                       "transaction_id": 701}],
            "purchases": [{"date": _iso(-19), "type_id": BOUGHT_PI, "qty": 1000, "unit_price": 100_000.0,
                           "transaction_id": 702}],
            "journal": [{"date": _iso(-12), "ref_type": "transaction_tax", "amount": -10_784_000.0,
                         "context_id": 701}],
            **extra}


# --------------------------------------------------------------------------- Operate
def test_operate_deducts_known_selling_costs_and_bought_inputs_with_complete_history():
    e = operate.earnings(PI, [_pilot(_trades(complete={"transactions": True, "journal": True}))], days=7)
    assert e["proceeds"] == 320_000_000 and e["selling_costs"] == 10_784_000 and e["input_costs"] == 100_000_000
    assert e["inputs_known"] and e["selling_costs_known"] and e["basis"] == "after_inputs"
    assert e["net"] == 320_000_000 - 10_784_000 - 100_000_000
    assert e["net_before_inputs"] == 320_000_000 - 10_784_000


def test_operate_labels_proceeds_before_inputs_when_the_purchase_history_failed():
    # transactions loaded on an earlier refresh but failed now: purchases can't be trusted as complete
    e = operate.earnings(PI, [_pilot(_trades(complete={"transactions": False, "journal": False}, journal=[]))], days=7)
    assert e["basis"] == "before_inputs" and not e["inputs_known"] and not e["selling_costs_known"]
    assert e["net"] == 320_000_000                           # inputs and unknown fees not silently taken as 0
    assert e["input_costs"] == 100_000_000                   # what is known is still shown


def test_operate_data_synced_before_purchases_were_kept_is_before_inputs():
    w = _trades()
    del w["purchases"]
    e = operate.earnings(PI, [_pilot(w)], days=7)
    assert e["basis"] == "before_inputs" and e["input_costs"] == 0 and e["selling_costs_known"]
    assert e["net"] == 320_000_000 - 10_784_000


def test_operate_one_character_without_wallet_history_makes_the_total_partial():
    full = _pilot(_trades(complete={"transactions": True, "journal": True}))
    other = {**_pilot({}), "character_id": 2}
    e = operate.earnings(PI, [full, other], days=7)
    assert e["basis"] == "before_inputs" and not e["selling_costs_known"]


def test_operate_template_names_the_basis():
    from pathlib import Path
    html = Path("src/astracore/modules/pi/templates/pi/operate.html").read_text()
    assert "proceeds before inputs" in html and "net after inputs" in html and "PI inputs bought" in html


def test_wallet_sync_keeps_pi_purchases_and_whether_each_history_loaded(monkeypatch, pi):  # noqa: F811
    from astracore import db
    from astracore.esi import character
    from astracore.esi.client import ESIError
    from test_core import PI_SCOPES, new_id

    pid, cid = db.create_profile("Fictional wallet owner"), new_id()
    db.link_character(cid, pid, "Fictional wallet owner")
    db.save_token(cid, "synthetic-refresh", "synthetic-access", 1199, PI_SCOPES)

    async def token(character_id):
        return "synthetic-access"

    async def affiliation(esi, character_id):
        return {}

    monkeypatch.setattr(character.sso, "access_token", token)
    monkeypatch.setattr(character, "affiliation", affiliation)
    monkeypatch.setattr(character.sde_loader, "cached", lambda: pi)
    journal_up = {"ok": True}

    class ESI:
        cache_waits = {}

        async def get(self, path, **options):
            if path.endswith("/skills/"):
                return {"skills": []}
            if path.endswith("/wallet/"):
                return 3e9
            if path.endswith("/wallet/transactions/"):
                return [{"is_buy": False, "type_id": 2329, "quantity": 100, "unit_price": 3.2e6,
                         "location_id": 1, "transaction_id": 701, "date": _iso(-12)},
                        {"is_buy": True, "type_id": 2396, "quantity": 1000, "unit_price": 1e5,
                         "location_id": 1, "transaction_id": 702, "date": _iso(-19)},
                        {"is_buy": True, "type_id": 34, "quantity": 5, "unit_price": 4.0,      # not PI
                         "location_id": 1, "transaction_id": 703, "date": _iso(-19)}]
            if path.endswith("/wallet/journal/"):
                if journal_up["ok"]:
                    return []
                raise ESIError("simulated ESI request failed", 503)
            return []

    try:
        asyncio.run(character.sync_character(ESI(), cid))
        w = db.get_character(cid)["wallet"]
        assert [t["transaction_id"] for t in w["purchases"]] == [702]
        assert [t["transaction_id"] for t in w["sales"]] == [701]
        assert w["complete"] == {"transactions": True, "journal": True}
        e = operate.earnings(pi, [db.get_character(cid)], days=7)
        assert e["basis"] == "after_inputs" and e["net"] == 320_000_000 - 100_000_000

        journal_up["ok"] = False                           # a failed journal is not "no fees"
        asyncio.run(character.sync_character(ESI(), cid))
        w = db.get_character(cid)["wallet"]
        assert w["complete"] == {"transactions": True, "journal": False}
        assert not operate.earnings(pi, [db.get_character(cid)], days=7)["selling_costs_known"]
    finally:
        db.delete_profile(pid)


# --------------------------------------------------------------------------- Plan forecast and exports
def _audit_like_plan():
    """Bought P3 inputs whose sale value (opportunity value) is below their quoted cost, and customs:
    the value-added figure and the plan headline disagree, as in the audit's 163.4M vs 128.4M."""
    s, area, systems, chars = scenario()
    prices = {P4: 2_000_000.0, SMARTFAB: 80_000.0, VACCINES: 80_000.0, WATER: 400.0}
    return optimizer.plan(PI, s, area, systems, chars, prices, METADATA["templates"], head_yield=3000,
                          buy=INPUT_COST)


def test_colony_shares_add_up_to_the_plan_headline():
    res = _audit_like_plan()
    assert "error" not in res and res["bought"] and res["colonies"]
    total = res["totals"]["isk_per_day"]
    value_added = sum(c["value_per_day"] for c in res["colonies"])
    assert value_added > total + 1000                       # the old per-colony figure overstates the plan
    shares = sum(c["net_per_day"] for c in res["colonies"])
    assert abs(shares - total) <= len(res["colonies"]) + 1    # rounding only
    assert sum(c["bought_cost_per_day"] for c in res["colonies"]) == pytest.approx(
        res["totals"]["buy_isk_per_day"], abs=len(res["colonies"]) + 1)


def test_export_rows_reconcile_and_label_the_basis():
    res = _audit_like_plan()
    ex = optimizer.export_rows(res)
    assert sum(r["isk_per_day"] for r in ex["rows"]) + ex["rest"] == res["totals"]["isk_per_day"]
    assert abs(ex["rest"]) <= len(ex["rows"]) + 1
    assert ex["basis"] == optimizer.PLAN_BASIS and "quoted cost" in ex["basis"] and "customs" in ex["basis"]


def test_plans_saved_before_per_colony_costs_still_reconcile_with_a_labelled_row():
    res = _audit_like_plan()
    for c in res["colonies"]:
        c.pop("net_per_day"), c.pop("bought_cost_per_day")
    ex = optimizer.export_rows(res)
    assert sum(r["isk_per_day"] for r in ex["rows"]) + ex["rest"] == res["totals"]["isk_per_day"]
    assert ex["rest"] < 0 and "quoted cost" in ex["rest_label"] and "saved before" in ex["rest_label"]
    assert all(r["bought_inputs_per_day"] is None for r in ex["rows"])


def test_csv_export_reproduces_the_plan_arithmetic(browser, eve, pi, monkeypatch):
    from astracore.modules.pi import store
    from astracore.modules.pi.settings import Settings
    from test_first_build import _saved_plan

    client = browser()
    pid, plan = _saved_plan(client, eve, pi, monkeypatch, "Fictional accountant")
    plan = {**plan, "colonies": [dict(c) for c in plan["colonies"]]}
    # make the plan headline differ from the colonies' value-added sum, as bought inputs and customs do
    for c in plan["colonies"]:
        c["tax_per_day"], c["net_per_day"], c["bought_cost_per_day"] = 1000, c["value_per_day"] - 1500, 500
    plan["totals"] = {**plan["totals"], "isk_per_day": sum(c["net_per_day"] for c in plan["colonies"]) - 7}
    run = store.save_plan_run(pid, "Accounting basis", Settings(), plan)
    text = client.get(f"/pi/export/plan.csv?plan={run}").text
    rows = list(csv.DictReader(io.StringIO(text)))
    colonies = [r for r in rows if r["planet"]]
    total = next(r for r in rows if r["template"].startswith("Plan total"))
    rest = next(r for r in rows if r["template"].startswith("Not split by colony"))
    assert float(total["isk_per_day"]) == plan["totals"]["isk_per_day"]
    assert sum(float(r["isk_per_day"]) for r in colonies) + float(rest["isk_per_day"]) == float(total["isk_per_day"])
    assert all(r["accounting_basis"] == optimizer.PLAN_BASIS for r in colonies)
    assert [float(r["value_added_per_day"]) for r in colonies] == [c["value_per_day"] for c in plan["colonies"]]
    md = client.get(f"/pi/export/plan.md?plan={run}").text
    assert "Colony ISK/day basis: " + optimizer.PLAN_BASIS in md
