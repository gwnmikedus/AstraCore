"""Market demand: does the plan's output fit the buyers and the trade volume at the chosen market?

Offline: fake order-book depth and trade history on top of the planner's hand-built SDE subset."""
from __future__ import annotations

from datetime import date, timedelta

import pytest

from astracore.modules.pi.planner import demand, prices, selling
from astracore.modules.pi.settings import Settings
from test_planner import pi  # noqa: F401 - shared SDE fixture

BIOCELLS = 2329


def books(**extra):
    b = {"jita_buy": 10000.0, "jita_sell": 11000.0, "amarr_buy": 9500.0, "amarr_sell": 10500.0, "home_buy": 7000.0}
    b.update(extra)
    return {BIOCELLS: b}


def history(avg_volume=50_000.0, days=30, cv=0.04, market="jita"):
    return {market: {BIOCELLS: {"avg_volume": avg_volume, "days": days, "window": 30,
                                "last": "2026-10-10", "price_cv": cv}}}


def assess(pi, s, bk, hist, dropoff, units, local=True):  # noqa: F811
    sp = selling.sell_plan(pi, s, bk, dropoff, units, per_day=False, local=local)
    rows = selling.compare_table(pi, s, bk, dropoff, list(units), local)
    return demand.assess(pi, s, bk, hist, sp, rows, units, books_at=1.0, history_at=2.0)


def test_fill_walks_the_book_and_reports_the_shortfall():
    f = demand.fill([[100.0, 10], [90.0, 10]], 15)
    assert f["filled"] == 15 and f["short"] == 0 and f["levels"] == 2 and f["worst_price"] == 90.0
    assert f["avg_price"] == pytest.approx((10 * 100 + 5 * 90) / 15)
    short = demand.fill([[100.0, 10]], 25)
    assert short["filled"] == 10 and short["short"] == 15
    assert demand.fill([], 5)["filled"] == 0


def test_depth_merges_levels_and_skips_minimum_volume_orders():
    orders = [{"price": 10.0, "volume_remain": 5}, {"price": 12.0, "volume_remain": 3},
              {"price": 10.0, "volume_remain": 2}, {"price": 13.0, "volume_remain": 100, "min_volume": 50}]
    assert prices.depth(orders, best_first=max) == [[12.0, 3], [10.0, 7]]
    assert prices.depth(orders, best_first=min) == [[10.0, 7], [12.0, 3]]


def test_history_summary_covers_only_the_recent_window():
    today = date(2026, 10, 11)
    rows = [{"date": (today - timedelta(days=d)).isoformat(), "volume": 300, "average": 100 + d % 2 * 10}
            for d in range(1, 11)]
    rows.append({"date": (today - timedelta(days=60)).isoformat(), "volume": 1_000_000, "average": 5})
    h = prices.summarise_history(rows, today)
    assert h["days"] == 10 and h["window"] == 30 and h["last"] == "2026-10-10"
    assert h["avg_volume"] == pytest.approx(10 * 300 / 30)      # quiet days count as zero traded
    assert 0 < h["price_cv"] < 0.1
    assert prices.summarise_history([], today)["days"] == 0


def test_too_few_buyers_is_flagged_with_real_proceeds(pi):  # noqa: F811
    s = Settings(use_buyback=False, use_local=False, use_amarr=False)
    bk = books(jita_buy_depth=[[10000.0, 300], [9900.0, 200]])
    d = assess(pi, s, bk, history(), "Jita", {BIOCELLS: 1000}, local=False)
    row = d["rows"][0]
    assert row["status"] == "short" and row["visible_units"] == 500
    im = row["immediate"]
    tax = 1 - s.sales_tax_pct / 100
    assert im["filled"] == 500 and im["short"] == 500
    assert im["avg_net"] == pytest.approx((300 * 10000 + 200 * 9900) / 500 * tax, rel=1e-6)
    assert "only 500 of the 1,000" in row["advice"] and "smaller batches" in row["advice"]
    assert d["warnings"] and d["books_at"] == 1.0 and d["history_at"] == 2.0


def test_thin_book_suggests_a_market_that_can_take_the_batch(pi):  # noqa: F811
    s = Settings(use_buyback=False, use_local=True, use_amarr=True)
    bk = books(jita_buy_depth=[[10000.0, 1000], [8000.0, 500_000]],
               amarr_buy_depth=[[9500.0, 500_000]])
    d = assess(pi, s, bk, history(avg_volume=1e7), "7G-QIG", {BIOCELLS: 100_000})
    row = next(r for r in d["rows"] if r["channel"] == "jita_buy")
    assert row["status"] == "thin" and row["immediate"]["short"] == 0
    assert row["immediate"]["avg_net"] < row["immediate"]["quoted_net"]      # hauling + tax stay consistent
    assert row["alternative"]["channel"] == "amarr_buy"


def test_output_large_against_daily_volume_is_thin(pi):  # noqa: F811
    s = Settings(use_buyback=False, use_local=False, use_amarr=False)
    bk = books(jita_buy_depth=[[10000.0, 1_000_000]])
    d = assess(pi, s, bk, history(avg_volume=2000), "Jita", {BIOCELLS: 1000}, local=False)
    assert d["rows"][0]["status"] == "thin" and d["rows"][0]["volume_share"] == 0.5


