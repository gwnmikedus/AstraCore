"""Coalition markets as courier destinations (#272): which destinations count, what public ESI shows of their
buyers, how a sale there is valued and shipped, and docking access. Offline: synthetic books and orders."""
from __future__ import annotations

import asyncio

import pytest

from astracore import config, db
from astracore.modules.pi.planner import demand, prices, selling
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import carrier, destinations
from test_core import browser  # noqa: F401 - app client fixture
from test_planner import pi  # noqa: F401 - shared SDE fixture

BIOFUELS = 2396
BIOCELLS = 2329      # a P2: worth shipping (a P1 batch is mostly courier fee and is held)
UALX = destinations.Market("ualx3", "UALX-3", 30004807, "Tenerifis", 10000061)
COURIER_ONLY = dict(use_buyback=False, use_local=False, use_amarr=False)
STRUCTURE = 1_000_000_000_001     # fictional structure id


@pytest.fixture(autouse=True)
def humpback_fallback(monkeypatch):
    monkeypatch.setattr(config, "COURIERS", [])
    monkeypatch.setattr(config, "HOME_REGIONS", [])
    for p in carrier.PROVIDERS:
        db.kv_set(p.routes_key, None)
    for key in (destinations.STRUCTURES_KEY, destinations.ACCESS_KEY, destinations.SYSTEMS_KEY):
        db.kv_set(key, None)
    destinations._resolved_cache["at"] = 0.0


def book(**extra):
    return {BIOFUELS: {"jita_buy": 800.0, "jita_sell": 850.0, "amarr_buy": 790.0, **extra}}


# --- which destinations are coalition markets --------------------------------------------------------
def test_destinations_are_the_routes_that_end_neither_at_a_hub_nor_at_a_pickup():
    markets = destinations.coalition_markets()
    assert [m.system for m in markets] == ["HY-RWO", "UALX-3", "C-J6MT", "N-HK93"]
    assert markets[1] == UALX and markets[1].label == "UALX-3"
    assert destinations.channel_market("ualx3_buy") == UALX
    assert destinations.channel_market("jita_buy") is None and destinations.channel_market("local_buy") is None
    assert destinations.unresolved() == []


def test_another_providers_destinations_work_the_same_way_and_home_regions_are_left_out(monkeypatch):
    routes = [{"origin": "PICKUP", "dest": carrier.JITA, "min_fee": 1, "per_m3": 1, "collateral_pct": 0,
               "max_m3": 1, "frequency": "", "provider": "humpback"},
              {"origin": "PICKUP", "dest": "C-J6MT", "min_fee": 1, "per_m3": 1, "collateral_pct": 0,
               "max_m3": 1, "frequency": "", "provider": "humpback"},
              {"origin": "PICKUP", "dest": "Fictional market", "min_fee": 1, "per_m3": 1, "collateral_pct": 0,
               "max_m3": 1, "frequency": "", "provider": "humpback"}]
    assert [m.system for m in destinations.coalition_markets(routes)] == ["C-J6MT"]
    assert destinations.unresolved(routes) == ["Fictional market"]      # looked up through ESI, not priced yet
    db.kv_set(destinations.SYSTEMS_KEY, {"Fictional market": [30000001, "Fictional region", 10000999]})
    destinations._resolved_cache["at"] = 0.0
    assert [m.key for m in destinations.coalition_markets(routes)] == ["cj6mt", "fictionalmarket"]
    monkeypatch.setattr(config, "HOME_REGIONS", ["Insmother"])          # C-J6MT is home market now
    assert [m.system for m in destinations.coalition_markets(routes)] == ["Fictional market"]


def test_keys_never_shadow_an_existing_market():
    assert destinations.key_for("Jita") == "mjita" and destinations.key_for("HY-RWO") == "hyrwo"


# --- what public ESI shows of a coalition market -------------------------------------------------------
def order(price, units, rng, system=UALX.system_id, location=STRUCTURE, type_id=BIOFUELS, min_volume=1):
    return {"type_id": type_id, "price": price, "volume_remain": units, "range": rng, "system_id": system,
            "location_id": location, "is_buy_order": True, "min_volume": min_volume}


