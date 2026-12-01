"""Travel as effort: each character's visit round (a stop per system it visits, every gate jump from the drop-off)
is weighed in the solve and counted in the time estimate. Extractors restart from anywhere, so a round happens only to
move goods through a customs office: for each batch, or sooner when a colony's storage fills or a factory needs
restocking. Offline, fictional systems and items only."""
from __future__ import annotations

import pytest

from astracore.modules.pi import glossary
from astracore.modules.pi.planner import compare, notices, optimizer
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


def test_visits_follow_the_batches_and_the_storage_never_the_logins():
    assert compare.visit_every_days(Settings(cycle_days=1, ship_every_days=7)) == 7      # restarts from anywhere
    assert compare.visit_every_days(Settings(ship_every_days=28), [9.5, None, 30]) == 9.5   # storage fills first
    assert compare.visit_every_days(Settings(ship_every_days=7), [0.4]) == 1               # never more than daily
    daily, weekly = (time_weights(Settings(effort=50, cycle_days=c, ship_every_days=7)) for c in (1, 7))
    assert daily["isk_per_system"] == weekly["isk_per_system"] > 0
    monthly = time_weights(Settings(effort=50, cycle_days=3, ship_every_days=28))
    assert monthly["isk_per_system"] == pytest.approx(daily["isk_per_system"] / 4)
    assert daily["isk_per_jump"] / daily["isk_per_system"] == pytest.approx(
        compare.MIN_PER_JUMP / compare.MIN_PER_SYSTEM_VISIT)


def test_time_estimate_counts_every_character_stop_and_jump_each_round():
    totals = {"colonies": 6, "systems": 2, "system_visits": 4, "route_jumps": 10, "factories": 0,
              "restarts_per_week": 0, "m3_per_week": 0, "transfers": 0}
    s = Settings(cycle_days=1, ship_every_days=3.5)
    no_travel = compare.effort_minutes({**totals, "system_visits": 0, "route_jumps": 0}, s, 2)
    stop = compare.MIN_PER_SYSTEM_VISIT
    # two batches a week: 4 stops + 10 jumps x 1.5 min, each time; daily logins add no round
    assert compare.effort_minutes(totals, s, 2) - no_travel == pytest.approx(2 * (4 * stop + 10 * 1.5))
    # weekly figures (rounds_per_week) win over the per-round totals
    weekly = {**totals, "round_stops_per_week": 3, "round_jumps_per_week": 2}
    assert compare.effort_minutes(weekly, s, 2) - no_travel == pytest.approx(3 * stop + 2 * 1.5)
    # a plan saved before visits were counted: its systems, no jumps
    old = {k: v for k, v in totals.items() if k not in ("system_visits", "route_jumps")}
    assert compare.effort_minutes(old, s, 2) - no_travel == pytest.approx(2 * 2 * stop)


def test_a_character_whose_storage_fills_first_flies_its_round_more_often():
    res = {"colonies": [{"character_id": 1, "system": "A", "upkeep": {"fill_days": 2.0}},
                        {"character_id": 1, "system": "B", "upkeep": {"fill_days": 30.0}},
                        {"character_id": 2, "system": "A", "upkeep": {"fill_days": None}}],
           "characters": [{"character_id": 1, "route": {"round_trip_jumps": 4}},
                          {"character_id": 2, "route": {"round_trip_jumps": 2}}]}
    stops, jumps = compare.rounds_per_week(res, Settings(ship_every_days=7))
    # character 1 every 2 days (3.5 rounds a week, 2 systems, 4 jumps), character 2 once a week
    assert stops == pytest.approx(3.5 * 2 + 1) and jumps == pytest.approx(3.5 * 4 + 2)
    assert compare.rounds_per_week({"colonies": [{"character_id": 1}]}, Settings()) is None


def test_old_saved_plan_takes_its_jumps_from_the_character_routes():
    res = {"colonies": [{"character_id": 1, "system": "A"}, {"character_id": 2, "system": "B"}],
           "characters": [{"character_id": 1, "route": {"round_trip_jumps": 4}},
                          {"character_id": 2, "route": {"round_trip_jumps": 6}}, {"character_id": 3, "route": None}],
           "totals": {"colonies": 2, "systems": 2, "system_visits": 2}}
    assert compare.route_jumps(res) == 10
    facts = compare.plan_facts(res, Settings(cycle_days=7, ship_every_days=7))
    assert facts["route_jumps"] == 10 and facts["route_jumps_per_week"] == 10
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
    stops, jumps = compare.rounds_per_week(res, s)
    assert facts["minutes_per_week"] == compare.effort_minutes(
        {**res["totals"], "round_stops_per_week": stops, "round_jumps_per_week": jumps}, s, 1)
    assert res["characters"][0]["route"]["order"] == ["HUB", "NEAR"]
    # its round is as often as its colony needs: the batch, or sooner when the storage fills
    every = compare.visit_every_days(s, [res["colonies"][0]["upkeep"]["fill_days"]])
    assert jumps == pytest.approx(2 * 7 / every)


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
    return optimizer.Rounds(lambda a, b: 0 if a == b else far[tuple(sorted((a, b)))], 0, s or Settings())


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


