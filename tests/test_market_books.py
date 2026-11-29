"""Order books that didn't load (old cache shape, ESI errors) must never read as "no buyers", and the
re-plan around thin markets must describe the plan it kept. Offline: fake books and a fake ESI."""
from __future__ import annotations

import asyncio
import time

import pytest

from astracore.modules.pi import service
from astracore.modules.pi.planner import demand, prices
from astracore.modules.pi.settings import Settings
from test_demand import BIOCELLS, assess, books, history
from test_planner import pi  # noqa: F401 - shared SDE fixture

JITA_ONLY = dict(use_buyback=False, use_local=False, use_amarr=False)


# --- demand check ----------------------------------------------------------------------
def test_missing_order_book_is_unknown_not_short(pi):  # noqa: F811
    s = Settings(**JITA_ONLY)
    d = assess(pi, s, books(), history(), "Jita", {BIOCELLS: 1000}, local=False)   # best price, no depth
    row = d["rows"][0]
    assert row["status"] == "unknown" and row["book_missing"] and row["immediate"] is None
    assert "Order book not loaded" in row["advice"] and "no visible" not in row["advice"]
    assert not d["warnings"] and d["books_missing"] == ["Biocells"]
    # the planner keeps the quoted value: a missing book is no evidence of thin demand
    assert demand.realistic_values(d, {BIOCELLS: row["value"]}) == {}


def test_only_minimum_volume_buy_orders_are_named_as_such(pi):  # noqa: F811
    s = Settings(**JITA_ONLY)
    d = assess(pi, s, books(jita_buy_depth=[]), history(), "Jita", {BIOCELLS: 1000}, local=False)
    row = d["rows"][0]
    assert row["status"] == "short" and row["min_volume_only"] and not row["book_missing"]
    assert "minimum volume" in row["advice"] and row["reason"] == "Jita 4-4 only has minimum-volume buy orders"


def test_loaded_book_is_not_reported_missing(pi):  # noqa: F811
    s = Settings(**JITA_ONLY)
    d = assess(pi, s, books(jita_buy_depth=[[10000.0, 1_000_000]]), history(), "Jita", {BIOCELLS: 1000},
               local=False)
    assert d["rows"][0]["status"] == "ok" and d["books_missing"] == []


# --- price cache -----------------------------------------------------------------------
class _PI:
    items = [BIOCELLS]

    @staticmethod
    def tier(t):
        return 1


@pytest.fixture
def kv(monkeypatch):
    store = {}
    monkeypatch.setattr(prices.db, "kv_get", lambda k: store.get(k))
    monkeypatch.setattr(prices.db, "kv_set", lambda k, v: store.__setitem__(k, v))

    async def no_names(esi, locs):
        return None
    monkeypatch.setattr(prices, "name_locations", no_names)
    return store


def _orders(monkeypatch, answer):
    async def region_orders(esi, region_id, type_id, force=False):
        return answer(region_id, type_id)

    async def region_buy_orders(esi, region_id):   # coalition markets: every buy order of a region at once
        return answer(region_id, None)
    monkeypatch.setattr(prices.public, "region_orders", region_orders)
    monkeypatch.setattr(prices.public, "region_buy_orders", region_buy_orders)


def test_cache_key_is_versioned_past_books_without_depth():
    assert prices.BOOKS_KEY != "price_books_v1"


