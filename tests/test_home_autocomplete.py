"""Guided Home: the solar-system autocomplete ranks stored data only (#392). Fictional geography, offline."""
import asyncio

import httpx

import astracore.app  # noqa: F401 - initialize Python 3.9 locks before asyncio.run
from astracore import db
from astracore.modules.pi import service
from astracore.modules.pi.static_data import carrier, universe
from test_core import browser, eve  # noqa: F401
from test_guided_area import setup

UNIVERSE = [["Alpha Prime", "Outer Reach", 0.9], ["Primus", "Outer Reach", 0.5],
            ["Ostrim", "Far Drift", -0.3], ["XR-PRIM", "Far Drift", -0.8], ["Vexprim", "Far Drift", 0.2],
            ["Ridge", "Outer Reach", 0.4]]


def names(rows):
    return [r["name"] for r in rows]


def test_needs_two_characters_and_matches_case_insensitively():
    assert universe.search("p", [], UNIVERSE) == []
    assert universe.search("  ", [], UNIVERSE) == []
    assert names(universe.search("PRIM", [], UNIVERSE)) == ["Primus", "XR-PRIM", "Alpha Prime", "Vexprim"]


def test_prefix_before_word_start_before_contains():
    rows = universe.search("prim", [], UNIVERSE)
    # Primus starts with it; XR-PRIM and "Alpha Prime" have a word that starts with it; Vexprim only contains it.
    assert names(rows) == ["Primus", "XR-PRIM", "Alpha Prime", "Vexprim"]
    assert rows[0] == {"name": "Primus", "region": "Outer Reach", "security": 0.5, "kind": None, "own": False}


def test_own_area_and_courier_pickups_come_before_other_systems():
    own = [{"name": "Vexprim", "region": "Far Drift", "security": 0.2, "kind": "area"}]
    rows = universe.search("prim", own, UNIVERSE)
    assert names(rows) == ["Vexprim", "Primus", "XR-PRIM", "Alpha Prime"]
    assert rows[0]["own"] and rows[0]["kind"] == "area"
    assert names(rows).count("Vexprim") == 1   # an own system isn't listed twice


def test_an_exact_name_comes_first_even_outside_own_space():
    own = [{"name": "Primus Two", "region": "", "security": None, "kind": "courier"}]
    assert names(universe.search("primus", own, UNIVERSE))[:2] == ["Primus", "Primus Two"]


def test_own_systems_lists_pickups_then_area_and_fills_region_from_the_universe():
    area = {"systems": {"1": {"name": "Ostrim", "region": "Far Drift", "security": -0.26},
                        "2": {"name": "Ridge", "region": "Outer Reach", "security": 0.44}}}
    own = universe.own_systems(area, ["Ridge", "Primus"])
    assert own == [{"name": "Ridge", "region": "Outer Reach", "security": 0.4, "kind": "courier"},
                   {"name": "Primus", "region": "", "security": None, "kind": "courier"},
                   {"name": "Ostrim", "region": "Far Drift", "security": -0.3, "kind": "area"}]
    primus = universe.search("primus", own, UNIVERSE)[0]
    assert primus == {"name": "Primus", "region": "Outer Reach", "security": 0.5, "kind": "courier", "own": True}


def test_limit_and_security_as_eve_shows_it():
    many = [[f"Sys{i:02}", "R", 0.0] for i in range(30)]
    assert len(universe.search("sys", [], many)) == universe.LIMIT
    assert universe.display_security(0.04) == 0.1
    assert universe.display_security(0.0) == 0.0
    assert universe.display_security(0.449) == 0.4
    assert universe.display_security(0.45) == 0.5
    assert universe.display_security(-0.05) == -0.1


def _csv(n=universe.MIN_SYSTEMS):
    systems = ["regionID,constellationID,solarSystemID,solarSystemName,security"]
    systems += [f"10000001,1,{30000000 + i},Kspace{i},0.5" for i in range(n)]
    systems += ["11000001,2,31000001,J100001,-1.0", "12000001,3,32000001,AbyssalX,-1.0"]
    regions = "regionID,regionName\n10000001,Outer Reach\n11000001,A-R00001\n12000001,Abyss"
    return "\n".join(systems), regions


def test_build_keeps_kspace_and_wormholes_and_rejects_a_short_list():
    rows = universe.build(*_csv())
    assert ["J100001", "A-R00001", -1.0] in rows and not any(r[0] == "AbyssalX" for r in rows)
    try:
        universe.build(*_csv(10))
    except ValueError:
        pass
    else:
        raise AssertionError("a ten-system universe must be rejected")


def test_refresh_stores_the_list_and_a_failure_keeps_it(monkeypatch):
    db.kv_set(universe.CACHE_KEY, None)
    systems, regions = _csv()
    seen = []

    def ok(request):
        seen.append(str(request.url))
        body = systems if "mapSolarSystems" in str(request.url) else regions
        return httpx.Response(200, text=body, headers={"etag": '"v1"'})

    monkeypatch.setattr(universe, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(ok)))
    asyncio.run(universe.refresh())
    assert len(universe.cached()) == universe.MIN_SYSTEMS + 1 and len(seen) == 2

    def down(request):
        raise httpx.ConnectError("down", request=request)

    monkeypatch.setattr(universe, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(down)))
    monkeypatch.setattr(universe, "_memo", None)
    asyncio.run(universe.refresh(force=True))
    stored = db.kv_get(universe.CACHE_KEY)
    assert len(stored["systems"]) == universe.MIN_SYSTEMS + 1 and stored["source"]["error"]
    db.kv_set(universe.CACHE_KEY, None)


def test_endpoint_ranks_own_space_without_calling_esi(browser, eve, monkeypatch):
    c = browser()
    setup(c, eve)
    area = {"systems": {"7": {"name": "Vexprim", "region": "Far Drift", "security": 0.2}}}
    monkeypatch.setattr(service, "cached_area", lambda chars, s: area)
    monkeypatch.setattr(service, "load_space", None)          # any ESI area load would fail the request
    monkeypatch.setattr(carrier, "courier_origins", lambda: ["XR-PRIM"])
    monkeypatch.setattr(universe, "_memo", UNIVERSE)
    monkeypatch.setattr(universe, "refresh_soon", lambda: None)
    data = c.get("/pi/api/home/systems", params={"q": "prim"}).json()
    assert names(data["systems"]) == ["XR-PRIM", "Vexprim", "Primus", "Alpha Prime"]
    assert data["systems"][0]["kind"] == "courier" and data["systems"][0]["region"] == "Far Drift"
    assert data["all_systems"] is True
    assert c.get("/pi/api/home/systems", params={"q": "p"}).json()["systems"] == []
