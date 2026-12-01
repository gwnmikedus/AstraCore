"""Public couriers priced by route or by jumps, volume and collateral tiers (#429): Red Frog, Black Frog, PushX.

Offline: calculator answers are saved synthetic fixtures (tests/fixtures/couriers) served by a mock transport;
system names are fictional.
"""
import asyncio
import time
from pathlib import Path

import httpx
import pytest

from astracore import config, db
from astracore.modules.pi.planner import selling
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import carrier
from conftest import REAL_REFRESH_QUOTES
from test_core import browser  # noqa: F401

FIXTURES = Path(__file__).parent / "fixtures" / "couriers"
BN, M = 1e9, 1e6
HIGHSEC, NULL = "Fictional Highsec", "Fictional Null"


def fixture(name):
    return (FIXTURES / name).read_text()


@pytest.fixture(autouse=True)
def default_couriers(monkeypatch):
    monkeypatch.setattr(config, "COURIERS", [])
    for p in carrier.PROVIDERS:
        db.kv_set(p.routes_key, {})
        db.kv_set(p.quotes_key, {})
    carrier.use_own([])
    yield
    for p in carrier.PROVIDERS:
        db.kv_set(p.quotes_key, {})


def refresh(origins, handler, monkeypatch):
    monkeypatch.setattr(carrier, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)))
    loop = asyncio.new_event_loop()     # not asyncio.run: on Python 3.9 that leaves no default loop for later tests
    try:
        return loop.run_until_complete(REAL_REFRESH_QUOTES(origins))
    finally:
        loop.close()


def answers(seen, **by_service):
    """A mock calculator: `by_service` maps redfrog / blackfrog / pushx to a fixture name (or an HTTP status)."""
    def handler(request):
        seen.append(str(request.url))
        service = ("pushx" if "pushx" in request.url.host else
                   "blackfrog" if "/black/" in request.url.path else "redfrog")
        answer = by_service[service]
        if isinstance(answer, int):
            return httpx.Response(answer)
        return httpx.Response(200, text=fixture(answer))
    return handler


# --- the fee model ------------------------------------------------------------------------------------------
def test_tiered_prices_follow_each_services_published_steps():
    tama = carrier.black_frog_route("Tama", carrier.JITA, 250 * M)
    # Black Frog's answers on 29 November 2026 for one route at rising collateral
    assert [carrier.courier_fee(tama, 1000, c * BN) / M for c in (1, 2, 5, 7.5, 10, 15, 25, 40)] == \
        [250, 275, 350, 400, 450, 550, 750, 1050]
    amarr = carrier.pushx_route(carrier.AMARR, carrier.JITA, warps=35)
    assert carrier.courier_fee(amarr, 200_000, 2 * BN) == 175 * M          # freighter, 2.5M a warp, ×2
    assert carrier.courier_fee(amarr, 1000, 2.2 * BN) == 131.25 * M        # small ship, ×2.5
    assert carrier.courier_fee(amarr, 1000, 7 * BN) == 302.5 * M           # ×5 + 20M per bn above 5 bn
    dodixie = carrier.pushx_route("Dodixie", carrier.JITA, warps=16)
    assert carrier.courier_fee(dodixie, 100_000, BN) == 36 * M             # 2.25M a warp up to 30 warps
    assert carrier.courier_fee(carrier.pushx_route("Perimeter", carrier.JITA, warps=2), 100, BN) == 4.5 * M
    jf = carrier.pushx_route("Amamake", carrier.JITA, cynos=2)
    assert carrier.courier_fee(jf, 1000, 12 * BN) == 550 * M               # 200M + 2 cynos + the 15 bn step