def test_sell_orders_get_an_estimated_horizon_and_uncertainty(pi):  # noqa: F811
    s = Settings(use_buyback=False, use_local=False, use_amarr=False, use_sell_orders=True, ship_every_days=7)
    bk = books(jita_buy_depth=[[10000.0, 1_000_000]])
    d = assess(pi, s, bk, history(avg_volume=100, cv=0.08), "Jita", {BIOCELLS: 1000}, local=False)
    row = d["rows"][0]
    assert row["side"] == "sell" and row["immediate"] is None
    assert row["horizon_days"] == [pytest.approx(33.3), pytest.approx(100.0)]
    assert row["price_uncertainty_pct"] == 8.0
    assert row["status"] == "slow" and "Estimate" in row["advice"]
    fast = assess(pi, s, bk, history(avg_volume=1e6), "Jita", {BIOCELLS: 1000}, local=False)
    assert fast["rows"][0]["status"] == "ok" and not fast["warnings"]


def test_missing_history_is_called_out_without_alarming(pi):  # noqa: F811
    s = Settings(use_buyback=False, use_local=False, use_amarr=False)
    bk = books(jita_buy_depth=[[10000.0, 1_000_000]])
    d = assess(pi, s, bk, {}, "Jita", {BIOCELLS: 1000}, local=False)
    row = d["rows"][0]
    assert row["status"] == "unknown" and "No trade history" in row["advice"]
    assert not d["warnings"] and d["history_days_min"] == 0


def test_buyback_explains_unpublished_capacity(pi):  # noqa: F811
    d = assess(pi, Settings(), books(), history(), "7G-QIG", {BIOCELLS: 100})
    row = next(r for r in d["rows"] if r["channel"] == "buyback")
    assert row["side"] == "buyback" and row["status"] == "ok" and "doesn't publish" in row["advice"]


# --- demand shapes the plan -------------------------------------------------------------
def test_realistic_values_price_flagged_batches_at_what_buyers_pay(pi):  # noqa: F811
    s = Settings(use_buyback=False, use_local=False, use_amarr=False)
    tax = 1 - s.sales_tax_pct / 100
    short = assess(pi, s, books(jita_buy_depth=[[10000.0, 300], [9900.0, 200]]), history(), "Jita",
                   {BIOCELLS: 1000}, local=False)
    walked = (300 * 10000 + 200 * 9900) * tax
    real = demand.realistic_values(short, {BIOCELLS: 10000 * tax})
    assert real[BIOCELLS] == pytest.approx(walked / 1000, rel=1e-4)    # unsold half earns nothing
    ok = assess(pi, s, books(jita_buy_depth=[[10000.0, 1_000_000]]), history(), "Jita", {BIOCELLS: 1000}, local=False)
    assert demand.realistic_values(ok, {BIOCELLS: 10000 * tax}) == {}
    # a cheaper channel that takes the whole batch is worth more than leaving half of it unsold
    s2 = Settings(use_buyback=False, use_local=False, use_amarr=True)
    alt = assess(pi, s2, books(jita_buy_depth=[[10000.0, 300]], amarr_buy_depth=[[9500.0, 1_000_000]]),
                 history(avg_volume=100_000), "7G-QIG", {BIOCELLS: 20_000})   # beats VOC's minimum fee; 20% of a day
    row = alt["rows"][0]
    assert row["status"] == "short" and row["alternative"]["channel"] == "amarr_buy"
    expected = (300 * row["immediate"]["avg_net"] + 19_700 * row["alternative"]["value"]) / 20_000
    real = demand.realistic_values(alt, {BIOCELLS: row["immediate"]["quoted_net"]})
    assert real[BIOCELLS] == pytest.approx(expected, rel=1e-4)
    # A held batch ships with a later one, but it still has to sell: the plan counts it, so it is valued too.
    held = {**alt, "rows": [{**row, "hold": True}]}
    assert demand.realistic_values(held, {BIOCELLS: row["immediate"]["quoted_net"]}) == real


def test_lowball_orders_are_no_room_for_an_alternative(pi):  # noqa: F811
    """A market with 100 real buyers and a 1-ISK order for 10 million units can't take a 20,000-unit batch: the
    lowball order is no buyer for the alternative either, so the short batch isn't valued at that market's price."""
    s = Settings(use_buyback=False, use_local=False, use_amarr=True)
    out = {}
    for name, amarr in (("real", [[9500.0, 1_000_000]]), ("lowball", [[9500.0, 100], [1.0, 10_000_000]])):
        d = assess(pi, s, books(jita_buy_depth=[[10000.0, 300]], amarr_buy_depth=amarr),
                   history(avg_volume=100_000), "7G-QIG", {BIOCELLS: 20_000})   # 20% of a day: under the cap
        row = d["rows"][0]
        out[name] = (row, demand.realistic_values(d, {BIOCELLS: row["immediate"]["quoted_net"]}))
    assert out["real"][0]["alternative"]["channel"] == "amarr_buy"
    row, real = out["lowball"]
    assert row["status"] == "short" and row["alternative"] is None
    assert real[BIOCELLS] == pytest.approx(300 * row["immediate"]["avg_net"] / 20_000, rel=1e-3)   # nothing else
    assert real[BIOCELLS] < out["real"][1][BIOCELLS]


