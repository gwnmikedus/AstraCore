"""When the search for an answer gives up, the plan comes from a lower tier instead of an error or a worse plan."""
from astracore.modules.pi.planner import notices, optimizer
from astracore.modules.pi.settings import Settings


def fake_plans(monkeypatch, by_tier):
    calls = []

    def plan_once(pi, s, *rest, drop=frozenset()):
        calls.append(int(s.max_tier))
        res = by_tier[int(s.max_tier)]
        return {**res, "warnings": list(res.get("warnings", [])),
                **({"tier_need": dict(res["tier_need"])} if "tier_need" in res else {})}
    monkeypatch.setattr(optimizer, "_plan_once", plan_once)
    monkeypatch.setattr("astracore.modules.pi.planner.areas.utility", lambda res, s: res["totals"]["isk_per_day"])
    return calls


def plan(s):
    return optimizer.plan(None, s, {}, {}, [], {}, [])


def ok(isk, *, timed_out=False):
    keep = notices.note("keep_tier", "You use a P3 yourself, but it is above the tier this plan allows.")
    return {"totals": {"isk_per_day": isk}, "tier_need": {"allowed": 0, "used": 1},
            "warnings": [keep] + ([notices.solver_timed_out()] if timed_out else [])}


def test_no_whole_plan_falls_back_to_the_next_tier_that_finishes(monkeypatch):
    calls = fake_plans(monkeypatch, {4: {"error": optimizer.NO_WHOLE_PLAN}, 3: ok(200, timed_out=True), 2: ok(215), 1: ok(100)})
    res = plan(Settings(max_tier=4))
    assert res["totals"]["isk_per_day"] == 215 and calls == [4, 3, 2]   # P2 finished: P1 is a plan it weighed
    assert [w["code"] for w in res["warnings"]] == ["lower_tier"]   # no keep_tier note naming the lower tier
    assert "up to P4" in res["warnings"][0]["text"] and "up to P2" in res["warnings"][0]["text"]
    assert res["tier_need"]["allowed"] == 4 and res["tier_need"]["fallback"] == 2


def test_a_timed_out_plan_is_kept_when_it_beats_the_lower_tier(monkeypatch):
    calls = fake_plans(monkeypatch, {4: ok(300, timed_out=True), 3: ok(250)})
    res = plan(Settings(max_tier=4))
    assert res["totals"]["isk_per_day"] == 300 and calls == [4, 3]
    assert [w["code"] for w in res["warnings"]] == ["keep_tier", "solver_time"]


def test_a_finished_search_plans_once(monkeypatch):
    calls = fake_plans(monkeypatch, {4: ok(300)})
    assert plan(Settings(max_tier=4))["totals"]["isk_per_day"] == 300 and calls == [4]


def test_an_infeasible_answer_is_not_planned_again_at_every_tier(monkeypatch):
    calls = fake_plans(monkeypatch, {4: {"error": "Solver: Infeasible"}})
    assert plan(Settings(max_tier=4))["error"] == "Solver: Infeasible" and calls == [4]
