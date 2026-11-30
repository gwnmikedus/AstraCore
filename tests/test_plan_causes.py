"""#495: a plan that can't be made, or makes nothing, names the real cause. Offline, fictional data only."""
from __future__ import annotations

from astracore.modules.pi import service
from astracore.modules.pi.planner import notices, optimizer
from astracore.modules.pi.settings import Settings

from test_planner import PRICES, TEMPLATES, _area, pi  # noqa: F401 (fixture)


def test_no_included_character_is_named_as_such_not_as_low_skills(pi):
    area = _area()
    systems = {int(k): v for k, v in area["systems"].items()}
    res = optimizer.plan(pi, Settings(hub_system="HUB"), area, systems, [], PRICES, TEMPLATES)
    assert res["error"] == optimizer.NO_CHARACTERS and "Command Center" not in res["error"]
    low = [{"character_id": 1, "name": "Fictional pilot", "slots": 1, "ccu_level": 0, "colonies": []}]
    assert "Command Center Upgrades" in optimizer.plan(pi, Settings(hub_system="HUB"), area, systems, low, PRICES,
                                                        TEMPLATES)["error"]


def _zero_plan():
    return {"colonies": [], "warnings": [notices.note("no_prices", "No market prices loaded, so ISK values are 0."),
                                         notices.note("other", "Something else.")]}


def test_zero_values_with_prices_loaded_name_the_ways_to_sell():
    res = service._zero_values_cause({"books": {34: {"jita": {}}}, "dropoff": "HUB"}, _zero_plan())
    codes = [w["code"] for w in res["warnings"]]
    assert codes == ["no_channel", "other"]
    assert "None of your ways to sell reaches a market from HUB" in res["warnings"][0]["text"]
    assert res["warnings"][0]["steps"] == ["sell"]


def test_without_order_books_it_still_says_prices_are_missing():
    res = service._zero_values_cause({"books": {}, "dropoff": "HUB"}, _zero_plan())
    assert [w["code"] for w in res["warnings"]] == ["no_prices", "other"]