def test_a_held_slow_batch_is_flagged_and_valued_down(pi):  # noqa: F811
    """A batch held back (the courier fee eats it) that takes months to sell is flagged like any other, with an
    alternative, and re-planning values it at what it really fetches within the shipping cycle."""
    s = Settings(use_buyback=False, use_local=False, use_amarr=False, use_sell_orders=True, ship_every_days=7)
    bk = books(jita_buy_depth=[[10000.0, 1_000_000]])
    units = {BIOCELLS: 1000}
    sp = selling.sell_plan(pi, s, bk, "Jita", units, per_day=False, local=False)
    for b in sp["batches"]:
        b["hold"] = True
    rows = selling.compare_table(pi, s, bk, "Jita", list(units), False)
    d = demand.assess(pi, s, bk, history(avg_volume=100), sp, rows, units)
    row = d["rows"][0]
    assert row["hold"] and row["status"] == "slow" and d["warnings"]
    assert row["alternative"] and row["alternative"]["channel"] == "jita_buy"
    real = demand.realistic_values(d, {BIOCELLS: row["value"]})
    frac = 7 / (sum(row["horizon_days"]) / 2)
    assert real[BIOCELLS] == pytest.approx(frac * row["value"] + (1 - frac) * row["alternative"]["value"], rel=1e-4)
    assert real[BIOCELLS] < row["value"]


def test_a_batch_no_courier_pays_for_fetches_nothing(pi):  # noqa: F811
    """A held batch marked unpaid (no courier pays to ship it) is worth 0 to the re-plan, whatever its buyers."""
    s = Settings(use_buyback=False, use_local=False, use_amarr=False)
    bk = books(jita_buy_depth=[[10000.0, 1_000_000]])
    units = {BIOCELLS: 1000}
    sp = selling.sell_plan(pi, s, bk, "Jita", units, per_day=False, local=False)
    for b in sp["batches"]:
        b.update(hold=True, unpaid=True)
    rows = selling.compare_table(pi, s, bk, "Jita", list(units), False)
    d = demand.assess(pi, s, bk, history(), sp, rows, units)
    assert d["rows"][0]["status"] == "ok" and d["rows"][0]["unpaid"]
    assert demand.realistic_values(d, {BIOCELLS: 9000.0}) == {BIOCELLS: 0.0}
    assert demand.realistic_values(d, {BIOCELLS: 0.0}) == {}


from astracore.modules.pi import service  # noqa: E402
from astracore.modules.pi.planner import optimizer  # noqa: E402
from test_planner import CHARS, TEMPLATES, _area  # noqa: E402

BIOFUELS, OTHER_P1 = 2396, (2399, 2390, 3645)
_real_warm_history = service.warm_history   # conftest swaps it for a no-op in every test


def _ctx(pi, biofuels_depth):  # noqa: F811
    """A miners-only plan sold in Jita: Biofuels quotes 2,000 ISK, everything else 800 with deep books."""
    s = Settings(hub_system="HUB", max_jumps=1, max_systems=0, effort=100, max_tier=1,
                 use_buyback=False, use_local=False, use_amarr=False)
    bk = {t: {"jita_buy": 800.0, "jita_buy_depth": [[800.0, 10_000_000]]} for t in OTHER_P1}
    bk[BIOFUELS] = {"jita_buy": 2000.0, "jita_buy_depth": biofuels_depth}
    area = _area()
    return dict(pi=pi, s=s, solve_s=s, area=area, systems={int(k): v for k, v in area["systems"].items()},
                chars=CHARS, tpl=TEMPLATES, overrides={}, head_yield=s.head_yield_per_hour, books=bk,
                books_at=1.0, history={}, history_at=None, dropoff="Jita", local=False, origin="Jita",
                origin_jumps=0, seller=None, measured={}, manual_overrides={}, calibrated=None,
                values=selling.best_values(pi, s, bk, "Jita", False, "Jita"))


def _counting(monkeypatch):
    calls = []
    real = optimizer.plan

    def plan(*a, **kw):
        calls.append(a[5])
        return real(*a, **kw)
    monkeypatch.setattr(optimizer, "plan", plan)
    return calls


def test_a_replan_caps_the_channel_values_the_solve_weighs_too(pi, monkeypatch):  # noqa: F811
    """#485: the solve weighs a product sold on your own trip by its channel values, so a re-plan that only lowered
    `values` left a thin self-hauled product at its quote. The re-plan's solve gets no channel above the value."""
    seen = []
    real = optimizer.plan

    def plan(*a, **kw):
        seen.append(a[11])
        return real(*a, **kw)
    monkeypatch.setattr(optimizer, "plan", plan)
    ctx = _ctx(pi, [[2000.0, 500]])
    other = OTHER_P1[0]
    ctx["sell_channels"] = {BIOFUELS: {"jita_self": 2100.0, "jita_buy": 1910.0}, other: {"jita_buy": 760.0}}
    service.run_plan(ctx)
    assert len(seen) == 2 and seen[0] is ctx["sell_channels"]            # the first solve: the quotes as they are
    marked = seen[1][BIOFUELS]
    assert max(marked.values()) < 1910.0 and marked["jita_self"] == marked["jita_buy"]
    assert seen[1][other] == {"jita_buy": 760.0}                          # products not valued down stay
    assert service.capped_channels(None, {BIOFUELS: 1.0}, {BIOFUELS: 2.0}) is None