def test_failed_fetch_keeps_the_last_good_book_or_leaves_it_out(kv, monkeypatch):
    jita = prices.markets()["jita"][0]
    good = {"jita_buy": 9.0, "jita_sell": 10.0, "jita_buy_depth": [[9.0, 50]], "jita_sell_depth": [[10.0, 5]]}
    kv[prices.BOOKS_KEY] = {"at": time.time() - 99_999, "books": {str(BIOCELLS): good}}
    # Jita fails, the other markets answer with an empty book
    _orders(monkeypatch, lambda region, t: None if region == jita[0] else [])
    books = asyncio.run(prices.refresh(None, _PI))
    b = books[BIOCELLS]
    assert b["jita_buy_depth"] == [[9.0, 50]] and b["jita_buy"] == 9.0      # last good copy, not "empty"
    assert prices.loaded(b, "amarr") and b["amarr_buy_depth"] == []          # really empty: loaded
    assert kv[prices.BOOKS_KEY]["failed"] > 0
    # an incomplete fetch is retried soon instead of being trusted for hours
    kv[prices.BOOKS_KEY]["at"] = time.time() - prices.INCOMPLETE_MAX_AGE - 1
    assert prices.stale()

    # no earlier copy: the failed market is left out and the demand check calls it "not loaded"
    kv.clear()
    books = asyncio.run(prices.refresh(None, _PI))
    assert not prices.loaded(books[BIOCELLS], "jita") and "jita_buy" not in books[BIOCELLS]


def test_total_failure_never_replaces_books_with_an_empty_market(kv, monkeypatch):
    old = {"at": 1.0, "books": {str(BIOCELLS): {"jita_buy": 9.0, "jita_buy_depth": [[9.0, 50]]}}}
    kv[prices.BOOKS_KEY] = dict(old)
    _orders(monkeypatch, lambda region, t: None)
    books = asyncio.run(prices.refresh(None, _PI))
    assert books[BIOCELLS]["jita_buy_depth"] == [[9.0, 50]]
    assert kv[prices.BOOKS_KEY] == old and prices.stale()                    # untouched, retried next plan


def test_fresh_complete_books_are_not_stale(kv, monkeypatch):
    _orders(monkeypatch, lambda region, t: [])
    asyncio.run(prices.refresh(None, _PI))
    assert kv[prices.BOOKS_KEY]["failed"] == 0 and not prices.stale()


# --- re-plan message and batch values ---------------------------------------------------
def test_replan_lists_kept_and_dropped_products_separately(pi):  # noqa: F811
    biofuels, bacteria = 2396, 2393
    first = {"demand": {"rows": [
        {"type_id": biofuels, "reason": "buyers in Jita 4-4 can't take a full batch"},
        {"type_id": bacteria, "reason": "a full batch pushes the Jita 4-4 price down too far"}]}}
    again = {"sold": [{"type_id": bacteria}], "demand": {"replanned": [], "dropped": []}}
    service._describe_replan(pi, first, again, {biofuels: 2000.0, bacteria: 800.0},
                             {biofuels: 0.0, bacteria: 700.0})
    d = again["demand"]
    assert [r["item"] for r in d["replanned"]] == [pi.name(bacteria)] and d["replanned"][0]["realistic"] == 700.0
    assert d["dropped"] == [{"type_id": biofuels, "item": "Biofuels",
                             "reason": "buyers in Jita 4-4 can't take a full batch"}]
    # different reasons: each product says its own; 700 of 800 is 12.5% lower, so not "a bit"
    kept = pi.name(bacteria)
    assert service.replan_summary(d) == (
        f"We left out Biofuels and priced {kept} lower (Biofuels: buyers in Jita 4-4 can't take a full batch; "
        f"{kept}: a full batch pushes the Jita 4-4 price down too far). Details under Market demand.")


def test_replan_says_what_changed_and_why_without_figures_for_a_plan_never_shown():
    """#467: "This mix earns about 1.02B ISK a week more" on a 288M-a-week plan was the gap to the first mix the
    solver tried, which the pilot never sees. The line now names what changed and why, with no ISK figures."""
    slow = "sell orders would take longer than your shipping cycle"
    d = {"cycle_days": 7.0,
         "dropped": [{"type_id": 1, "item": "Biotech Research Reports", "reason": slow}],
         "replanned": [{"type_id": 2, "item": "Hermetic Membranes", "quoted": 96381.62, "realistic": 94806.24,
                        "reason": slow}]}
    msg = service.replan_summary(d)
    assert msg == ("We left out Biotech Research Reports and priced Hermetic Membranes a bit lower: at full price "
                   "they wouldn't sell within your 7-day shipping cycle. Details under Market demand.")
    assert "ISK" not in msg and "more" not in msg
    one = service.replan_summary({"cycle_days": 3.5, "dropped": [], "replanned": [
        {"item": "Coolant", "quoted": 100.0, "realistic": 50.0, "reason": slow}]})
    assert one == ("We priced Coolant lower: at full price it wouldn't sell within your 3.5-day shipping cycle. "
                   "Details under Market demand.")
    # a product without a recorded reason still says what changed
    assert service.replan_summary({"dropped": [{"item": "Water", "reason": ""}], "replanned": []}) == (
        "We left out Water. Details under Market demand.")


