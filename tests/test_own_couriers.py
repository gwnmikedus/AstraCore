"""A pilot's own courier rates (#428): checked entries, priced for their profile only, named in the plan.

Offline and fictional: system, corporation and courier names are made up, and a fake ESI answers the jump and
corporation lookups.
"""
import contextvars
import json
from pathlib import Path

import pytest

from astracore import config, db
from astracore.esi.client import ESIUnavailable
from astracore.modules.pi import service, store
from astracore.modules.pi.planner import selling
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import carrier
from astracore.modules.pi.static_data.sde_loader import PIData
from test_core import browser, csrf, eve, me, new_id, sso_login  # noqa: F401

HOME = "Fictional Home"
SYSTEMS = [[HOME, "Fictional Region", -0.3], ["Fictional Gate", "Fictional Region", -0.2], ["Jita", "The Forge", 0.9]]


def entry(**kw):
    data = {"name": "Fictional Freight", "pickup": HOME, "dest": "Jita", "min_fee": "1,000,000", "per_m3": "300",
            "collateral_pct": "0.5", "max_m3": "60000", "both_ways": "on"}
    data.update(kw)
    return data


@pytest.fixture(autouse=True)
def humpback_only(monkeypatch):
    monkeypatch.setattr(config, "COURIERS", ["humpback"])
    for p in carrier.PROVIDERS:
        db.kv_set(p.routes_key, {})
    carrier.use_own([])
    yield
    carrier.use_own([])


def test_an_entry_is_checked_and_spelled_like_the_game():
    c = carrier.clean_own(entry(pickup="fictional home"), SYSTEMS)
    assert c["pickup"] == HOME and c["region"] == "Fictional Region" and c["dest"] == carrier.JITA
    assert (c["min_fee"], c["per_m3"], c["collateral_pct"], c["max_m3"]) == (1e6, 300.0, 0.5, 60000.0)
    assert c["both_ways"] is True and c["jumps"] is None and c["corp_id"] == 0 and len(c["id"]) == 8
    for bad, message in ((entry(name=" "), "Give the courier a name"),
                         (entry(pickup="Nowhere"), "No solar system called Nowhere"),
                         (entry(dest=HOME), "same"),
                         (entry(per_m3="lots"), "ISK per m³ must be a number"),
                         (entry(collateral_pct="150"), "collateral fee must be between 0 and 100"),
                         (entry(max_m3="0"), "maximum m³ must be between"),
                         (entry(min_fee="0", per_m3="0"), "Enter a minimum fee")):
        with pytest.raises(ValueError, match=message):
            carrier.clean_own(bad, SYSTEMS)
    # Without the universe list the names are taken as typed.
    assert carrier.clean_own(entry(pickup="Unlisted Fictional"))["pickup"] == "Unlisted Fictional"


def test_own_couriers_join_the_providers_for_the_bound_profile_only():
    c = carrier.clean_own(entry(corp_name="Fictional Haulers", corp_id="98000001"), SYSTEMS)
    carrier.use_own([c])
    r = carrier.route(HOME, carrier.JITA)
    assert r["provider"] == "own-" + c["id"]
    assert carrier.route(carrier.JITA, HOME)["provider"] == r["provider"]           # both ways
    assert carrier.route_provider(r).name == "Fictional Freight"
    assert carrier.assignee(r) == "Fictional Haulers"
    assert carrier.pickup_name(HOME) == "Fictional Freight"
    assert carrier.courier_origins() == ["O4T-Z5", "R-ARKN", HOME]
    assert carrier.by_corp(98000001).name == "Fictional Freight"
    assert carrier.pickup_region(HOME) == "Fictional Region"
    assert carrier.routes_info() == {"at": None, "live": False}       # own rates aren't a live tariff
    # Another request (a fresh context) never sees them.
    other = contextvars.Context().run(lambda: (carrier.route(HOME, carrier.JITA), carrier.by_corp(98000001)))
    assert other == (None, None)
    assert all(not p.own for p in carrier.PROVIDERS)                    # the built-in list stays as it is


def test_the_cheapest_route_wins_between_own_and_listed_couriers():
    pricey = carrier.clean_own(entry(pickup="O4T-Z5", min_fee="9e7", per_m3="5000"))
    cheap = carrier.clean_own(entry(pickup="O4T-Z5", name="Cheap Fictional", min_fee="1e6", per_m3="200"))
    carrier.use_own([pricey])
    assert carrier.route("O4T-Z5", carrier.JITA)["provider"] == "humpback"
    carrier.use_own([pricey, cheap])
    assert carrier.route_provider(carrier.route("O4T-Z5", carrier.JITA)).name == "Cheap Fictional"