def test_plan_moves_off_a_market_that_cannot_take_the_batch(pi, monkeypatch):  # noqa: F811
    calls = _counting(monkeypatch)
    res = service.run_plan(_ctx(pi, [[2000.0, 500]]))       # 500 buyers for thousands of units a week
    assert len(calls) == 2 and calls[1][BIOFUELS] < calls[0][BIOFUELS]
    assert BIOFUELS not in {x["type_id"] for x in res["sold"]}
    # Biofuels left the mix: it's listed as dropped, in plain words, never "valued at 0.00"
    assert res["demand"]["replanned"] == []
    assert res["demand"]["dropped"] == [{"type_id": BIOFUELS, "item": "Biofuels",
                                         "reason": "buyers in Jita 4-4 can't take a full batch"}]
    msg = next(w["text"] for w in res["warnings"] if w["code"] == "replan")
    assert msg == ("We left out Biofuels: buyers in Jita 4-4 can't take a full batch. Details under Market demand.")
    # the demand table describes the plan that was kept
    assert {r["type_id"] for r in res["demand"]["rows"]} == {x["type_id"] for x in res["sold"]}


def test_plan_solves_once_when_buyers_can_take_everything(pi, monkeypatch):  # noqa: F811
    calls = _counting(monkeypatch)
    res = service.run_plan(_ctx(pi, [[2000.0, 10_000_000]]))
    assert len(calls) == 1 and BIOFUELS in {x["type_id"] for x in res["sold"]}
    assert res["demand"]["replanned"] == [] and not any(w["code"] == "replan" for w in res["warnings"])


def test_plan_keeps_a_thin_product_that_still_pays_best(pi, monkeypatch):  # noqa: F811
    calls = _counting(monkeypatch)
    res = service.run_plan(_ctx(pi, [[2000.0, 500], [1700.0, 10_000_000]]))   # walking costs ~15%, still > 800
    assert len(calls) == 2
    assert BIOFUELS in {x["type_id"] for x in res["sold"]}
    assert any(r["status"] == "thin" for r in res["demand"]["rows"])
    # the plan keeps it, but never counts it above what the walked book pays (the headline included)
    row = next(r for r in res["demand"]["rows"] if r["type_id"] == BIOFUELS)
    replanned, = res["demand"]["replanned"]
    assert replanned["item"] == "Biofuels" and replanned["realistic"] < replanned["quoted"]
    assert replanned["realistic"] == pytest.approx(row["immediate"]["avg_net"], rel=1e-3)
    sold = next(x for x in res["sold"] if x["type_id"] == BIOFUELS)
    assert sold["isk_per_day"] == pytest.approx(sold["units_per_day"] * replanned["realistic"], rel=1e-3)
    assert res["totals"]["isk_per_day"] == pytest.approx(sum(x["isk_per_day"] for x in res["sold"]) -
                                                         sum(c.get("tax_per_day", 0) for c in res["colonies"]), abs=5)
    msg = next(w["text"] for w in res["warnings"] if w["code"] == "replan")
    assert msg == ("We priced Biofuels lower: a full batch pushes the Jita 4-4 price down too far. "
                   "Details under Market demand.")


def test_colony_rows_still_add_up_to_a_headline_counted_lower(pi):  # noqa: F811
    """The kept plan counts Biofuels lower without solving again: the colonies that make it carry that cut, so the
    export's colony rows add up to the headline (its "rounding and small leftovers" row stays about 0)."""
    deep = service.run_plan(_ctx(pi, [[2000.0, 10_000_000]]))
    res = service.run_plan(_ctx(pi, [[2000.0, 500], [1700.0, 10_000_000]]))
    assert res["demand"]["replanned"] and res["totals"]["isk_per_day"] < deep["totals"]["isk_per_day"]
    makers = [c for c in res["colonies"] if "Biofuels" in (c.get("out_per_day") or {})]
    assert makers and all(c["net_per_day"] < c["value_per_day"] for c in makers)
    assert abs(optimizer.export_rows(res)["rest"]) <= abs(optimizer.export_rows(deep)["rest"]) + len(makers)
    # each character card shows what its colony rows add up to, the cut included
    for ch in res["characters"]:
        mine = [c["value_per_day"] for c in res["colonies"] if c["character_id"] == ch["character_id"]]
        assert ch["value_per_day"] == pytest.approx(sum(mine), abs=1)
    cut_chars = {c["character_id"] for c in makers}
    assert any(ch["value_per_day"] < next(d for d in deep["characters"] if d["character_id"] == ch["character_id"])
               ["value_per_day"] for ch in res["characters"] if ch["character_id"] in cut_chars)


def test_character_values_follow_their_colonies():
    res = {"colonies": [{"character_id": 1, "value_per_day": 700}, {"character_id": 1, "value_per_day": 400},
                        {"character_id": 2, "value_per_day": 300}],
           "characters": [{"character_id": 1, "value_per_day": 1500}, {"character_id": 2, "value_per_day": 300},
                          {"character_id": 3, "value_per_day": 0}]}
    service.character_values(res)
    assert [ch["value_per_day"] for ch in res["characters"]] == [1100, 300, 0]


