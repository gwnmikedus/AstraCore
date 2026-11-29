"""Guided Home: markets from the home and the bases "Compare bases" plans (#378). Fictional geography, offline."""
import copy

import astracore.app  # noqa: F401 - initialize Python 3.9 locks before asyncio.run
from astracore.modules.pi import routes, service, store
from astracore.modules.pi.planner import bases, courier_reach, selling
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import carrier, markets
from test_core import browser, csrf, eve  # noqa: F401
from test_guided_area import setup
from test_planner import _area


def _wide_area():
    """HUB - NEXT - FAR, plus RICH (two jumps from HUB via NEXT) with many planets."""
    area = copy.deepcopy(_area())
    rich = [{"planet_id": 40 + i, "name": f"R{i}", "type": t, "type_id": 0}
            for i, t in enumerate(["Barren", "Gas", "Lava", "Oceanic", "Plasma", "Storm"])]
    area["systems"]["4"] = {"system_id": 4, "name": "RICH", "security": -0.6, "constellation_id": 2,
                            "constellation": "D", "planets": rich, "neighbours": [2]}
    area["systems"]["2"]["neighbours"].append(4)
    return area


def _couriers(monkeypatch, origins=("NEXT",), provider="Fictional Freight"):
    monkeypatch.setattr(carrier, "courier_origins", lambda: list(origins))
    monkeypatch.setattr(carrier, "route", lambda origin, dest, routes=None:
                        {"origin": origin, "dest": dest} if origin in origins else None)
    monkeypatch.setattr(carrier, "pickup_name", lambda origin: provider)
    monkeypatch.setattr(carrier, "has_buyback", lambda: False)
    monkeypatch.setattr(markets, "home_regions", lambda: [("Fictional Region", 1)])


def test_reach_names_home_market_nearest_pickup_and_hubs(monkeypatch):
    _couriers(monkeypatch)
    area = _wide_area()
    for row in area["systems"].values():
        row["region"] = "Fictional Region"
    reach = bases.reach("HUB", area)
    assert reach["home_market"] == {"label": "Fictional Region", "local": True, "buyback": False}
    assert reach["courier"] == {"system": "NEXT", "jumps": 1, "provider": "Fictional Freight",
                                "hubs": ["Jita", "Amarr"]}
    assert reach["trade_hub"] == {"at_hub": False, "name": None, "by_courier": True}
    # The panel agrees with the planner's own courier origin.
    assert (reach["courier"]["system"], reach["courier"]["jumps"]) == selling.courier_origin("HUB", area)


def test_reach_without_courier_or_home_region_says_so(monkeypatch):
    _couriers(monkeypatch, origins=())
    reach = bases.reach("HUB", _wide_area())
    assert reach["courier"] is None
    assert reach["home_market"]["local"] is False
    assert reach["trade_hub"]["by_courier"] is False
    assert bases.reach("Jita", None)["trade_hub"] == {"at_hub": True, "name": "Jita", "by_courier": False}


def test_candidates_start_at_home_then_pickups_then_best_nearby(monkeypatch):
    _couriers(monkeypatch, origins=("FARAWAY", "NEXT", "HUB"))
    s = Settings(home_system="HUB", hub_system="HUB", max_jumps=1, max_systems=0)
    rows = bases.candidates("HUB", _wide_area(), s)
    assert rows[0] == {"system": "HUB", "kind": "home"}
    names = [row["system"] for row in rows]
    assert len(names) == len(set(names)) <= bases.MAX_BASES
    pickups = [row for row in rows if row["kind"] == "courier"]
    assert [(p["system"], p["jumps"]) for p in pickups] == [("NEXT", 1), ("FARAWAY", None)]
    assert all(p["provider"] == "Fictional Freight" for p in pickups)
    nearby = [row for row in rows if row["kind"] == "area"]
    # Ranked as bases of their own even though the settings carry a home; never a pickup twice.
    assert nearby and nearby[0]["system"] == "RICH" and nearby[0]["jumps"] == 2
    assert len(nearby) <= bases.MAX_AREA_BASES
    assert s.home_system == "HUB"