def test_a_price_per_jump_counts_once_per_contract():
    r = carrier.own_provider(carrier.clean_own(entry(per_m3="100", min_fee="0", collateral_pct="0",
                                                     per_jump="2,000,000", jumps="7"))).fallback[0]
    assert carrier.courier_fee(r, 10_000, 0) == 10_000 * 100 + 7 * 2e6
    assert carrier.courier_variable_per_unit(r, 1.0, 0) == pytest.approx(100 + 14e6 / 60_000)
    assert carrier.tariff_text(r) == "max(0, m³ × 100 + 7 jumps × 2,000,000 + 0% of collateral)"
    only_jumps = carrier.own_provider(carrier.clean_own(entry(per_m3="0", min_fee="0", per_jump="1e6", jumps="3")))
    assert carrier.courier_variable_per_unit(only_jumps.fallback[0], 60_000, 0) == pytest.approx(3e6)


def test_settings_bodies_and_forms_never_change_them():
    s = Settings()
    s.own_couriers = [carrier.clean_own(entry())]
    before = list(s.own_couriers)
    s.update({"own_couriers": "a,b", "effort": 10})
    assert s.own_couriers == before and s.effort == 10
    assert Settings.from_json(json.dumps({"own_couriers": ["junk", {"id": "x"}]})).own_couriers == [{"id": "x"}]
    assert Settings.from_json(json.dumps({"own_couriers": "junk"})).own_couriers == []
    # Operate prices couriers with today's rates, not the ones saved with the plan.
    assert s.for_plan({"effort": 70, "own_couriers": []}).own_couriers == before


# --- the batch names the courier it used ------------------------------------------------------------------
METADATA = json.loads((Path(__file__).parent / "fixtures/sterile_conduits_metadata.json").read_text())
PI = PIData.from_json(METADATA["pi"])
P4 = METADATA["target"]


def test_the_plan_batch_names_the_own_courier_and_assigns_the_contract_as_entered():
    carrier.use_own([carrier.clean_own(entry(name="Fictional Freight", min_fee="1e6", per_m3="100"))])
    s = Settings(max_tier=4, effort=100, hour_isk=0, hub_system=HOME, use_amarr=False, use_buyback=False,
                 use_sell_orders=False, use_local=False)
    plan = selling.sell_plan(PI, s, {P4: {"jita_buy": 3_000_000.0}}, HOME, {P4: 50}, per_day=False, local=False)
    batch = next(b for b in plan["batches"] if b["channel"] == "jita_buy")
    assert batch["contract"]["courier"] == "Fictional Freight"
    assert batch["contract"]["assign_to"] == "Fictional Freight"       # no corporation given: the name
    assert batch["contract"]["from"] == HOME and batch["contract"]["to"] == carrier.JITA
    assert selling.coverage(HOME, None)["courier"] is True


# --- saving: the Selling step's Fine-tune (JSON) and Plan assumptions (form) ---------------------------------
class FakeESI:
    def __init__(self, fail=False):
        self.fail, self.calls = fail, []

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def post(self, path, body, ttl=None, stale_ok=False, base=None):
        self.calls.append(path)
        if self.fail:
            raise ESIUnavailable("ESI is down", "unreachable")
        if path == "/universe/ids/":
            ids = {"fictional home": (1, HOME), "jita": (2, "Jita")}       # EVE answers in its own spelling
            return {"systems": [{"id": ids[n.casefold()][0], "name": ids[n.casefold()][1]}
                                for n in body if n.casefold() in ids],
                    "corporations": [{"id": 98000002, "name": "Fictional Haulers"}]
                    if "fictional haulers" in [n.casefold() for n in body] else []}
        assert path == "/route/1/2"
        return {"route": [1, 11, 12, 13, 2]}


def _pilot(client, eve, monkeypatch, esi):
    sso_login(client, eve, new_id(), "Fictional courier pilot")
    monkeypatch.setattr(service, "ESIClient", lambda: esi)
    monkeypatch.setattr(service, "planning_characters", lambda profile: [])
    return me(client), {"X-CSRF-Token": csrf(client)}