def test_a_shipment_is_split_where_a_contract_limit_says_so():
    red = carrier.red_frog_route(HIGHSEC, carrier.JITA, 25 * M, 10)
    assert carrier.contracts_needed(red, 100_000, 4 * BN) == 3            # 1.5 bn collateral per contract
    assert carrier.shipment_fee(red, 100_000, 4 * BN) == 75 * M
    assert carrier.contracts_needed(red, 900_000, BN) == 2                # 845,000 m³ per contract
    black = carrier.black_frog_route(NULL, carrier.JITA, 600 * M)
    assert carrier.shipment_fee(black, 400_000, 2 * BN) == 2 * 600 * M    # two contracts of 1 bn each
    # A route priced per m³ costs the same split or not, until a contract's share falls under the minimum fee:
    # each contract pays at least that (#546).
    per_m3 = {"min_fee": 5 * M, "per_m3": 1250, "collateral_pct": 1, "max_m3": 60_000}
    assert carrier.shipment_fee(per_m3, 130_000, BN) == pytest.approx(carrier.courier_fee(per_m3, 130_000, BN))
    cheap = {"min_fee": 5 * M, "per_m3": 50, "collateral_pct": 0, "max_m3": 60_000}
    assert carrier.contracts_needed(cheap, 61_000, 0) == 2
    assert carrier.shipment_fee(cheap, 61_000, 0) == 2 * 5 * M          # not one 5M minimum for both


def test_valuing_products_spreads_a_flat_contract_price_over_a_full_contract():
    red = carrier.red_frog_route(HIGHSEC, carrier.JITA, 25 * M, 10)
    # cheap bulky goods fill 845,000 m³; valuable ones hit 1.5 bn collateral first
    assert carrier.courier_variable_per_unit(red, 1.0, 100.0) == pytest.approx(25 * M / 845_000)
    assert carrier.courier_variable_per_unit(red, 1.0, 1 * M) == pytest.approx(25 * M / 1500)


# --- reading the calculators --------------------------------------------------------------------------------
def test_parsers_read_saved_answers_and_refusals():
    red = carrier.parse_red_frog(fixture("redfrog_quote.json"))
    assert (red["origin"], red["dest"], red["min_fee"], red["jumps"], red["max_m3"], red["max_collateral"]) == \
        (HIGHSEC, carrier.JITA, 25 * M, 10, 845_000, 1.5 * BN)
    black = carrier.parse_black_frog(fixture("blackfrog_quote.json"))
    assert black["origin"] == NULL and black["tiers"][0]["flat"] == 600 * M and black["max_collateral"] == 50 * BN
    hs = carrier.parse_pushx(fixture("pushx_highsec.json"))
    assert carrier.courier_fee(hs, 10_000, BN) == 16.5 * M                 # the answer's own price
    jf = carrier.parse_pushx(fixture("pushx_jf.json"))
    assert carrier.courier_fee(jf, 10_000, BN) == 500 * M
    for parse, name in ((carrier.parse_red_frog, "redfrog_refused.json"), (carrier.parse_black_frog, "blackfrog_blacklisted.json"),
                        (carrier.parse_pushx, "pushx_refused.json")):
        assert parse(fixture(name)) is None
    assert carrier.parse_pushx("<html>") is None and carrier.parse_red_frog("") is None


def test_quotes_are_asked_at_most_once_a_day_and_kept_both_ways(monkeypatch):
    seen = []
    handler = answers(seen, redfrog="redfrog_quote.json", blackfrog="blackfrog_blacklisted.json", pushx="pushx_highsec.json")
    assert refresh([HIGHSEC], handler, monkeypatch) == 6             # 3 couriers × Jita and Amarr
    assert all("apiClient=AstraCore" in u for u in seen if "pushx" in u)
    assert any("origin=Fictional+Highsec&destination=Jita" in u for u in seen)
    r = carrier.route(HIGHSEC, carrier.JITA)
    assert r["provider"] == "pushx" and carrier.route_provider(r).name == "PushX"     # 16.5M beats 25M
    assert carrier.route(carrier.JITA, HIGHSEC)["provider"] == "pushx"              # the way back, for inputs
    assert carrier.quoted_from(HIGHSEC) and HIGHSEC not in carrier.courier_origins()
    assert selling.courier_origin(HIGHSEC, None) == (HIGHSEC, 0)                     # picks up at the drop-off
    seen.clear()
    assert refresh([HIGHSEC], handler, monkeypatch) == 0 and seen == []             # asked today already
    # A day later the calculator is down: what it said before stays.
    for p in (carrier.RED_FROG, carrier.PUSHX):
        stored = db.kv_get(p.quotes_key)
        for q in stored["routes"].values():
            q["at"] = time.time() - 2 * carrier.QUOTE_EVERY
        db.kv_set(p.quotes_key, stored)
    refresh([HIGHSEC], answers(seen, redfrog=503, blackfrog=503, pushx=503), monkeypatch)
    assert carrier.route(HIGHSEC, carrier.JITA)["provider"] == "pushx"