def _stops(owner, instances, planets):
    return sum(len({planets[instances[i]["planet_id"]]["system_id"] for i, c in owner.items() if c == cid})
               for cid in set(owner.values()))


def test_teamwork_with_rounds_still_never_swaps_goods_and_stays_in_few_systems():
    # Two factories and their miners, interleaved over two systems: 10 colonies on 3 characters of 4 slots.
    setups = [_factory(), _factory()] + [_miner(item, 2000) for _ in range(4) for item in (FIBRE, GRIT)]
    planets = {100 + i: {"planet_id": 100 + i, "system_id": 1 + i % 2, "system": f"Fictional {1 + i % 2}"}
               for i in range(len(setups))}
    instances = [{"planet_id": 100 + i, "setup": st, "util": 1.0, "share": 0} for i, st in enumerate(setups)]
    owner, links = optimizer._assign_teamwork(FakePI(), instances, _chars(3, 4), planets, rounds=_rounds())
    assert len(owner) == len(setups)
    _no_swaps(_rows(owner, links))
    # 5 colonies a system need two characters there each: 4 character-system stops is the fewest possible
    assert _stops(owner, instances, planets) == 4
    assert all(x["util"] == 1.0 for x in instances)          # nothing lost to the reshuffle


def _bought_factories():
    """Eight factories that run on bought inputs alone, four planets in each of two systems."""
    planets = {pid: {"planet_id": pid, "system_id": sid, "system": f"Fictional {sid}"}
               for sid in (1, 2) for pid in range(100 * sid + 1, 100 * sid + 5)}
    instances = [{"planet_id": pid, "setup": _factory(), "util": 1.0, "share": 0} for pid in sorted(planets)]
    return instances, planets, {FIBRE: 8 * 4000.0, GRIT: 8 * 4000.0}


def test_factories_on_bought_inputs_gather_one_character_per_system():
    # Placed round-robin, two characters each hold two factories in both systems; no single swap saves a stop,
    # so the first swap that only gathers them is taken too. With or without teamwork: one system each.
    for assign in (optimizer._assign_teamwork, optimizer._assign_self_contained):
        instances, planets, pool = _bought_factories()
        owner, links = assign(FakePI(), instances, _chars(2, 4), planets, pool, _rounds())
        assert len(owner) == 8 and _stops(owner, instances, planets) == 2, assign.__name__
        assert not _rows(owner, links)


def test_time_help_explains_jumps_once():
    note = glossary.time_note()
    assert note.count("min per gate jump") == 1 and "min per jump" not in note
    assert "gate jump" in note and "two characters visit counts twice" in note


def _home_plan(pi, **kw):
    """One character with two slots and colonies only in its home system: no jumps, just the stop there."""
    area = {"systems": {"1": {"system_id": 1, "name": "HUB", "security": -0.6, "constellation_id": 1,
                              "constellation": "C", "planets": [_planet(11), _planet(12, "Gas")], "neighbours": []}}}
    s = Settings(hub_system="HUB", max_jumps=0, max_systems=0, max_tier=1, **kw)
    chars = [{"character_id": 1, "name": "Fictional pilot", "slots": 2, "ccu_level": 5, "colonies": []}]
    return optimizer.plan(pi, s, area, {1: area["systems"]["1"]}, chars, PRICES, TEMPLATES)


def test_daily_logins_alone_never_empty_a_plan(pi):
    # extractors restart from anywhere: logging in every day adds no rounds, so it doesn't price colonies out
    weekly, daily = (_home_plan(pi, effort=0, cycle_days=c, ship_every_days=7) for c in (7, 1))
    assert daily["colonies"] and len(daily["colonies"]) >= len(weekly["colonies"])


def test_slots_left_empty_by_daily_rounds_point_at_the_shipping_answer(pi):
    daily = _home_plan(pi, effort=0, ship_every_days=1)
    assert "error" not in daily, daily
    assert daily["colonies"] == []
    note = next(w for w in daily["warnings"] if w["code"] == "unused_slots")
    assert note["steps"] == ["batch", "goal"]
    assert "every day" in note["text"] and "Ship less often" in note["text"] and "max jumps" not in note["text"]
    # Max ISK doesn't weigh time: the same colonies are worth placing, and nothing is left for the notice
    assert len(_home_plan(pi, effort=100, ship_every_days=1)["colonies"]) == 2


def test_unused_slots_notice_names_the_rhythm_or_the_area():
    assert "every 3 days" in notices.unused_slots(2, 0, 6, 1, rounds_every=3.0)["text"]
    plain = notices.unused_slots(2, 0, 6, 1)
    assert plain["steps"] == ["area", "share", "goal"] and "rounds" not in plain["text"]
    # every planet in reach is taken: the room is the reason, not the trips
    full = notices.unused_slots(2, 0, 6, 1, planets=10, colonies=30, characters=3, rounds_every=3.0)
    assert full["steps"] == ["area"] and "room for only 30 colonies" in full["text"]
    # every planet holds the miners the pilot allows (#520: their setting, factories may still share)
    mined = notices.unused_slots(2, 0, 6, 1, planets=10, colonies=10, characters=3, rounds_every=3.0, miners=10)
    assert mined["steps"] == ["area", "share"] and "room for only 10 miners" in mined["text"]


