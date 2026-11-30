"""Characters that fly their PI rounds together (#499): multiboxed on separate accounts, they make one stop in a system
they share and fly the gates their routes share once. Characters on one account fly one at a time (the default), each
its own round. The time estimate (compare.rounds_per_week) and the solve (optimizer._travel, Rounds,
settings.time_weights) count the same minutes. Offline, fictional systems, characters and items only."""
from __future__ import annotations

import pytest

from astracore.modules.pi import glossary
from astracore.modules.pi.planner import compare, optimizer
from astracore.modules.pi.settings import Settings, time_weights

from test_planner import PRICES, TEMPLATES, pi  # noqa: F401 (fixture)
from test_teamwork_transfers import _chars, _miner, FIBRE

STOP, JUMP = compare.MIN_PER_SYSTEM_VISIT, compare.MIN_PER_JUMP


def _shared_system_plan(fleet_routes=None):
    """Two characters with a colony each in system A (a round trip of 4 jumps), the second also in B (6 jumps)."""
    res = {"colonies": [{"character_id": 1, "system": "A", "upkeep": {"fill_days": None}},
                        {"character_id": 2, "system": "A", "upkeep": {"fill_days": None}},
                        {"character_id": 2, "system": "B", "upkeep": {"fill_days": None}}],
           "characters": [{"character_id": 1, "route": {"round_trip_jumps": 4}},
                          {"character_id": 2, "route": {"round_trip_jumps": 6}}]}
    if fleet_routes is not None:
        res["fleet_routes"] = fleet_routes
    return res


def test_one_at_a_time_is_the_default_and_counts_every_characters_round():
    assert Settings().fly_together is False and not compare.flies_together(Settings())
    stops, jumps = compare.rounds_per_week(_shared_system_plan(), Settings(ship_every_days=7))
    assert (stops, jumps) == (3, 10)      # A twice, B once; both routes in full


def test_together_a_shared_system_is_one_stop_and_shared_gates_count_once():
    res = _shared_system_plan([{"characters": [1, 2], "round_trip_jumps": 6}])
    stops, jumps = compare.rounds_per_week(res, Settings(ship_every_days=7, fly_together=True))
    assert (stops, jumps) == (2, 6)       # A and B once each; the fleet's route through both
    # a plan saved before fleet routes were kept: shared stops count once, the routes as each character flies them
    stops, jumps = compare.rounds_per_week(_shared_system_plan(), Settings(ship_every_days=7, fly_together=True))
    assert (stops, jumps) == (2, 10)
    # one character has nobody to fly with
    solo = {"colonies": res["colonies"][:1], "characters": res["characters"][:1]}
    assert compare.rounds_per_week(solo, Settings(fly_together=True)) == compare.rounds_per_week(solo, Settings())


def test_together_a_character_that_needs_sooner_visits_flies_those_extra_rounds_alone():
    res = {"colonies": [{"character_id": 1, "system": "A", "upkeep": {"fill_days": 2.0}},
                        {"character_id": 2, "system": "A", "upkeep": {"fill_days": None}},
                        {"character_id": 2, "system": "B", "upkeep": {"fill_days": 30.0}}],
           "characters": [{"character_id": 1, "route": {"round_trip_jumps": 4}},
                          {"character_id": 2, "route": {"round_trip_jumps": 6}}],
           "fleet_routes": [{"characters": [1, 2], "round_trip_jumps": 6}]}
    s = Settings(ship_every_days=7, fly_together=True)
    assert compare.fleet_order({2: [None, 30.0], 1: [2.0]}) == [1, 2]
    assert compare.fleet_layers({1: [2.0], 2: [None, 30.0]}, s) == [([1], 2.5), ([1, 2], 1.0)]
    stops, jumps = compare.rounds_per_week(res, s)
    # once a week the fleet flies A and B (6 jumps); 2.5 more rounds a week character 1 flies A alone (4 jumps)
    assert stops == pytest.approx(1 * 2 + 2.5 * 1) and jumps == pytest.approx(1 * 6 + 2.5 * 4)
    # never more than one at a time, and every character still carries its own load each round
    apart = compare.rounds_per_week(res, Settings(ship_every_days=7))
    assert stops < apart[0] and jumps < apart[1]
    assert compare.character_rounds_per_week(res, s) == compare.character_rounds_per_week(res, Settings(ship_every_days=7))


def test_the_solve_weighs_the_same_way_and_the_choice_is_part_of_the_plan():
    apart, together = time_weights(Settings(effort=50)), time_weights(Settings(effort=50, fly_together=True))
    assert apart["together"] is False and together["together"] is True
    assert {k: v for k, v in apart.items() if k != "together"} == {k: v for k, v in together.items() if k != "together"}
    assert Settings(fly_together=True).solve_json() != Settings().solve_json()      # its own cached plans
    from astracore.modules.pi import routes
    assert "fly_together" in routes.LIVE_FIELDS       # the wizard and the Advanced page can set it