def test_only_buy_orders_a_delivery_to_the_system_can_fill_are_counted(monkeypatch):
    rows = [order(700.0, 100, "solarsystem"), order(690.0, 50, "5"),
            order(720.0, 999, "station", location=60000001),              # its own station only
            order(710.0, 40, "region", system=30000001, location=60000002),  # anywhere in the region
            order(730.0, 30, "3", system=30000001, location=60000002),       # jumps from elsewhere: left out
            order(999.0, 10, "region", type_id=34)]                          # another item
    stored = {}
    monkeypatch.setattr(prices.db, "kv_get", lambda k: stored.get(k))
    monkeypatch.setattr(prices.db, "kv_set", lambda k, v: stored.__setitem__(k, v))
    monkeypatch.setattr(destinations, "coalition_markets", lambda routes=None: [UALX])

    async def buy_orders(esi, region_id):
        return rows if region_id == UALX.region_id else None
    monkeypatch.setattr(prices.public, "region_buy_orders", buy_orders)
    books = {BIOFUELS: {}}
    assert asyncio.run(prices.coalition_books(None, [BIOFUELS], books, {})) == 0
    b = books[BIOFUELS]
    assert b["ualx3_buy"] == 710.0 and b["ualx3_buy_depth"] == [[710.0, 40], [700.0, 100], [690.0, 50]]
    assert prices.loaded(b, "ualx3")
    found = stored[destinations.STRUCTURES_KEY]["ualx3"]
    assert (found["structure_id"], found["orders"], found["system"]) == (STRUCTURE, 3, "UALX-3")


def test_a_region_esi_did_not_answer_keeps_its_last_book(monkeypatch):
    monkeypatch.setattr(destinations, "coalition_markets", lambda routes=None: [UALX])

    async def no_answer(esi, region_id):
        return None
    monkeypatch.setattr(prices.public, "region_buy_orders", no_answer)
    old = {BIOFUELS: {"ualx3_buy": 650.0, "ualx3_buy_depth": [[650.0, 5]], "jita_buy": 1.0}}
    books = {BIOFUELS: {}}
    assert asyncio.run(prices.coalition_books(None, [BIOFUELS], books, old)) == 1
    assert books[BIOFUELS] == {"ualx3_buy": 650.0, "ualx3_buy_depth": [[650.0, 5]]}


# --- valuing and shipping a sale there ---------------------------------------------------------------
def test_coalition_sale_is_valued_after_tax_and_the_couriers_variable_fee(pi):  # noqa: F811
    s = Settings(**COURIER_ONLY)
    ch = selling.channel_values(pi, s, book(ualx3_buy=1000.0), BIOFUELS, "O4T-Z5")
    r = carrier.route("O4T-Z5", "UALX-3")
    assert r["per_m3"] == 750 and r["collateral_pct"] == 0
    assert ch["ualx3_buy"] == pytest.approx(1000.0 * (1 - s.sales_tax_pct / 100) - 750 * pi.volume(BIOFUELS))
    assert "hyrwo_buy" not in ch                                             # no visible buyers there
    assert selling.label("ualx3_buy") == "Courier → UALX-3, sell to buy orders"


@pytest.mark.parametrize("off", [dict(use_coalition=False), dict(use_self_haul=True),
                                 dict(use_jita=False, use_amarr=False)])
def test_coalition_markets_only_go_with_a_courier_and_the_setting(pi, off):  # noqa: F811
    ch = selling.channel_values(pi, Settings(**{**COURIER_ONLY, **off}), book(ualx3_buy=1000.0), BIOFUELS, "O4T-Z5")
    assert "ualx3_buy" not in ch