def test_a_relaxed_answer_is_never_used_as_a_plan(pi, monkeypatch):
    import pulp
    prob = pulp.LpProblem("p", pulp.LpMaximize)
    whole, part = pulp.LpVariable("n", 0, 4, cat="Integer"), pulp.LpVariable("z", 0, 4)
    prob += whole + part
    whole.varValue, part.varValue = 2.0, 0.5
    assert optimizer.whole_solution(prob)                       # a continuous variable may be a fraction
    whole.varValue = 0.332                                       # a node-limited stop before any whole answer
    assert not optimizer.whole_solution(prob)
    whole.varValue = 2.0
    prob += -1e50 * part                                         # CBC's "no solution" objective
    assert not optimizer.whole_solution(prob)
    # in the plan: no whole answer is an honest error, never a fractional plan
    monkeypatch.setattr(optimizer, "whole_solution", lambda prob: False)
    res = _home_plan(pi, effort=100)
    assert res["error"] == optimizer.NO_WHOLE_PLAN and "colonies" not in res


def test_a_solve_that_hits_the_time_limit_says_so_once(pi, monkeypatch):
    assert not any(w["code"] == "solver_time" for w in _home_plan(pi, effort=100)["warnings"])
    monkeypatch.setattr(optimizer, "cbc_timed_out", lambda log: True)    # CBC's log says it stopped on time
    res = _home_plan(pi, effort=100)
    assert res["colonies"]                                                # still the best plan found
    notes = [w for w in res["warnings"] if w["code"] == "solver_time"]
    assert len(notes) == 1 and "ran out of time" in notes[0]["text"] and notes[0]["level"] == "info"


def test_a_slow_machine_alone_is_not_a_time_out(pi, monkeypatch):
    # Writing the model and starting CBC take wall-clock time too: only CBC's own result says it ran out of time.
    class SlowClock:   # every reading 100 s later than the last
        now = 0.0

        def time(self):
            SlowClock.now += 100.0
            return SlowClock.now
    monkeypatch.setattr(optimizer, "time", SlowClock())
    assert not any(w["code"] == "solver_time" for w in _home_plan(pi, effort=100)["warnings"])


def test_the_time_out_is_read_from_cbcs_log(tmp_path):
    log = tmp_path / "cbc.log"
    log.write_text("Cbc0010I After 1000 nodes\nResult - Stopped on time limit\n\nObjective value: 1.0\n")
    assert optimizer.cbc_timed_out(str(log))
    log.write_text("Result - Stopped on node limit\n")
    assert not optimizer.cbc_timed_out(str(log))
    log.write_text("Result - Optimal solution found\n")
    assert not optimizer.cbc_timed_out(str(log))
    assert not optimizer.cbc_timed_out(str(tmp_path / "missing.log"))


def test_one_character_reads_as_one():
    note = notices.unused_slots(3, 0, 6, 2, planets=4, colonies=4, characters=1)
    assert "your character can have one colony per planet" in note["guided"] and "1 character can" not in note["guided"]


def test_the_solve_charges_early_rounds_once_per_rhythm_like_the_estimate():
    # One system 3 jumps out, one character, 4 copies of one factory template there (one stage-1 count of 4), each
    # restocked every 3 days, batches every 7 days: one early round per rhythm, not one per copy.
    import pulp
    s = Settings(cycle_days=3, ship_every_days=7, effort=50)
    w = time_weights(s)
    sid, dist, copies, fill = 1, 3, 4, 3.0
    prob = pulp.LpProblem("p", pulp.LpMinimize)
    n = pulp.LpVariable("n", lowBound=copies, upBound=copies, cat="Integer")
    y = {sid: pulp.LpVariable("y", cat="Binary")}
    prob += y[sid] == 1                                          # the system is used
    rate = 1 / compare.visit_every_days(s, [fill]) - 1 / compare.visit_every_days(s)
    travel, _ = optimizer._travel(prob, w, {sid: dist}, {sid: {"planets": []}}, y, {}, {sid: [n]},
                               {sid: [(rate, n)]}, n_chars=1, max_slots=10, per_planet=1)
    prob += travel
    prob.solve(pulp.PULP_CBC_CMD(msg=False))
    res = {"colonies": [{"character_id": 7, "system": "Fictional", "upkeep": {"fill_days": fill}}] * copies,
           "characters": [{"character_id": 7, "route": {"round_trip_jumps": 2 * dist}}]}
    stops, jumps = compare.rounds_per_week(res, s)
    assert pulp.value(travel) == pytest.approx(w["isk_per_minute"] * compare.travel_minutes(stops, jumps) / 7, rel=1e-6)