def _rounds(s):
    # systems 1 and 2 lie on one line from the drop-off (0): 1 jump to system 1, one more to system 2
    far = {(0, 1): 1, (0, 2): 2, (1, 2): 1}
    return optimizer.Rounds(lambda a, b: 0 if a == b else far[tuple(sorted((a, b)))], 0, s)


def test_stage_two_counts_fleet_rounds_as_the_estimate_does():
    s = Settings(ship_every_days=7, fly_together=True)
    rounds = _rounds(s)
    systems = {1: frozenset({1}), 2: frozenset({1, 2})}
    # apart: 1 stop + 2 jumps, and 2 stops + 4 jumps; together: 2 stops and the 4 jumps out to system 2 and back
    assert _rounds(Settings(ship_every_days=7)).total({c: (v, []) for c, v in systems.items()}) == \
        pytest.approx(3 * STOP + 6 * JUMP)
    assert rounds.total({c: (v, []) for c, v in systems.items()}) == pytest.approx(2 * STOP + 4 * JUMP)
    assert rounds.fleet_routes(systems, {}) == [{"characters": [1, 2], "round_trip_jumps": 4}]
    assert rounds.fleet_routes({1: systems[1], 2: frozenset()}, {}) == []


def test_tighten_with_fleet_rounds_still_gathers_colonies():
    planets = {pid: {"planet_id": pid, "system_id": sid, "system": f"Fictional {sid}"}
               for pid, sid in ((101, 1), (102, 1), (201, 2), (202, 2))}
    instances = [{"planet_id": pid, "setup": _miner(FIBRE, 1000), "util": 1.0, "share": 0} for pid in (101, 201, 102, 202)]
    sl = optimizer._Slots(instances, _chars(2, 2), planets)
    for i, cid in enumerate((1, 1, 2, 2)):
        sl.place(i, cid)
    optimizer._tighten(sl, _rounds(Settings(fly_together=True)))
    assert sorted(len(sl.systems_of[c]) for c in (1, 2)) == [1, 1]


def _planet(pid):
    return {"planet_id": pid, "name": f"P{pid}", "type": "Barren", "type_id": 0}


def _far_area():
    """HUB - MID - MID2 - FAR in a line; only FAR (3 jumps out) has planets: two of them."""
    def system(sid, name, planets, neighbours):
        return {"system_id": sid, "name": name, "security": -0.6, "constellation_id": 1, "constellation": "C",
                "planets": planets, "neighbours": neighbours}
    return {"systems": {"1": system(1, "HUB", [], [3]), "3": system(3, "MID", [], [1, 4]),
                        "4": system(4, "MID2", [], [3, 2]), "2": system(2, "FAR", [_planet(21), _planet(22)], [4])}}


def _far_plan(pi, together):
    s = Settings(hub_system="HUB", max_jumps=3, max_systems=0, effort=50, max_tier=1, cycle_days=3,
                 fly_together=together)
    area = _far_area()
    chars = [{"character_id": c, "name": f"Fictional pilot {c}", "slots": 1, "ccu_level": 5, "colonies": []}
             for c in (1, 2)]
    return s, optimizer.plan(pi, s, area, {int(k): v for k, v in area["systems"].items()}, chars, PRICES, TEMPLATES)


def test_a_far_system_two_characters_share_pays_only_when_they_fly_together(pi):
    s_apart, apart = _far_plan(pi, False)
    s_together, together = _far_plan(pi, True)
    assert "error" not in apart and "error" not in together, (apart, together)
    # one at a time, each character's own round out to FAR costs more than its colony earns
    assert apart["colonies"] == []
    # together the two colonies share one stop and one round trip, which they pay for
    assert sorted(c["character_id"] for c in together["colonies"]) == [1, 2]
    assert together["fleet_routes"] == [{"characters": [1, 2], "round_trip_jumps": 6}]
    stops, jumps = compare.rounds_per_week(together, s_together)
    every = compare.visit_every_days(s_together, [c["upkeep"]["fill_days"] for c in together["colonies"]])
    assert (stops, jumps) == (pytest.approx(7 / every), pytest.approx(6 * 7 / every))
    # the estimate of that same plan for characters on one account: both rounds in full
    facts_apart, facts_together = compare.plan_facts(together, s_apart), compare.plan_facts(together, s_together)
    assert facts_apart["minutes_on_trips"] - facts_together["minutes_on_trips"] == \
        pytest.approx(7 / every * (STOP + 6 * JUMP), abs=0.1)


def test_the_time_note_and_glossary_say_how_flying_together_counts():
    assert "once if they fly together" in glossary.time_note()
    assert "fly one round together" in glossary.answers()["fleet"]["text"]