def test_colonies_cut_spreads_a_cut_over_the_makers_pro_rata():
    cols = [{"out_per_day": {"Fictional Gel": 30.0}, "net_per_day": 1000, "value_per_day": 1200},
            {"out_per_day": {"Fictional Gel": 10.0, "Fictional Water": 5.0}, "net_per_day": 500, "value_per_day": 600},
            {"out_per_day": {"Fictional Water": 50.0}, "net_per_day": 300, "value_per_day": 300}]
    service.colonies_cut(cols, "Fictional Gel", 400.0)
    assert [c["net_per_day"] for c in cols] == [700, 400, 300]
    assert [c["value_per_day"] for c in cols] == [900, 500, 300]


class _Names:
    names = {1: "Fictional Gel", 2: "Fictional Foam", 3: "Fictional Dust", 4: "Fictional Water"}

    def name(self, t):
        return self.names[t]


def _shifting_plan(flagged_by_pass, fetch=0.4):
    """A fake solve whose mix depends on which products are valued down: each pass sells the products in
    `flagged_by_pass[k]` (k = solves so far), all of them flagged "thin" by the demand check at 40% of the quote."""
    calls = []
    quoted = {1: 1000.0, 2: 1100.0, 3: 1200.0, 4: 100.0}
    names = _Names.names

    def solve_with(values, caps=None):
        sell = flagged_by_pass[min(len(calls), len(flagged_by_pass) - 1)]
        calls.append(dict(values))
        sold = [{"type_id": t, "item": names[t], "units_per_day": 100.0, "isk_per_day": round(100 * values[t])}
                for t in sorted(sell | {4})]
        rows = [{"type_id": t, "item": names[t], "status": "thin", "side": "buy", "reason": f"{names[t]} buyers are thin",
                 "value": quoted[t], "alternative": None, "book_missing": False, "volume_share": None,
                 "immediate": {"filled": 100 * fetch, "short": 100 * (1 - fetch), "avg_net": quoted[t]}}
                for t in sorted(sell)]
        return {"sold": sold, "totals": {"isk_per_day": sum(x["isk_per_day"] for x in sold), "isk_per_week": 0},
                "demand": {"rows": rows, "replanned": [], "dropped": [], "cycle_days": 7.0},
                "selling": {"every_days": 7, "batches": [{"channel": "jita_buy", "net": 7 * x["isk_per_day"],
                                                          "items": {x["item"]: 700.0}} for x in sold]},
                "channels": [{"type_id": x["type_id"], "item": x["item"], "channels": {"jita_buy": quoted[x["type_id"]]}}
                             for x in sold],
                "warnings": [], "solve_seconds": 1.0}
    return calls, quoted, solve_with


def test_a_product_the_replan_adds_is_checked_too():
    """The re-plan drops a thin product, and the next mix brings in another product whose market is thin too. That
    one is checked and valued down as well (one more solve), and the headline never counts it at the quote."""
    calls, quoted, solve_with = _shifting_plan([{1}, {2}, {3}])
    base = dict(quoted)
    res = service.demand_replan(_Names(), solve_with, solve_with(base), base)
    assert len(calls) == 3                                   # the first solve and REPLAN_PASSES more
    assert calls[1][1] == pytest.approx(400.0) and calls[2][2] == pytest.approx(440.0)   # each pass marks the new one
    # the last mix (it earns most, counted honestly) sells Dust, which no earlier pass checked: it counts at 40%
    # too, headline and batches alike
    assert {x["type_id"] for x in res["sold"]} == {3, 4}
    assert res["totals"]["isk_per_day"] == round(100 * 480.0 + 100 * 100.0)
    assert next(x for x in res["sold"] if x["type_id"] == 3)["isk_per_day"] == 48_000
    assert res["selling"]["net_per_cycle"] == 7 * 48_000 + 7 * 10_000
    d = res["demand"]
    assert [r["item"] for r in d["replanned"]] == ["Fictional Dust"]
    assert [r["item"] for r in d["dropped"]] == ["Fictional Foam", "Fictional Gel"]
    msg = next(w["text"] for w in res["warnings"] if w["code"] == "replan")
    assert msg.startswith("We left out Fictional Foam and Fictional Gel and priced Fictional Dust lower (")
    assert "ISK" not in msg and res["solve_seconds"] == 3.0


def test_the_first_mix_is_kept_when_replanning_earns_less_but_never_counted_at_the_quote():
    """Every re-planned mix earns less: the first plan stays, with its thin product counted at what sells."""
    calls, quoted, solve_with = _shifting_plan([{1}, set()])
    base = {**quoted, 1: 1000.0}
    first = solve_with(base)
    res = service.demand_replan(_Names(), solve_with, first, base)
    assert len(calls) == 2 and res is first
    assert res["totals"]["isk_per_day"] == round(100 * 400.0 + 100 * 100.0)
    assert [r["item"] for r in res["demand"]["replanned"]] == ["Fictional Gel"] and res["demand"]["dropped"] == []


def test_a_batch_no_courier_pays_for_is_left_to_its_own_step():
    """An unpaid batch (#476) is worth 0 to the re-plan, but if the kept plan still sells it, its value comes off
    the headline in service.unpaid_off, with its own note: the re-plan doesn't take it off a second time."""
    calls, quoted, solve_with = _shifting_plan([{1}])

    def unpaid(values, caps=None):
        r = solve_with(values)
        for row in r["demand"]["rows"]:
            row.update(status="ok", unpaid=True)
        return r
    first = unpaid(dict(quoted))
    res = service.demand_replan(_Names(), unpaid, first, dict(quoted))
    assert len(calls) == 2 and calls[1][1] == 0.0          # the re-plan tried it without that product
    gel = next(x for x in res["sold"] if x["type_id"] == 1)
    assert gel["isk_per_day"] == 100_000                    # every mix sells it here: unpaid_off takes it off