def test_a_route_the_calculator_refuses_drops_the_recorded_one(monkeypatch):
    assert carrier.route("O4T-Z5", carrier.JITA, carrier.provider_routes(carrier.BLACK_FROG))  # recorded by hand
    refresh(["O4T-Z5"], answers([], redfrog="redfrog_refused.json", blackfrog="blackfrog_blacklisted.json",
                                pushx="pushx_refused.json"), monkeypatch)
    assert carrier.route("O4T-Z5", carrier.JITA, carrier.provider_routes(carrier.BLACK_FROG)) is None
    assert carrier.route("O4T-Z5", carrier.JITA)["provider"] == "humpback"


def test_unreachable_calculators_never_fail_and_store_nothing_new(monkeypatch):
    def down(request):
        raise httpx.ConnectError("offline")
    assert refresh([NULL], down, monkeypatch) == 0
    assert not carrier.quoted_from(NULL)


# --- in plans, contracts and the reference page -------------------------------------------------------------
def test_a_valuable_batch_is_split_by_the_couriers_collateral_limit_and_names_it(monkeypatch):
    from test_own_couriers import P4, PI
    monkeypatch.setattr(config, "COURIERS", ["redfrog"])
    refresh([HIGHSEC], answers([], redfrog="redfrog_quote.json"), monkeypatch)
    s = Settings(max_tier=4, effort=100, hour_isk=0, hub_system=HIGHSEC, use_amarr=False, use_buyback=False,
                 use_sell_orders=False, use_local=False)
    plan = selling.sell_plan(PI, s, {P4: {"jita_buy": 3_000_000.0}}, HIGHSEC, {P4: 1000}, per_day=False, local=False)
    contract = next(b for b in plan["batches"] if b["channel"] == "jita_buy")["contract"]
    assert contract["courier"] == "Red Frog" and contract["assign_to"] == "Red Frog Freight"
    assert contract["contracts_needed"] == 2 and contract["reward"] == 2 * 25 * M    # 3 bn over 1.5 bn contracts


def test_contracts_to_every_public_courier_are_recognised():
    for p, corp in ((carrier.RED_FROG, 1495741119), (carrier.BLACK_FROG, 384667640), (carrier.PUSHX, 98079862)):
        assert carrier.by_corp(corp) is p


def test_the_reference_credits_every_source_and_never_shows_pilots_drop_offs(browser, monkeypatch):
    db.kv_set(carrier.BLACK_FROG.quotes_key, {"routes": {f"{NULL}|{carrier.JITA}": {
        "at": time.time(), "route": carrier.black_frog_route(NULL, carrier.JITA, 600 * M)}}})
    page = browser().get("/couriers").text
    for p in (carrier.RED_FROG, carrier.BLACK_FROG, carrier.PUSHX):
        assert p.full_name in page and p.pricing.split(" (")[0][:40] in page.replace("&#39;", "'")
        assert all(url in page for _, url in p.sources)
    assert "Red Frog public API (BSD-2-Clause)" in page and "pushx.net/rates.php" in page
    assert "recorded by hand on 29 November 2026" in page
    assert "1.05 bn up to 340,000 m³" in page and "35M (15 jumps)" in page
    assert NULL not in page                                    # a quoted drop-off stays private
