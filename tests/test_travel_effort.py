"""Travel as effort: each character's visit round (a stop per system it visits, every gate jump from the drop-off)
is weighed in the solve and counted in the time estimate, once per visit, not once per shipment. Offline, fictional
systems and items only."""
from __future__ import annotations

import pytest

from astracore.modules.pi import glossary
from astracore.modules.pi.planner import compare, optimizer
from astracore.modules.pi.settings import Settings, time_weights

from test_planner import PRICES, TEMPLATES, pi  # noqa: F401 (fixture)
from test_teamwork_transfers import FakePI, _chars, _factory, _miner, _no_swaps, _rows, FIBRE, GRIT


def _planet(pid, t="Barren"):
    return {"planet_id": pid, "name": f"P{pid}", "type": t, "type_id": 0}


def _line_area():
    """HUB - NEAR - MID - FAR in a line; NEAR (1 jump) and FAR (3 jumps) each have one identical planet."""
    def system(sid, name, planets, neighbours):
        return {"system_id": sid, "name": name, "security": -0.6, "constellation_id": 1, "constellation": "C",
                "planets": planets, "neighbours": neighbours}
    return {"systems": {
        "1": system(1, "HUB", [], [4]),
        "2": system(2, "FAR", [_planet(21)], [3]),
        "3": system(3, "MID", [], [4, 2]),
        "4": system(4, "NEAR", [_planet(41)], [1, 3]),
    }}


def _line_plan(pi, effort):
    s = Settings(hub_system="HUB", max_jumps=3, max_systems=0, effort=effort, max_tier=1, cycle_days=3)
    area = _line_area()
    chars = [{"character_id": 1, "name": "Fictional pilot", "slots": 1, "ccu_level": 5, "colonies": []}]
    prices = {t: 20 * v for t, v in PRICES.items()}     # a miner pays for its round at any goal
    return s, optimizer.plan(pi, s, area, {int(k): v for k, v in area["systems"].items()}, chars, prices, TEMPLATES)


def test_visit_cadence_is_the_extractor_cycle_not_the_shipping_interval():
    assert compare.visit_every_days(Settings(cycle_days=3, ship_every_days=28)) == 3
    assert compare.visit_every_days({"cycle_days": 0.5}) == 1          # never more than once a day
    weekly, monthly = (time_weights(Settings(effort=50, cycle_days=3, ship_every_days=d)) for d in (7, 28))
    assert weekly["isk_per_system"] == monthly["isk_per_system"] > 0
    assert weekly["isk_per_jump"] == monthly["isk_per_jump"] > 0
    assert weekly["isk_per_jump"] / weekly["isk_per_system"] == pytest.approx(
        compare.MIN_PER_JUMP / compare.MIN_PER_SYSTEM_VISIT)


def test_time_estimate_counts_every_character_stop_and_jump_each_visit():
    totals = {"colonies": 6, "systems": 2, "system_visits": 4, "route_jumps": 10, "factories": 0,
              "restarts_per_week": 0, "m3_per_week": 0, "transfers": 0}
    s = Settings(cycle_days=3.5, ship_every_days=7)
    no_travel = compare.effort_minutes({**totals, "system_visits": 0, "route_jumps": 0}, s, 2)
    # two visits a week: 4 stops x 5 min + 10 jumps x 1.5 min, each time
    assert compare.effort_minutes(totals, s, 2) - no_travel == pytest.approx(2 * (4 * 5 + 10 * 1.5))
    # shipping less often doesn't make the rounds shorter or rarer
    rare = Settings(cycle_days=3.5, ship_every_days=28)
    assert (compare.effort_minutes(totals, rare, 2) - compare.effort_minutes(
        {**totals, "system_visits": 0, "route_jumps": 0}, rare, 2)) == pytest.approx(2 * (4 * 5 + 10 * 1.5))
    # a plan saved before visits were counted: its systems, no jumps
    old = {k: v for k, v in totals.items() if k not in ("system_visits", "route_jumps")}
    assert compare.effort_minutes(old, s, 2) - no_travel == pytest.approx(2 * 2 * 5)


def test_old_saved_plan_takes_its_jumps_from_the_character_routes():
    res = {"colonies": [{"character_id": 1, "system": "A"}, {"character_id": 2, "system": "B"}],
           "characters": [{"character_id": 1, "route": {"round_trip_jumps": 4}},
                          {"character_id": 2, "route": {"round_trip_jumps": 6}}, {"character_id": 3, "route": None}],
           "totals": {"colonies": 2, "systems": 2, "system_visits": 2}}
    assert compare.route_jumps(res) == 10
    facts = compare.plan_facts(res, Settings(cycle_days=7, ship_every_days=7))
    assert facts["route_jumps"] == 10
    assert facts["minutes_per_week"] == compare.effort_minutes({**res["totals"], "route_jumps": 10},
                                                               Settings(cycle_days=7, ship_every_days=7), 2)
    assert compare.route_jumps({**res, "totals": {**res["totals"], "route_jumps": 3}}) == 3