def test_the_cut_starts_from_what_a_row_counts_not_from_the_solved_value():
    """A sold row may count less than the value it was solved with (a split between channels): the cut down to what
    the batch fetches starts from the row's own figure, so it is never taken twice, and never raises a row."""
    calls, quoted, solve_with = _shifting_plan([{1}])
    plan = solve_with(dict(quoted))
    gel = next(x for x in plan["sold"] if x["type_id"] == 1)
    gel["isk_per_day"] = 50_000                                   # counted at 500/unit, solved at 1,000
    plan["totals"]["isk_per_day"] = 60_000
    assert service._honest_isk(plan, dict(quoted)) == 60_000 - 100 * (500 - 400)
    gel["isk_per_day"] = 30_000                                   # already below what it fetches: no cut
    plan["totals"]["isk_per_day"] = 40_000
    assert service._honest_isk(plan, dict(quoted)) == 40_000


def test_a_split_valued_product_is_cut_from_what_it_counts_and_stays_profitable():
    """#476 counts a product a per-contract courier could carry at the solve's split value: 1.91M a unit here,
    though it was solved with 2.865M. Its home book really fetches 1.5M. The cut takes 0.41M a unit off what the row
    counts (about +24.4M/day left), not 1.365M off the solved value (about -525M/day), also when the re-solve fails."""
    units, solved, counted, fetched = 576.0, 2_865_000.0, 1_910_000.0, 1_500_000.0
    total = 260_578_743

    def plan(counted_values):
        res = {"sold": [{"type_id": 1, "item": "Fictional Gel", "units_per_day": units,
                         "isk_per_day": round(units * counted)}],
               "totals": {"isk_per_day": total, "isk_per_week": total * 7},
               "demand": {"rows": [{"type_id": 1, "item": "Fictional Gel", "status": "short", "side": "buy",
                                    "reason": "buyers at home can't take a full batch", "book_missing": False,
                                    "volume_share": None, "alternative": None,
                                    "immediate": {"filled": 1.0, "short": 0.0, "avg_net": fetched}}],
                          "replanned": [], "dropped": [], "cycle_days": 7.0},
               "selling": {"every_days": 7, "batches": []}, "channels": [], "warnings": [], "solve_seconds": 1.0,
               "colonies": [{"out_per_day": {"Fictional Gel": units}, "net_per_day": total, "value_per_day": total}]}
        if counted_values:
            res["counted_values"] = {1: counted}                     # what #476 adds; read or not, the same
        return res
    honest = total - units * (counted - fetched)
    assert honest == pytest.approx(24_418_743, abs=1)
    for counted_values in (False, True):
        assert service._honest_isk(plan(counted_values), {1: solved}) == pytest.approx(honest, abs=1)
        kept = service.demand_replan(_Names(), lambda v, caps=None: {"error": "re-solve failed"}, plan(counted_values), {1: solved})
        assert kept["totals"]["isk_per_day"] == pytest.approx(honest, abs=1) and kept["totals"]["isk_per_day"] > 0
        assert kept["colonies"][0]["net_per_day"] == pytest.approx(honest, abs=1)


def test_a_small_cut_is_counted_without_another_solve():
    """Gel fetches 1.5% less than quoted: that moves the plan's ISK/day by about 1.4%, under REPLAN_MATERIAL, so it
    is counted at what it fetches without solving again."""
    calls, quoted, solve_with = _shifting_plan([{1}], fetch=0.985)
    first = solve_with(dict(quoted))
    res = service.demand_replan(_Names(), solve_with, first, dict(quoted))
    assert len(calls) == 1 and res is first
    assert res["totals"]["isk_per_day"] == round(100 * 985.0 + 100 * 100.0)
    assert [r["item"] for r in res["demand"]["replanned"]] == ["Fictional Gel"]
    assert next(w for w in res["warnings"] if w["code"] == "replan")["text"].startswith("We priced Fictional Gel a bit lower")


def test_a_product_valued_down_earlier_counts_at_what_its_final_batch_fetches():
    """Gel was valued down at 400 on the first mix's batch. The kept mix ships a batch that fetches 398: 0.5% less,
    under REPLAN_MIN_DROP, but the plan counts what the batch it ships fetches, not an earlier batch's figure."""
    calls = []

    def solve_with(values, caps=None):
        fetch, water = ((0.4, 100.0), (0.398, 300.0))[min(len(calls), 1)]
        calls.append(dict(values))
        sold = [{"type_id": 1, "item": "Fictional Gel", "units_per_day": 100.0, "isk_per_day": round(100 * values[1])},
                {"type_id": 4, "item": "Fictional Water", "units_per_day": water, "isk_per_day": round(water * 100)}]
        row = {"type_id": 1, "item": "Fictional Gel", "status": "thin", "side": "buy", "reason": "Gel buyers are thin",
               "value": 1000.0, "alternative": None, "book_missing": False, "volume_share": None,
               "immediate": {"filled": 100 * fetch, "short": 100 * (1 - fetch), "avg_net": 1000.0}}
        return {"sold": sold, "totals": {"isk_per_day": sum(x["isk_per_day"] for x in sold), "isk_per_week": 0},
                "demand": {"rows": [row], "replanned": [], "dropped": [], "cycle_days": 7.0},
                "selling": {"every_days": 7, "batches": []}, "channels": [], "warnings": [], "solve_seconds": 1.0,
                "colonies": [{"out_per_day": {"Fictional Gel": 100.0}, "net_per_day": 40_000, "value_per_day": 40_000}]}
    base = {1: 1000.0, 4: 100.0}
    res = service.demand_replan(_Names(), solve_with, solve_with(base), base)
    assert len(calls) == 2 and calls[1][1] == pytest.approx(400.0)
    gel = next(x for x in res["sold"] if x["type_id"] == 1)
    assert gel["isk_per_day"] == 39_800 and res["totals"]["isk_per_day"] == 39_800 + 30_000
    assert res["demand"]["replanned"][0]["realistic"] == pytest.approx(398.0)
    assert res["colonies"][0]["net_per_day"] == 39_800                       # the colony row follows


