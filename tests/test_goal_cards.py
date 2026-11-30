"""The Advanced page's "Compare the three goals": each card shows the plan that clicking it loads, also when the
market-demand check counts a product lower than the solve did (#478)."""
import copy
import time

import pytest

import astracore.app  # noqa: F401 - initialize Python 3.9 module locks before asyncio.run
from astracore.core.solvegate import SolveGate
from astracore.modules.pi import routes, service, store
from astracore.modules.pi.planner import optimizer
from test_core import browser, csrf, eve, me, new_id, sso_login  # noqa: F401
from test_demand import _ctx
from test_planner import pi  # noqa: F401


@pytest.fixture
def thin_market_pilot(browser, eve, pi, monkeypatch):  # noqa: F811
    """A fictional pilot whose miners-only plan sells Biofuels into a thin Jita book (the demand check walks it
    about 15% below the quote), every other product into deep books."""
    client = browser()
    sso_login(client, eve, new_id(), 'Fictional goal pilot')
    pid = me(client)
    gate = SolveGate()
    from astracore.core import solvegate
    monkeypatch.setattr(solvegate, 'GATE', gate)
    monkeypatch.setattr(routes, 'GATE', gate)
    monkeypatch.setattr(service, 'GATE', gate)
    now = time.time()
    monkeypatch.setattr(service, 'data_stamp', lambda profile: (profile, store.plan_generation(profile), 'fictional'))
    monkeypatch.setattr(service.prices, 'cached', lambda: {'at': now, 'failed': 0})
    monkeypatch.setattr(service.prices, 'history_cached', lambda: {'at': now})
    base = _ctx(pi, [[2000.0, 500], [1700.0, 10_000_000]])

    async def context(profile, settings, **kwargs):
        ctx = copy.copy(base)
        ctx.update(s=copy.deepcopy(settings), solve_s=copy.deepcopy(settings))
        return ctx
    monkeypatch.setattr(service, 'planning_context', context)
    store.save_settings(pid, copy.deepcopy(base["s"]))
    return client, pid, base


def test_each_goal_card_shows_the_plan_it_loads_after_a_demand_cut(thin_market_pilot):
    client, pid, base = thin_market_pilot
    headers = {'X-CSRF-Token': csrf(client)}
    cards = client.post('/pi/api/alternatives', json={'base': {}}, headers=headers).json()
    assert [c['effort'] for c in cards if not c.get('dominated')]
    cut = False
    for card in cards:
        if card.get('dominated') or card.get('error'):
            continue
        loaded = client.post('/pi/api/preview', json={'settings': {'effort': card['effort']}, 'baseline': {}},
                             headers=headers).json()
        assert card['totals'] == loaded['totals']                       # the card is the plan it loads
        replan = [w for w in loaded['warnings'] if isinstance(w, dict) and w.get('code') == 'replan']
        if replan:
            cut = True
            # the solve alone (what the cards used to show) counts the thin product at its quote: more ISK
            s = copy.deepcopy(base['s'])
            s.effort = card['effort']
            raw = optimizer.plan(base['pi'], s, base['area'], base['systems'], base['chars'], base['values'],
                                 base['tpl'], base['overrides'], base['head_yield'])
            assert raw['totals']['isk_per_day'] > loaded['totals']['isk_per_day']
    assert cut                                                          # the case this guards really happened


def test_goal_cards_reuse_the_plan_cache(thin_market_pilot, monkeypatch):
    """Clicking a card loads its cached plan: no new solve."""
    client, pid, base = thin_market_pilot
    headers = {'X-CSRF-Token': csrf(client)}
    client.post('/pi/api/alternatives', json={'base': {}}, headers=headers)
    calls = []
    real = service.run_plan
    monkeypatch.setattr(service, 'run_plan', lambda ctx, **kw: calls.append(1) or real(ctx, **kw))
    for effort in (0, 50, 100):
        assert client.post('/pi/api/preview', json={'settings': {'effort': effort}, 'baseline': {}},
                           headers=headers).status_code == 200
    assert calls == []