def test_the_slow_sell_order_reason_is_the_one_demand_check_writes():
    import inspect
    from astracore.modules.pi.planner import demand
    assert f'"{service.SLOW_SELL_REASON}"' in inspect.getsource(demand.assess)


def test_sell_plan_counts_replanned_products_at_their_real_value():
    sp = {"every_days": 2, "batches": [
        {"channel": "jita_buy", "items": {"Bacteria": 100.0, "Water": 50.0}, "net": 100_000},
        {"channel": "jita_buy", "items": {"Bacteria": 10.0}, "net": 9_000, "hold": True}]}
    channels = [{"type_id": 1, "item": "Bacteria", "channels": {"jita_buy": 900.0}},
                {"type_id": 2, "item": "Water", "channels": {"jita_buy": 200.0}}]
    service.count_realistic(sp, channels, {1: 600.0})
    first = sp["batches"][0]
    assert first["quoted_net"] == 100_000 and first["net"] == 100_000 - 100 * 300
    assert sp["net_per_cycle"] == 70_000 and sp["net_per_day"] == 35_000     # held batch not counted


def test_home_market_merges_every_home_region_and_one_failure_makes_it_unknown(kv, monkeypatch):
    from astracore import config
    monkeypatch.setattr(config, "HOME_REGIONS", ["Paragon Soul", "Esoteria"])
    assert prices.markets()["home"] == [(10000059, 0), (10000039, 0)]
    order = {"price": 0.0, "volume_remain": 10, "location_id": 1, "system_id": 1}
    _orders(monkeypatch, lambda region, t: (
        [{**order, "price": 8.0, "is_buy_order": True}] if region == 10000059 else
        [{**order, "price": 9.0, "is_buy_order": True}, {**order, "price": 12.0, "is_buy_order": False}]
        if region == 10000039 else []))
    b = asyncio.run(prices.refresh(None, _PI))[BIOCELLS]
    assert b["home_buy"] == 9.0 and b["home_sell"] == 12.0          # best of both regions
    assert b["home_buy_depth"] == [[9.0, 10], [8.0, 10]]
    assert kv[prices.BOOKS_KEY]["home"] == [10000059, 10000039]
    kv[prices.BOOKS_KEY]["at"] = time.time()
    assert not prices.stale()
    monkeypatch.setattr(config, "HOME_REGIONS", ["Delve"])        # the alliance moved: refetch
    assert prices.stale()

    kv.clear()
    monkeypatch.setattr(config, "HOME_REGIONS", ["Paragon Soul", "Esoteria"])
    _orders(monkeypatch, lambda region, t: None if region == 10000039 else [])
    b = asyncio.run(prices.refresh(None, _PI))[BIOCELLS]
    assert not prices.loaded(b, "home") and prices.loaded(b, "jita")


def test_history_days_count_dates_not_rows_across_regions():
    from datetime import date
    today = date(2026, 11, 27)
    rows = [{"date": "2026-11-20", "volume": 5, "average": 10.0}, {"date": "2026-11-20", "volume": 7, "average": 11.0}]
    h = prices.summarise_history(rows, today)
    assert h["days"] == 1 and h["avg_volume"] == pytest.approx(12 / prices.HISTORY_DAYS)