def test_a_product_left_out_after_a_small_price_cut_says_it_no_longer_pays():
    """Buyers still pay 95% of the quote, and the re-solve leaves the product out: it no longer pays at that price
    (mining or buying its inputs earns more). The demand reason only explains a product nobody really buys."""
    first = {"demand": {"rows": [
        {"type_id": 1, "reason": "buyers in Jita 4-4 can't take a full batch"},
        {"type_id": 2, "reason": "buyers in Jita 4-4 can't take a full batch"}]}}
    again = {"sold": [{"type_id": 4}], "demand": {"replanned": [], "dropped": [], "cycle_days": 7.0}}
    service._describe_replan(_Names(), first, again, {1: 1000.0, 2: 1100.0}, {1: 950.0})
    assert again["demand"]["dropped"] == [{"type_id": 1, "item": "Fictional Gel",
                                           "reason": service.REPRICED_OUT_REASON}]
    assert service.replan_summary(again["demand"]) == (
        "We left out Fictional Gel: it no longer pays at what buyers really pay. Details under Market demand.")
    service._describe_replan(_Names(), first, again, {1: 1000.0, 2: 1100.0}, {1: 950.0, 2: 940.0})
    assert service.replan_summary(again["demand"]).startswith(
        "We left out Fictional Foam and Fictional Gel: they no longer pay at what buyers really pay.")
    service._describe_replan(_Names(), first, again, {1: 1000.0}, {1: 120.0})   # nobody really buys it
    assert again["demand"]["dropped"][0]["reason"] == "buyers in Jita 4-4 can't take a full batch"


def test_a_plan_without_flagged_products_solves_once():
    calls, quoted, solve_with = _shifting_plan([set()])
    first = solve_with(dict(quoted))
    assert service.demand_replan(_Names(), solve_with, first, dict(quoted)) is first and len(calls) == 1
    assert first["demand"]["replanned"] == [] and not first["warnings"]


def test_startup_warms_stale_trade_history_without_blocking(pi, monkeypatch):  # noqa: F811
    import asyncio
    from astracore.modules.pi.planner import prices
    from astracore.modules.pi.static_data import sde_loader
    fetched = []

    async def fake_refresh(esi, data):
        fetched.append(data)

    monkeypatch.setattr(service, "ESIClient", _NoNetwork)
    monkeypatch.setattr(prices, "refresh_history", fake_refresh)
    monkeypatch.setattr(sde_loader, "cached", lambda: pi)
    monkeypatch.setattr(prices, "history_stale", lambda: True)
    asyncio.run(_real_warm_history())
    assert fetched == [pi]
    monkeypatch.setattr(prices, "history_stale", lambda: False)
    asyncio.run(_real_warm_history())
    assert len(fetched) == 1                                 # fresh history: nothing to do


class _NoNetwork:
    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def test_slow_sell_orders_are_valued_at_what_sells_within_a_cycle(pi):  # noqa: F811
    s = Settings(use_buyback=False, use_local=False, use_amarr=False, use_sell_orders=True, ship_every_days=7)
    bk = books(jita_buy_depth=[[10000.0, 1_000_000]])
    d = assess(pi, s, bk, history(avg_volume=100), "Jita", {BIOCELLS: 1000}, local=False)
    row = d["rows"][0]
    assert row["status"] == "slow" and row["alternative"]["channel"] == "jita_buy"
    frac = 7 / ((row["horizon_days"][0] + row["horizon_days"][1]) / 2)          # ~10% sells within a cycle
    expected = frac * row["value"] + (1 - frac) * row["alternative"]["value"]
    real = demand.realistic_values(d, {BIOCELLS: row["value"]})
    assert real[BIOCELLS] == pytest.approx(expected, rel=1e-3)
    assert row["alternative"]["value"] < real[BIOCELLS] < row["value"]
    fast = assess(pi, s, bk, history(avg_volume=1e6), "Jita", {BIOCELLS: 1000}, local=False)
    assert demand.realistic_values(fast, {BIOCELLS: fast["rows"][0]["value"]}) == {}