def test_a_weekly_hub_route_is_not_labelled_three_days(pi):  # noqa: F811
    """#543: Humpback runs O4T-Z5 → Amarr weekly, so an Amarr batch doesn't arrive in "~3 days"; Jita is daily."""
    s = Settings(use_buyback=False, use_local=False, use_jita=False, use_coalition=False)
    plan = selling.sell_plan(pi, s, {BIOCELLS: {"amarr_buy": 10000.0}}, "O4T-Z5", {BIOCELLS: 10_000})
    (b,) = plan["batches"]
    assert b["channel"] == "amarr_buy" and b["speed"] == "weekly courier"
    s = Settings(use_buyback=False, use_local=False, use_amarr=False, use_coalition=False)
    (b,) = selling.sell_plan(pi, s, {BIOCELLS: {"jita_buy": 10000.0}}, "O4T-Z5", {BIOCELLS: 10_000})["batches"]
    assert b["channel"] == "jita_buy" and b["speed"] == "~3 days"
    assert selling.route_speed("amarr_sell", {"frequency": "Weekly"}) == "weekly courier + listing"
    assert selling.route_speed("amarr_buy", {"frequency": ""}) is None


def test_sell_plan_ships_to_the_coalition_market_with_its_own_contract(pi):  # noqa: F811
    s = Settings(**COURIER_ONLY)
    books = {BIOCELLS: {"jita_buy": 10000.0, "amarr_buy": 9500.0, "ualx3_buy": 12000.0}}
    plan = selling.sell_plan(pi, s, books, "O4T-Z5", {BIOCELLS: 10_000}, market_access={"ualx3": "unknown"})
    b = plan["batches"][0]
    assert b["channel"] == "ualx3_buy" and b["label"] == "Courier → UALX-3, sell to buy orders" and not b.get("hold")
    assert b["speed"] == "weekly courier" and b["market"]["region"] == "Tenerifis"
    c = b["contract"]
    assert c["to"] == "UALX-3" and c["from"] == "O4T-Z5" and c["assign_to"] == "Humpback Whale Logistic"
    assert c["reward"] == round(s.ship_every_days * 10_000 * pi.volume(BIOCELLS) * 750)   # no collateral fee here
    assert "Docking access at the UALX-3 market isn't confirmed" in b["note"]
    ok = selling.sell_plan(pi, s, books, "O4T-Z5", {BIOCELLS: 10_000}, market_access={"ualx3": "ok"})
    assert "note" not in ok["batches"][0] and ok["batches"][0]["market"]["access"] == "ok"
    assert selling.courier_channel("ualx3_buy") and not selling.courier_channel("local_buy")


def test_demand_check_reads_the_coalition_markets_own_buyers(pi):  # noqa: F811
    s = Settings(**COURIER_ONLY)
    books = {BIOCELLS: {"jita_buy": 10000.0, "ualx3_buy": 12000.0, "ualx3_buy_depth": [[12000.0, 100]]}}
    plan = selling.sell_plan(pi, s, books, "O4T-Z5", {BIOCELLS: 10_000})
    rows = selling.compare_table(pi, s, books, "O4T-Z5", [BIOCELLS])
    d = demand.assess(pi, s, books, {}, plan, rows, {BIOCELLS: 10_000})
    row = d["rows"][0]
    assert demand.market_of("ualx3_buy") == "ualx3" and row["market_label"] == "UALX-3 market"
    assert row["status"] == "short" and row["immediate"]["filled"] == 100


# --- docking access ------------------------------------------------------------------------------------
def test_docking_access_is_unknown_until_asked_and_left_out_only_when_every_character_is_refused():
    chars = [{"character_id": 1}, {"character_id": 2}]
    assert destinations.access(chars)["ualx3"] == "unknown"                  # structure not known yet
    destinations.record_structures({"ualx3": {"structure_id": STRUCTURE, "orders": 3}})
    assert destinations.structure_ids() == [STRUCTURE]
    assert destinations.access(chars)["ualx3"] == "unknown"                  # nobody asked yet
    destinations.record_access(1, {STRUCTURE: "denied"})
    assert destinations.access(chars)["ualx3"] == "unknown"                  # character 2 may still dock
    destinations.record_access(2, {STRUCTURE: "denied"})
    status = destinations.access(chars)
    assert status["ualx3"] == "denied"
    books = book(ualx3_buy=1.0, ualx3_buy_depth=[[1.0, 1]], hyrwo_buy=2.0)
    assert destinations.without_denied(books, status)[BIOFUELS] == book(hyrwo_buy=2.0)[BIOFUELS]
    destinations.record_access(2, {STRUCTURE: "unresolved"})                  # no answer doesn't undo a refusal
    assert destinations.access(chars)["ualx3"] == "denied"
    destinations.record_access(2, {STRUCTURE: "ok"})
    assert destinations.access(chars)["ualx3"] == "ok"
    destinations.forget_character(2)                                          # a removed character's answers go
    assert destinations.access(chars)["ualx3"] == "unknown" and destinations.access(chars[:1])["ualx3"] == "denied"