def test_fine_tune_adds_looks_up_and_removes_an_own_courier(browser, eve, monkeypatch):
    client = browser()
    esi = FakeESI()
    pid, headers = _pilot(client, eve, monkeypatch, esi)
    body = {"courier": entry(pickup="fictional home", per_jump="1000000", corp_name="fictional haulers", both_ways=False)}
    r = client.post("/pi/api/couriers", json=body, headers=headers).json()
    [saved] = r["own_couriers"]
    assert r["notes"] == []
    assert saved["jumps"] == 4 and saved["corp_id"] == 98000002 and saved["corp_name"] == "Fictional Haulers"
    assert saved["pickup"] == HOME          # without the universe list EVE spells it
    bad = client.post("/pi/api/couriers", json={"courier": entry(pickup="Nowhere Fictional")}, headers=headers)
    assert bad.status_code == 400 and "No solar system called Nowhere Fictional" in bad.json()["error"]
    assert saved["both_ways"] is False
    assert store.load_settings(pid).own_couriers == [saved]
    # A wizard body can't overwrite them.
    assert client.post("/pi/api/save", json={"own_couriers": [], "effort": 60}, headers=headers).json()["ok"]
    assert store.load_settings(pid).own_couriers == [saved]
    # Editing keeps the looked-up corporation without asking EVE again.
    esi.calls.clear()
    r = client.post("/pi/api/couriers", json={"courier": {**saved, "per_m3": "250"}}, headers=headers).json()
    assert r["own_couriers"][0]["per_m3"] == 250 and r["own_couriers"][0]["corp_id"] == 98000002 and esi.calls == []
    bad = client.post("/pi/api/couriers", json={"courier": entry(max_m3="")}, headers=headers)
    assert bad.status_code == 400 and "maximum m³" in bad.json()["error"]
    r = client.post("/pi/api/couriers", json={"remove": saved["id"]}, headers=headers).json()
    assert r["own_couriers"] == [] and store.load_settings(pid).own_couriers == []
    assert client.post("/pi/api/couriers", json={"remove": "x"}).status_code == 403     # CSRF still applies


def test_when_eve_does_not_answer_typed_jumps_still_save_and_the_corporation_waits(browser, eve, monkeypatch):
    client = browser()
    pid, headers = _pilot(client, eve, monkeypatch, FakeESI(fail=True))
    no_jumps = client.post("/pi/api/couriers", json={"courier": entry(per_jump="1e6")}, headers=headers)
    assert no_jumps.status_code == 400 and "Enter the number of jumps" in no_jumps.json()["error"]
    r = client.post("/pi/api/couriers", json={"courier": entry(per_jump="1e6", jumps="6", corp_name="Fictional Haulers")},
                    headers=headers).json()
    assert r["own_couriers"][0]["jumps"] == 6 and r["own_couriers"][0]["corp_id"] == 0
    assert any("aren’t recognised yet" in n for n in r["notes"])
    assert any("saved as you typed them" in n for n in r["notes"])


def test_plan_assumptions_lists_adds_and_removes_own_couriers(browser, eve, monkeypatch):
    client = browser()
    pid, headers = _pilot(client, eve, monkeypatch, FakeESI())
    page = client.get("/pi/plan/assumptions").text
    assert 'id="own-couriers"' in page and "No own couriers yet." in page and "Add a courier" in page
    token = headers["X-CSRF-Token"]
    r = client.post("/pi/plan/assumptions/couriers", data={**entry(), "csrf_token": token}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].startswith("/pi/plan/assumptions?msg=Courier%20saved.")
    page = client.get("/pi/plan/assumptions").text
    assert "<strong>Fictional Freight</strong>" in page and "Fictional Home ⇄ Jita 4-4" in page
    assert "Remove <span class=\"eve-name\">Fictional Freight</span>" in page and "style=" not in page.split('id="own-couriers"')[1].split("</article>")[0]
    cid = store.load_settings(pid).own_couriers[0]["id"]
    r = client.post("/pi/plan/assumptions/couriers", data={**entry(name=""), "csrf_token": token}, follow_redirects=False)
    assert "Give%20the%20courier%20a%20name" in r.headers["location"] and "kind=bad" in r.headers["location"]
    client.post(f"/pi/plan/assumptions/couriers/{cid}/delete", data={"csrf_token": token})
    assert store.load_settings(pid).own_couriers == []