def test_buyers_refill_over_the_cycle_and_lowball_orders_are_no_buyers(pi):  # noqa: F811
    """A weekly batch of 3,500 into a book of 500 sane units (and 30,000 lowball units at 11 ISK): the region trades
    5,000 a day, so a day's 500 units meet a refilled book each day and the batch earns about the top price. The
    lowball orders never count as buyers. Without trade history there's no basis for refills: the batch is short."""
    s = Settings(use_buyback=False, use_local=False, use_amarr=False, ship_every_days=7)
    tax = 1 - s.sales_tax_pct / 100
    bk = books(jita_buy_depth=[[10000.0, 300], [9900.0, 200], [11.11, 30_000], [1.0, 100_000]])
    sp = selling.sell_plan(pi, s, bk, "Jita", {BIOCELLS: 3500}, per_day=False, local=False)
    rows = selling.compare_table(pi, s, bk, "Jita", [BIOCELLS], False)
    d = demand.assess(pi, s, bk, history(avg_volume=5000), sp, rows, {BIOCELLS: 500})
    row = d["rows"][0]
    im = row["immediate"]
    assert row["status"] == "short" and im["filled"] == 500 and im["short"] == 3000   # 11 ISK isn't a buyer
    assert im["daily"]["short"] == 0
    assert im["daily"]["avg_net"] == pytest.approx((300 * 10000 + 200 * 9900) / 500 * tax, rel=1e-4)
    assert "trade about 5,000 a day" in row["advice"]
    assert demand.realistic_values(d, {BIOCELLS: 10000 * tax}) == {}         # within 1% of the quote
    blind = demand.assess(pi, s, bk, {}, sp, rows, {BIOCELLS: 500})
    assert "daily" not in blind["rows"][0]["immediate"]
    assert demand.realistic_values(blind, {BIOCELLS: 10000 * tax})[BIOCELLS] == pytest.approx(
        500 * im["daily"]["avg_net"] / 3500, rel=1e-3)                       # 3,000 unsold, no alternative


def test_output_far_above_daily_trades_is_only_partly_valued(pi):  # noqa: F811
    s = Settings(use_buyback=False, use_local=False, use_amarr=False)
    tax = 1 - s.sales_tax_pct / 100
    bk = books(jita_buy_depth=[[10000.0, 1_000_000]])
    d = assess(pi, s, bk, history(avg_volume=1000), "Jita", {BIOCELLS: 1000}, local=False)
    row = d["rows"][0]
    assert row["status"] == "thin" and row["volume_share"] == 1.0 and row["immediate"]["short"] == 0
    real = demand.realistic_values(d, {BIOCELLS: 10000 * tax})
    assert real[BIOCELLS] == pytest.approx(demand.BUY_VOLUME_CAPTURE * 10000 * tax, rel=1e-4)   # no alternative
    # #515: a share the check calls thin is never planned on in full: 33% of the day's trades counts only up to 25%.
    calm = assess(pi, s, bk, history(avg_volume=3000), "Jita", {BIOCELLS: 1000}, local=False)
    assert calm["rows"][0]["status"] == "thin"
    assert demand.realistic_values(calm, {BIOCELLS: 10000 * tax})[BIOCELLS] == pytest.approx(
        0.25 / (1000 / 3000) * 10000 * tax, rel=2e-3)   # the share is kept to 3 decimals
    fine = assess(pi, s, bk, history(avg_volume=5000), "Jita", {BIOCELLS: 1000}, local=False)   # 20%: no warning
    assert fine["rows"][0]["status"] == "ok" and demand.realistic_values(fine, {BIOCELLS: 10000 * tax}) == {}


def test_the_replan_counts_on_no_more_than_the_thin_market_share():
    assert demand.BUY_VOLUME_CAPTURE == demand.THIN_VOLUME_SHARE


def _reconciled(res):
    c = res["income_check"]
    assert c["paid"] == res["selling"]["net_per_day"] and c["plan"] == res["totals"]["isk_per_day"]
    assert c["paid"] == c["plan"] + c["customs"] + c["inputs"] - c["held"] + c["other"]


def test_result_reconciles_paid_out_with_the_plan_figure_whether_or_not_the_replan_is_kept(pi, monkeypatch):  # noqa: F811
    _counting(monkeypatch)
    _reconciled(service.run_plan(_ctx(pi, [[2000.0, 500]])))                         # re-plan kept
    _reconciled(service.run_plan(_ctx(pi, [[2000.0, 500], [1700.0, 10_000_000]])))   # re-plan not kept


def test_volume_caps_cap_what_buyers_take_instead_of_valuing_every_unit_lower(pi):  # noqa: F811
    """#515: 1,000 a day into a region trading 3,000 a day (33%): the re-plan caps the product at 25% of that (750 a
    day, no other buyer here) and keeps the units within the cap at what buyers pay."""
    s = Settings(use_buyback=False, use_local=False, use_amarr=False)
    tax = 1 - s.sales_tax_pct / 100
    d = assess(pi, s, books(jita_buy_depth=[[10000.0, 1_000_000]]), history(avg_volume=3000), "Jita",
               {BIOCELLS: 1000}, local=False)
    cap, alt = demand.volume_caps(d)[BIOCELLS]
    assert cap == pytest.approx(750, rel=2e-3) and alt == 0.0
    assert demand.realistic_values(d, {BIOCELLS: 10000 * tax}, capped=True) == {}
    fine = assess(pi, s, books(jita_buy_depth=[[10000.0, 1_000_000]]), history(avg_volume=5000), "Jita",
                  {BIOCELLS: 1000}, local=False)
    assert demand.volume_caps(fine) == {}
