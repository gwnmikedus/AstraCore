"""A pilot who rats, roams or patrols the travel range anyway: a stop at a colony is on the way, so its stops and
gates aren't PI time; customs-office pickups, restocks and hauling still are. The time estimate (compare.effort_parts)
and the solve (settings.time_weights) count the same. Offline, fictional systems, characters and items only."""
from __future__ import annotations

import pytest

from astracore.modules.pi import glossary, routes
from astracore.modules.pi.planner import compare, optimizer
from astracore.modules.pi.settings import Settings, time_weights

from test_planner import PRICES, TEMPLATES, pi  # noqa: F401 (fixture)
from test_fly_together import _far_area


def test_it_is_off_by_default_and_part_of_the_plan():
    assert Settings().rounds_anyway is False and not compare.rounds_anyway(Settings())
    assert Settings(rounds_anyway=True).solve_json() != Settings().solve_json()      # its own cached plans
    assert "rounds_anyway" in routes.LIVE_FIELDS      # the wizard and the Advanced page can set it


def test_the_solve_stops_weighing_stops_and_gates_only():
    trips, anyway = time_weights(Settings(effort=50)), time_weights(Settings(effort=50, rounds_anyway=True))
    assert trips["isk_per_system"] > 0 and trips["isk_per_jump"] > 0 and trips["isk_per_minute"] > 0
    assert anyway["isk_per_system"] == anyway["isk_per_jump"] == anyway["isk_per_minute"] == 0
    for key in ("isk_per_colony", "isk_per_restock", "isk_per_factory", "isk_per_m3"):
        assert anyway[key] == trips[key] > 0


def test_the_estimate_drops_the_flying_and_keeps_the_rest():
    totals = {"colonies": 6, "systems": 3, "factories": 1, "route_jumps": 8, "restarts_per_week": 10,
              "m3_per_week": 0, "transfers": 0}
    trips = compare.effort_parts(totals, Settings(ship_every_days=7), 2)
    anyway = compare.effort_parts(totals, Settings(ship_every_days=7, rounds_anyway=True), 2)
    assert trips["travel"] > 0 and anyway["travel"] == 0
    assert {k: v for k, v in anyway.items() if k != "travel"} == {k: v for k, v in trips.items() if k != "travel"}


def _plan(pi, anyway):
    s = Settings(hub_system="HUB", max_jumps=3, max_systems=0, effort=50, max_tier=1, cycle_days=3,
                 rounds_anyway=anyway)
    area = _far_area()
    chars = [{"character_id": 1, "name": "Fictional pilot 1", "slots": 1, "ccu_level": 5, "colonies": []}]
    return s, optimizer.plan(pi, s, area, {int(k): v for k, v in area["systems"].items()}, chars, PRICES, TEMPLATES)


def test_a_far_system_pays_when_you_are_out_there_anyway(pi):
    s_trips, trips = _plan(pi, False)
    s_anyway, anyway = _plan(pi, True)
    assert "error" not in trips and "error" not in anyway, (trips, anyway)
    assert trips["colonies"] == []          # a round of its own out to FAR costs more than the colony earns
    assert len(anyway["colonies"]) == 1     # on the way, only its pickup counts
    facts = compare.plan_facts(anyway, s_anyway)
    assert facts["minutes_on_trips"] < compare.plan_facts(anyway, s_trips)["minutes_on_trips"]


def test_the_glossary_explains_it():
    assert "still count" in glossary.answers()["roam"]["text"]
