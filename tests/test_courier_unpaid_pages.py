"""A batch no courier pays to ship, and the trips to a courier pickup, said the same on every page and export
(#473, #475): Operate, plan.md and plan.csv, the comparison's uncertainty, the market-demand table and the restock list.

Offline and fictional: names are made up; the plan is a saved result built by hand.
"""
import csv
import io
from pathlib import Path

from jinja2 import Environment

from astracore.modules.pi import store
from astracore.modules.pi.planner import checklist, compare, haul, operate, optimizer, selling
from astracore.modules.pi.settings import Settings
from test_core import browser, eve, me, new_id, sso_login  # noqa: F401
from test_first_build import _saved_plan
from test_planner import pi  # noqa: F401 (fixture)

HOME, PICKUP = "Fictional home", "Fictional pickup"
NOTE = "No courier pays for this batch: Fictional Freight charges 5.0M to take it from Fictional pickup to Jita."
UNPAID = {"channel": "jita_buy", "label": "Courier → Jita, sell to buy orders", "speed": "~3 days",
          "items": {"Fictional P1": 600}, "m3": 112.0, "jita_value": 330_000, "net": -4_670_000, "hold": True,
          "unpaid": True, "note": NOTE,
          "contract": {"type": "Courier", "assign_to": "Fictional Freight", "from": PICKUP, "to": "Jita 4-4",
                       "reward": 5_000_000, "collateral": 330_000, "expiration": "7 days", "completion": "3 days",
                       "move_first": "Fictional Freight doesn't pick up in Fictional home: move it first."}}
STAGE = {"pickup": PICKUP, "jumps": 8, "every_days": 7.0, "out_m3": 1000, "in_m3": 2000, "capacity_m3": 350_000,
         "ship": "freighter", "trips": 1, "trips_per_week": 1.0, "minutes_per_week": 24.0, "isk_per_day": 2_000_000,
         "text": "≈ 1 trip of 8 jumps a week in a freighter"}


def _operate_batches(batch):
    template = Path("src/astracore/modules/pi/templates/pi/operate.html").read_text()
    start = template.index("      {% for b in g.plan.batches %}")
    end = template.index("    </div>\n    {% endfor %}", start)
    env = Environment()
    env.filters.update(m3=str, num=str, isk=str)
    return env.from_string(template[start:end]).render(g={"plan": {"batches": [batch]}}, eve_img=lambda *a: "",
                                                       external_link=lambda *a: "", unpaid_status=selling.UNPAID_STATUS)


def test_operate_says_no_courier_pays_and_offers_no_contract_to_copy():
    html = _operate_batches(UNPAID)
    assert selling.UNPAID_STATUS in html and NOTE in html
    assert "hold" not in html and "data-copy" not in html and "5000000" not in html
    # a batch held for a later shipment still shows its contract, and now also says why it waits
    held = {**UNPAID, "unpaid": False, "note": "Too small for Fictional Freight's minimum fee (5.0M): keep it."}
    html = _operate_batches(held)
    assert "hold" in html and 'data-copy="5000000"' in html and "Too small" in html
    stock = [{"location": "Fictional station", "system": HOME, "m3": 112, "jita_value": 330_000, "character": "A",
              "plan": {"batches": [UNPAID]}}]
    [advice] = operate.consolidate(stock)["advice"]
    assert advice["unpaid"] and advice["note"] == NOTE and advice["net"] == 0


def test_the_uncertainty_and_the_demand_table_call_it_unpaid_not_held():
    res = {"selling": {"batches": [UNPAID, {"channel": "amarr_buy", "items": {}, "m3": 10, "net": 1_000_000}]},
           "totals": {"colonies": 1}}
    facts = compare.plan_facts(res, Settings())
    assert facts["held_batches"] == 0
    assert any("1 batch no courier pays to ship, not counted as income" in r for r in facts["uncertainty"]["reasons"])
    assert not any("held until" in r for r in facts["uncertainty"]["reasons"])
    render = Path("src/astracore/static/js/plan-render.js").read_text()
    assert "r.unpaid ? ' · no courier pays, not counted as income'" in render


def test_export_rows_give_unpaid_products_their_own_row():
    res = {"totals": {"isk_per_day": 960_000, "unpaid_isk_per_day": 40_000},
           "colonies": [{"net_per_day": 1_000_000, "value_per_day": 1_200_000, "tax_per_day": 0,
                         "bought_cost_per_day": 0}]}
    ex = optimizer.export_rows(res)
    assert ex["unpaid"] == -40_000 and "no courier pays" in ex["unpaid_label"]
    assert ex["rest"] == 0                                # not "rounding and small leftovers"
    assert sum(r["isk_per_day"] for r in ex["rows"]) + ex["rest"] + ex["unpaid"] == ex["total"]


def test_plan_exports_say_unpaid_and_name_the_trips_to_the_pickup(browser, eve, pi, monkeypatch):
    client = browser()
    pid, plan = _saved_plan(client, eve, pi, monkeypatch, "Fictional exporter")
    plan["totals"] = {**plan["totals"], "unpaid_isk_per_day": 40_000}
    plan["selling"] = {"every_days": 7, "dropoff": HOME, "origin": PICKUP, "origin_jumps": 8, "batches": [UNPAID]}
    plan["stage_trip"] = STAGE
    run = store.save_plan_run(pid, "Unpaid batch", Settings(), plan)
    md = client.get(f"/pi/export/plan.md?plan={run}").text
    assert f"- {selling.UNPAID_STATUS} - {NOTE}" in md and "reward 5,000,000" not in md and "- hold" not in md
    assert haul.stage_sentence(STAGE) in md
    assert "Take the goods to Fictional pickup and collect bought inputs there: ≈ 1 trip of 8 jumps a week" in md
    rows = list(csv.reader(io.StringIO(client.get(f"/pi/export/plan.csv?plan={run}").text)))
    assert any("products no courier pays to ship, not counted as income" in r for r in map(" ".join, rows))


def test_operate_names_the_pickup_for_inputs_and_counts_its_trips():
    plan = {"hub": HOME, "selling": {"dropoff": HOME, "origin": PICKUP, "origin_jumps": 8, "batches": []}}
    bought = [{"item": "Fictional P2", "type_id": 2321, "units_per_day": 10,
               "sources": [{"channel": "amarr_order", "units_per_day": 10, "isk_per_unit": 1000.0,
                            "goods_isk_per_unit": 900.0}]}]
    from test_courier_paths import PI
    rows, unresolved = checklist.plan_input_rows(PI, {"Fictional P2": 30}, bought, HOME, plan)
    assert not unresolved and rows[0]["pickup"]["text"] == "courier to Fictional pickup, carry it 8 jumps home"
    rows, _ = checklist.plan_input_rows(PI, {"Fictional P2": 30}, bought, HOME)
    assert rows[0]["pickup"] is None
    note = haul.plan_trip_note({"result": {"stage_trip": STAGE}})
    assert note.startswith("Your active plan's time estimate counts its trips to the courier pickup in Fictional pickup")
    template = Path("src/astracore/modules/pi/templates/pi/operate.html").read_text()
    assert "Buy these every {{ rb.cycle_days|num(1) }} days (one restock round)" in template
    assert "on your trips to the pickup,\n    with the products going out: {{ rb.stage.text }}." in template