# --- the reference page ---------------------------------------------------------------------------------
def test_couriers_page_lists_coalition_markets_with_visible_buyers(browser):  # noqa: F811
    destinations.record_structures({"ualx3": {"structure_id": STRUCTURE, "orders": 789},
                                    "nhk93": {"structure_id": None, "orders": 0}})
    page = browser().get("/couriers").text
    assert "Coalition markets" in page and "Tenerifis" in page and "789" in page
    assert "None visible" in page and "Not read yet" in page and "Sign in to check" in page
    assert "so plans don’t buy there" in page


# --- with the courier fee model: own courier rates and jump-priced routes ------------------------------
@pytest.fixture
def own_courier():
    yield lambda **kw: carrier.use_own([{"id": "t1", "name": "Fictional hauler", "pickup": "O4T-Z5", "dest": "UALX-3",
                                         "region": "", "min_fee": 1_000_000, "per_m3": 0, "collateral_pct": 0,
                                         "max_m3": 100_000, **kw}])
    carrier.use_own([])


def test_a_pilots_own_cheaper_courier_prices_the_coalition_market_and_its_contract(pi, own_courier):  # noqa: F811
    own_courier(per_m3=300, per_jump=100_000, jumps=10)
    s = Settings(**COURIER_ONLY)
    books = {BIOCELLS: {"jita_buy": 10000.0, "ualx3_buy": 12000.0}}
    r = carrier.route("O4T-Z5", "UALX-3")
    assert r["provider"] == "own-t1"                                          # cheaper than Humpback's 750/m³
    ch = selling.channel_values(pi, s, books, BIOCELLS, "O4T-Z5")
    assert ch["ualx3_buy"] == pytest.approx(12000.0 * (1 - s.sales_tax_pct / 100)
                                            - carrier.courier_variable_per_unit(r, pi.volume(BIOCELLS), 10000.0))
    plan = selling.sell_plan(pi, s, books, "O4T-Z5", {BIOCELLS: 10_000})
    c = plan["batches"][0]["contract"]
    m3, value = 7 * 10_000 * pi.volume(BIOCELLS), 7 * 10_000 * 10000.0
    assert c["assign_to"] == "Fictional hauler" and c["to"] == "UALX-3"
    assert c["reward"] == round(carrier.shipment_fee(r, m3, value)) == round(m3 * 300 + 1_000_000)
    # the shared order books never follow one pilot's own couriers
    assert all(x["provider"] != "own-t1" for x in destinations.shared_routes())


def test_an_own_couriers_new_destination_is_not_priced_from_shared_books(own_courier):
    own_courier(dest="Fictional market", per_m3=100)
    assert "Fictional market" in destinations.unresolved()                    # this pilot's request
    assert "Fictional market" not in destinations.unresolved(destinations.shared_routes())


def test_courier_capacity_check_counts_the_coalition_leg(pi):  # noqa: F811
    from astracore.modules.pi.planner import haul
    s = Settings(**COURIER_ONLY)
    books = {BIOCELLS: {"jita_buy": 10000.0, "ualx3_buy": 12000.0}}
    plan = selling.sell_plan(pi, s, books, "O4T-Z5", {BIOCELLS: 40_000})
    legs = haul.courier({"selling": plan}, s)["legs"]
    leg = next(x for x in legs if x["to"] == "UALX-3")
    assert leg["direction"] == "out" and leg["max_m3"] == 160_000
    assert leg["contracts"] == -(-leg["m3"] // 160_000) and leg["contracts"] >= 2