def test_pickup_beyond_the_area_shows_its_gate_distance(monkeypatch):
    _couriers(monkeypatch, origins=("BEYOND",))
    monkeypatch.setattr(courier_reach, "cached", lambda dropoff: ("BEYOND", 9) if dropoff == "HUB" else (None, 0))
    assert bases.reach("HUB", _wide_area())["courier"]["system"] == "BEYOND"
    rows = bases.candidates("HUB", _wide_area(), Settings(max_jumps=1))
    assert rows[1] == {"system": "BEYOND", "kind": "courier", "provider": "Fictional Freight", "jumps": 9}


def test_candidates_keep_separate_bases_in_a_pocket_that_reaches_the_same_planets(monkeypatch):
    _couriers(monkeypatch, origins=())
    rows = bases.candidates("HUB", _wide_area(), Settings(max_jumps=6, max_systems=0))
    # Every system reaches all four, so areas.candidates would see one area; these are still distinct homes.
    assert [row["kind"] for row in rows] == ["home", "area", "area"]
    assert rows[1]["system"] == "RICH"


def test_candidates_leave_room_for_nearby_systems_when_many_pickups(monkeypatch):
    _couriers(monkeypatch, origins=tuple(f"PICKUP{i}" for i in range(10)))
    rows = bases.candidates("HUB", _wide_area(), Settings(max_jumps=1))
    assert len(rows) == bases.MAX_BASES == routes.WHATIF_OPTIONS
    assert sum(row["kind"] == "area" for row in rows) == bases.MAX_AREA_BASES


def test_home_bases_api_reads_without_saving(browser, eve, monkeypatch):
    _couriers(monkeypatch)
    client = browser()
    pid = setup(client, eve)
    headers = {"X-CSRF-Token": csrf(client)}
    assert client.post("/pi/api/save", json={"max_jumps": 8}, headers=headers).json()["ok"]
    before = store.load_settings(pid).to_json()
    seen = []

    async def load(chars, settings, **kwargs):
        seen.append((settings.home_system, settings.max_jumps))
        return _wide_area() if settings.home_system.lower() == "hub" else {
            "systems": {}, "home_error": "Home system not found."}
    monkeypatch.setattr(service, "load_space", load)
    looked_up = []

    async def reach(dropoff, area):
        looked_up.append(dropoff)
    monkeypatch.setattr(service, "courier_reach", reach)
    assert client.get("/pi/api/home/bases", params={"name": "nowhere"}).status_code == 400
    data = client.get("/pi/api/home/bases", params={"name": "hub"}).json()
    assert data["home_system"] == "HUB" and data["max_jumps"] == 6
    assert seen[-1] == ("hub", 6)       # the guided travel range never exceeds six jumps from home
    assert data["reach"]["courier"]["system"] == "NEXT"
    assert looked_up == ["HUB"]     # pickups beyond the loaded area are looked up first, as for /api/home
    assert [row["kind"] for row in data["bases"]][:2] == ["home", "courier"]
    assert store.load_settings(pid).to_json() == before


def test_base_comparison_plans_each_base_as_its_own_home(browser, eve, monkeypatch):
    client = browser()
    setup(client, eve)
    planned = []

    async def solve(pid, settings, **kwargs):
        planned.append((settings.home_system, settings.hub_system, settings.max_jumps, settings.auto_area))
        return {"totals": {"isk_per_day": {"HUB": 1e6, "NEXT": 3e6}[settings.home_system]}}
    monkeypatch.setattr(service, "solve", solve)
    monkeypatch.setattr(service, "whatif_summary", lambda res, s: {"totals": res["totals"]})
    options = [{"id": name, "patch": {"home_system": name, "hub_system": name, "auto_area": False, "max_jumps": 2}}
               for name in ("HUB", "NEXT")]
    cards = client.post("/pi/api/whatif", json={"base": {"home_system": "HUB", "auto_area": True, "max_jumps": 6},
                                                "options": options},
                        headers={"X-CSRF-Token": csrf(client)}).json()
    assert sorted(planned) == [("HUB", "HUB", 2, False), ("NEXT", "NEXT", 2, False)]
    assert {card["id"]: card["totals"]["isk_per_day"] for card in cards} == {"HUB": 1e6, "NEXT": 3e6}
    # Different homes never nest: no card borrows another base's plan.
    assert all("same_as" not in card for card in cards)
    assert service.same_plan_cards(options, [{"id": c["id"], "totals": c["totals"]} for c in cards]) == []
