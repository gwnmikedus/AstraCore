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


def _ids(data):
    return [row["id"] for row in data["options"]]


def test_decision_compares_staying_the_best_area_the_courier_pickup_and_a_wider_range(monkeypatch):
    _couriers(monkeypatch, origins=("FAR",))
    s = Settings(home_system="HUB", hub_system="HUB", max_jumps=1, max_systems=0)
    data = bases.decision("HUB", _wide_area(), s)
    assert _ids(data) == ["stay", "best_area", "courier", "wider"]
    stay, best, courier, wider = data["options"]
    # Staying keeps the home and the pilot's own range; nothing moves.
    assert stay["system"] == "HUB" and stay["moves"] is False and stay["jumps_from_home"] == 0
    assert stay["patch"] == {"home_system": "HUB", "hub_system": "HUB", "auto_area": False,
                             "max_jumps": 1, "max_systems": 0}
    # The best-scoring base in the space: NEXT reaches HUB, FAR and the rich system within one jump.
    assert best["system"] == "NEXT" and best["moves"] is True and best["jumps_from_home"] == 1
    assert best["patch"]["home_system"] == best["patch"]["hub_system"] == "NEXT"
    assert best["patch"]["max_jumps"] == 1
    # The courier pickup as home: its own markets, no staging trip.
    assert courier["system"] == "FAR" and courier["jumps_from_home"] == 2 and courier["moves"] is True
    assert courier["provider"] == "Fictional Freight" and courier["best_area"] is False
    assert courier["reach"]["courier"]["jumps"] == 0
    assert stay["reach"]["courier"] == {"system": "FAR", "jumps": 2, "provider": "Fictional Freight",
                                        "hubs": ["Jita", "Amarr"]}
    # Wider: same home, colonies up to six jumps, any number of systems.
    assert wider["system"] == "HUB" and wider["moves"] is False
    assert (wider["patch"]["max_jumps"], wider["patch"]["max_systems"]) == (bases.WIDER_JUMPS, 0)
    assert data["notes"] == [] and data["poco_tax_pct"] == s.poco_tax_pct
    assert s.home_system == "HUB" and s.max_jumps == 1     # read-only
    assert len(data["options"]) <= routes.WHATIF_OPTIONS


def test_decision_leaves_out_options_that_would_repeat_staying(monkeypatch):
    _couriers(monkeypatch, origins=("RICH",))
    area = _wide_area()
    # The home already scores best (a tie is no reason to move) and is the widest range: only the pickup.
    s = Settings(max_jumps=6, max_systems=0)
    data = bases.decision("HUB", area, s)
    assert _ids(data) == ["stay", "courier"]
    assert data["notes"] == ["home_scores_best"]
    # At a courier pickup there is no pickup option.
    _couriers(monkeypatch, origins=("HUB",))
    data = bases.decision("HUB", area, Settings(max_jumps=6, max_systems=0))
    assert _ids(data) == ["stay"] and data["notes"] == ["home_is_pickup", "home_scores_best"]


def test_best_area_that_is_also_the_pickup_is_one_option(monkeypatch):
    _couriers(monkeypatch, origins=("NEXT",))
    data = bases.decision("HUB", _wide_area(), Settings(max_jumps=1, max_systems=0))
    assert _ids(data) == ["stay", "courier", "wider"]
    assert data["options"][1]["system"] == "NEXT" and data["options"][1]["best_area"] is True


def test_pickup_beyond_the_area_keeps_its_gate_distance(monkeypatch):
    _couriers(monkeypatch, origins=("BEYOND",))
    monkeypatch.setattr(courier_reach, "cached", lambda dropoff: ("BEYOND", 9) if dropoff == "HUB" else (None, 0))
    assert bases.reach("HUB", _wide_area())["courier"]["system"] == "BEYOND"
    courier = next(o for o in bases.decision("HUB", _wide_area(), Settings(max_jumps=1))["options"] if o["id"] == "courier")
    assert courier["system"] == "BEYOND" and courier["jumps_from_home"] == 9
    assert courier["access"]["level"] == "unknown"


def test_access_says_who_to_ask_about_customs_offices():
    home = {"security": -0.4, "sov_alliance": "Fictional Alliance"}
    assert bases.access({"security": 0.8}, home)["level"] == "open"
    assert bases.access({"security": 0.3}, home)["level"] == "check"
    same = bases.access({"security": -0.2, "sov_alliance": "Fictional Alliance"}, home)
    assert same["level"] == "same" and "Fictional Alliance" in same["text"]
    other = bases.access({"security": -0.2, "sov_alliance": "Other Fictional"}, home)
    assert other["level"] == "check" and "Other Fictional" in other["text"]
    assert "without sovereignty" in bases.access({"security": -0.2}, home)["text"]
    assert bases.access(None, home)["level"] == "unknown"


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
    assert seen[-1] == ("hub", bases.WIDER_JUMPS)   # the whole space within the widest guided range
    assert data["reach"]["courier"]["system"] == "NEXT"
    assert looked_up[0] == "HUB"     # pickups beyond the loaded area are looked up first, as for /api/home
    assert _ids(data)[0] == "stay" and "courier" in _ids(data)
    # ...and for every other option, so its markets line agrees with its own plan.
    assert set(looked_up[1:]) == {o["system"] for o in data["options"]} - {"HUB"}
    assert data["options"][0]["patch"]["max_jumps"] == 6     # the pilot's range, clamped to the guided six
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


def test_staying_and_the_wider_range_stay_separate_plans(monkeypatch):
    """Same home, different range: a wider range must not borrow staying's plan and vice versa, or the
    trade-off between them would vanish (the patches carry a home, so they never nest)."""
    _couriers(monkeypatch, origins=("FAR",))
    options = [{"id": o["id"], "patch": o["patch"]}
               for o in bases.decision("HUB", _wide_area(), Settings(max_jumps=1, max_systems=0))["options"]]
    cards = [{"id": o["id"], "totals": {"isk_per_day": 1e6 if o["id"] == "wider" else 2e6}} for o in options]
    assert service.same_plan_cards(options, cards) == []