def test_a_far_system_costs_its_jumps_and_a_near_one_wins(pi):
    s, res = _line_plan(pi, effort=50)
    assert "error" not in res, res
    assert [c["system"] for c in res["colonies"]] == ["NEAR"]
    assert res["totals"]["route_jumps"] == 2 and res["totals"]["system_visits"] == 1
    facts = compare.plan_facts(res, s)
    assert facts["route_jumps"] == 2
    assert facts["minutes_per_week"] == compare.effort_minutes(res["totals"], s, 1)
    assert res["characters"][0]["route"]["order"] == ["HUB", "NEAR"]


def _two_systems():
    """Four miners on four planets: two in system 1, two in system 2, interleaved over two characters."""
    planets = {pid: {"planet_id": pid, "system_id": sid, "system": f"Fictional {sid}"}
               for pid, sid in ((101, 1), (102, 1), (201, 2), (202, 2))}
    instances = [{"planet_id": pid, "setup": _miner(FIBRE, 1000), "util": 1.0, "share": 0}
                 for pid in (101, 201, 102, 202)]
    return instances, planets


def _rounds(s=None):
    # system 1 is one jump from the drop-off (0), system 2 two jumps, and they are a jump apart
    far = {(0, 1): 1, (0, 2): 2, (1, 2): 1}
    return optimizer.Rounds(lambda a, b: 0 if a == b else far[tuple(sorted((a, b)))], 0, s or Settings(cycle_days=3))


def test_tighten_keeps_each_character_in_one_system():
    instances, planets = _two_systems()
    sl = optimizer._Slots(instances, _chars(2, 2), planets)
    for i, cid in enumerate((1, 1, 2, 2)):      # each character gets one colony in each system
        sl.place(i, cid)
    assert all(len(sl.systems_of[c]) == 2 for c in (1, 2))
    optimizer._tighten(sl, _rounds())
    assert sorted(len(sl.systems_of[c]) for c in (1, 2)) == [1, 1]
    assert {sl.owner[0], sl.owner[2]} != {1, 2}      # system 1's colonies share a character


def test_tighten_never_moves_a_colony_that_already_exists():
    instances, planets = _two_systems()
    sl = optimizer._Slots(instances, _chars(2, 2), planets)
    for i, cid in enumerate((1, 1, 2, 2)):
        sl.place(i, cid)
    sl.kept = {0, 1, 2, 3}
    optimizer._tighten(sl, _rounds())
    assert sl.owner == {0: 1, 1: 1, 2: 2, 3: 2}


def test_tighten_moves_to_a_free_slot_when_that_saves_a_round():
    instances, planets = _two_systems()
    sl = optimizer._Slots(instances[:3], _chars(2, 3), planets)
    sl.place(0, 1)          # character 1: system 1 (2 jumps there and back)
    sl.place(1, 2)          # character 2: system 2 ...
    sl.place(2, 2)          # ... and system 1 (4 jumps): 3 stops, 6 jumps in all
    optimizer._tighten(sl, _rounds())
    # one round through both systems: 2 stops and 4 jumps
    assert len(set(sl.owner.values())) == 1 and sl.free[sl.owner[0]] == 0


def test_teamwork_with_rounds_still_never_swaps_goods_and_spreads_less():
    # Two factories and their miners over two systems: the factories' characters stay put, the rest tighten up.
    setups = [_factory(), _factory()] + [_miner(item, 2000) for _ in range(4) for item in (FIBRE, GRIT)]
    planets = {100 + i: {"planet_id": 100 + i, "system_id": 1 + i % 2, "system": f"Fictional {1 + i % 2}"}
               for i in range(len(setups))}

    def assign(rounds):
        instances = [{"planet_id": 100 + i, "setup": st, "util": 1.0, "share": 0} for i, st in enumerate(setups)]
        owner, links = optimizer._assign_teamwork(FakePI(), instances, _chars(3, 4), planets, rounds=rounds)
        stops = sum(len({planets[instances[i]["planet_id"]]["system_id"] for i, c in owner.items() if c == cid})
                    for cid in set(owner.values()))
        return owner, links, stops

    owner, links, stops = assign(_rounds())
    plain_owner, _, plain_stops = assign(None)
    assert len(owner) == len(plain_owner) == len(setups)
    _no_swaps(_rows(owner, links))
    assert stops <= plain_stops


def test_time_help_explains_jumps_once():
    note = glossary.time_note()
    assert note.count("min per gate jump") == 1 and "min per jump" not in note
    assert "gate jump" in note and "two characters visit counts twice" in note
