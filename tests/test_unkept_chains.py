"""#505: stage 1 pools every character's slots, so it can plan a factory chain no one character can hold. Stage 2 then
drops that factory or runs it slower and its slots can stay empty, so a goal that weighs trips less could earn less.
`optimizer.plan` then plans again without those chains and keeps whichever plan is worth more at the goal.
Offline, fictional systems, characters and items only."""
from __future__ import annotations

from astracore.modules.pi.planner import optimizer
from astracore.modules.pi.settings import Settings

from test_planner import CHARS, PRICES, TEMPLATES, _area, pi  # noqa: F401 (fixture)


def _res(isk, cut=()):
    return {"totals": {"isk_per_day": isk, "colonies": 0}, "colonies": [], "characters": [], "_cut": list(cut)}


def _stub(monkeypatch, *results):
    calls = []

    def once(*args, drop=frozenset()):
        calls.append(set(drop))
        return dict(results[len(calls) - 1])
    monkeypatch.setattr(optimizer, "_plan_once", once)
    return calls


def _plan(effort=100):
    area = _area()
    return optimizer.plan(None, Settings(effort=effort), area, {}, CHARS, PRICES, TEMPLATES)


def test_a_plan_whose_chains_all_held_is_solved_once(monkeypatch):
    calls = _stub(monkeypatch, _res(100))
    assert _plan()["totals"]["isk_per_day"] == 100 and calls == [set()]


def test_without_the_chains_it_couldnt_keep_the_better_plan_wins(monkeypatch):
    calls = _stub(monkeypatch, _res(100, ["Coolant"]), _res(130))
    res = _plan()
    assert res["totals"]["isk_per_day"] == 130 and "_cut" not in res
    assert calls == [set(), {"coolant"}]


def test_the_first_plan_stays_when_dropping_its_chains_earns_less(monkeypatch):
    _stub(monkeypatch, _res(100, ["Coolant"]), _res(90))
    assert _plan()["totals"]["isk_per_day"] == 100


def test_it_plans_again_at_most_the_retry_limit(monkeypatch):
    calls = _stub(monkeypatch, _res(100, ["Coolant"]), _res(110, ["Biocells"]), _res(120, ["Coolant"]))
    assert _plan()["totals"]["isk_per_day"] == (110 if optimizer.PLAN_RETRIES == 1 else 120)
    assert len(calls) == 1 + optimizer.PLAN_RETRIES and calls[1] == {"coolant"}


def test_an_error_keeps_the_first_plan(monkeypatch):
    _stub(monkeypatch, _res(100, ["Coolant"]), {"error": "No plan"})
    assert _plan()["totals"]["isk_per_day"] == 100


def test_dropped_products_leave_out_only_their_factories(pi):
    area = _area()
    systems = {int(k): v for k, v in area["systems"].items()}
    s = Settings(hub_system="HUB", max_jumps=2, max_systems=0, effort=100, max_tier=2, cross_character=True)
    chars = [{"character_id": i, "name": f"Fictional pilot {i}", "slots": 3, "ccu_level": 5, "colonies": []}
             for i in (1, 2)]
    prices = {**PRICES, 2329: 400000.0}    # factories very attractive
    free = optimizer._plan_once(pi, s, area, systems, chars, prices, TEMPLATES)
    made = {c["product"] for c in free.get("colonies", []) if c["kind"] == "factory"}
    assert "error" not in free and made, free
    without = optimizer._plan_once(pi, s, area, systems, chars, prices, TEMPLATES,
                                   drop=frozenset(n.lower() for n in made))
    assert "error" not in without and without["colonies"]
    assert not {c["product"] for c in without["colonies"] if c["kind"] == "factory"} & made
    assert without["never_produce"] == free["never_produce"] == []     # the pilot's own list stays as it was
