"""#452: a routine market-data refresh no longer throws every cached plan away.

Plans are cached on the pilot's own data and settings; each carries the market snapshot it was priced with. The
plan result only ever uses a current plan; answer cards may show the previous one at once, labelled, while it is
planned again at low priority. Pilot, override and admin changes still invalidate at once."""
import asyncio
import json
import threading
import time
from types import SimpleNamespace

import pytest

import astracore.app  # noqa: F401 - initialize Python 3.9 module locks before asyncio.run
from astracore.core import solvegate
from astracore.core.solvegate import SolveGate
from astracore.modules.pi import routes, service, store
from astracore.modules.pi.settings import Settings
from test_core import browser, csrf, eve, me, new_id, sso_login  # noqa: F401


@pytest.fixture
def market(browser, eve, monkeypatch):
    client = browser()
    sso_login(client, eve, new_id(), 'Fictional refresh pilot')
    pid = me(client)
    now = time.time()
    m = {'books': now - 60, 'history': now - 3600, 'routes': now - 7200, 'price': 100}
    gate = SolveGate()
    for module in (solvegate, routes, service):
        monkeypatch.setattr(module, 'GATE', gate)
    monkeypatch.setattr(service.prices, 'cached', lambda: {'at': m['books'], 'failed': 0, 'books': {}})
    monkeypatch.setattr(service.prices, 'history_cached', lambda: {'at': m['history'], 'markets': {}})
    monkeypatch.setattr(service.carrier, 'routes_info', lambda: {'at': m['routes'], 'live': True})
    monkeypatch.setattr(service, 'REFRESH_POLL', 0.01)
    calls = []

    async def context(profile, settings, **kwargs):
        return {'s': settings, 'solve_s': settings, 'books_at': m['books'], 'history_at': m['history'],
                'routes_at': m['routes'], 'price': m['price']}

    def run(ctx, **kwargs):
        calls.append((ctx['s'].cycle_days, ctx['price']))
        return {'totals': {'isk_per_day': ctx['price'] * ctx['s'].cycle_days}}

    monkeypatch.setattr(service, 'planning_context', context)
    monkeypatch.setattr(service, 'run_plan', run)
    monkeypatch.setattr(service, 'whatif_summary', lambda res, s=None: {'totals': res['totals']})
    settings = Settings(auto_area=False, selected_constellations=[1], cycle_days=1)
    store.save_settings(pid, settings)

    def refresh(price):
        """A routine order-book refresh with new prices."""
        m['books'] = time.time()
        m['price'] = price
    return SimpleNamespace(client=client, pid=pid, gate=gate, calls=calls, settings=settings, m=m, refresh=refresh)


def solve(env, **kwargs):
    return asyncio.run(service.solve(env.pid, env.settings, **kwargs))


def test_the_cache_key_no_longer_changes_with_a_price_refresh_but_the_stamp_does(market):
    key, stamp = service.plan_key(market.pid, market.settings), service.fallback_stamp(market.pid)
    market.refresh(120)
    assert service.plan_key(market.pid, market.settings) == key
    assert service.fallback_stamp(market.pid) != stamp
    market.m['history'] = time.time()
    market.m['routes'] = time.time()
    assert service.plan_key(market.pid, market.settings) == key


def test_the_plan_result_is_always_planned_with_the_latest_prices(market):
    first = solve(market)
    assert first['totals']['isk_per_day'] == 100 and service.is_current(market.pid, first)
    assert solve(market) is first and len(market.calls) == 1          # cached while nothing changed
    market.refresh(120)
    assert not service.is_current(market.pid, first)
    again = solve(market)
    assert again['totals']['isk_per_day'] == 120 and service.is_current(market.pid, again)
    assert again['priced']['books_at'] == market.m['books']
    assert len(market.calls) == 2


def test_cards_show_the_previous_plan_at_once_and_it_is_planned_again_at_low_priority(market):
    first = solve(market)
    market.refresh(120)
    stale = solve(market, allow_stale=True)
    assert stale is first and not service.is_current(market.pid, stale)
    assert len(market.calls) == 1                                     # no solve on the pilot's request
    fresh = asyncio.run(service.refresh_plan(market.pid, market.settings, lambda: True, time.monotonic() + 5))
    assert fresh['totals']['isk_per_day'] == 120 and service.is_current(market.pid, fresh)
    assert solve(market, allow_stale=True) is fresh                   # it replaced the outdated plan in the cache


def test_pilot_and_admin_changes_still_invalidate_at_once_even_for_cards(market):
    solve(market)
    store.set_planet_override(market.pid, 40000001, 1.5)
    assert solve(market, allow_stale=True)['totals']['isk_per_day'] == 100
    assert len(market.calls) == 2                                     # planned again, never served stale
    store.save_admin_settings({'solver_time_limit': 7})
    solve(market, allow_stale=True)
    assert len(market.calls) == 3


def test_plans_on_prices_too_old_are_never_shown_even_as_stale_cards(market):
    market.m['books'] = time.time() - service.STALE_MAX_AGE - 60
    solve(market)
    market.refresh(120)
    card = solve(market, allow_stale=True)
    assert card['totals']['isk_per_day'] == 120 and service.is_current(market.pid, card)


def test_a_refresh_while_the_context_is_built_never_labels_the_plan_current(market, monkeypatch):
    original = service.planning_context

    async def racing(profile, settings, **kwargs):
        ctx = await original(profile, settings, **kwargs)
        market.m['books'] = time.time() + 1                           # the books refreshed after they were read
        return ctx

    monkeypatch.setattr(service, 'planning_context', racing)
    with pytest.raises(service.PlanningDataChanged):
        solve(market)
    card = solve(market, allow_stale=True)                             # a card may show it, labelled
    assert not service.is_current(market.pid, card)


def test_background_refresh_only_takes_a_slot_nobody_waits_for(market, monkeypatch):
    solve(market)
    market.refresh(120)
    monkeypatch.setattr(market.gate, 'idle', lambda: False)
    assert asyncio.run(service.refresh_plan(market.pid, market.settings, lambda: True, time.monotonic() + 0.05)) is None
    assert len(market.calls) == 1
    assert asyncio.run(service.refresh_plan(market.pid, market.settings, lambda: False, time.monotonic() + 5)) is None


def stream(env, options):
    response = env.client.post('/pi/api/whatif', json={'base': json.loads(env.settings.to_json()), 'options': options,
                               'stream': True}, headers={'X-CSRF-Token': csrf(env.client)})
    assert response.status_code == 200, response.text
    return [json.loads(line) for line in response.text.splitlines() if line]


OPTIONS = [{'id': d, 'patch': {'cycle_days': d}} for d in (1, 2)]


def test_the_comparison_stream_sends_stale_cards_then_ready_then_current_ones(market):
    events = stream(market, OPTIONS)
    assert not any('ready' in e for e in events)                      # nothing stale: as before
    assert sorted(e['card']['totals']['isk_per_day'] for e in events if 'card' in e) == [100, 200]   # cards arrive as solved
    market.refresh(120)
    events = stream(market, OPTIONS)
    kinds = [next(iter(k for k in e if k in ('card', 'ready', 'done', 'queue'))) for e in events]
    assert kinds.index('ready') == 2 and kinds[-1] == 'done'
    first = [e['card'] for e in events[:kinds.index('ready')] if 'card' in e]
    assert sorted((c['totals']['isk_per_day'], c['stale'], c['refreshing']) for c in first) == [(100, True, True), (200, True, True)]
    assert all(c['priced_at'] < market.m['books'] for c in first)
    after = [e['card'] for e in events[kinds.index('ready'):] if 'card' in e]
    assert sorted((c['id'], c['totals']['isk_per_day']) for c in after) == [(1, 120), (2, 240)]
    assert not any(c.get('stale') for c in after)
    assert stream(market, OPTIONS)[-1] == {'done': True}
    assert len(market.calls) == 4


def test_stale_cards_say_so_when_a_busy_planner_cannot_update_them(market, monkeypatch):
    stream(market, OPTIONS)
    market.refresh(120)
    monkeypatch.setattr(market.gate, 'idle', lambda: False)
    monkeypatch.setattr(routes, 'REFRESH_PATIENCE', 0.05)
    events = stream(market, OPTIONS)
    last = {e['card']['id']: e['card'] for e in events if 'card' in e}
    assert all(c['stale'] and c['refreshing'] is False for c in last.values())
    assert events[-1] == {'done': True}


def test_the_saved_plan_result_is_never_the_stale_card(market):
    stream(market, OPTIONS)
    market.refresh(120)
    response = market.client.post('/pi/api/suggest', json=json.loads(market.settings.to_json()),
                                  headers={'X-CSRF-Token': csrf(market.client)})
    # The plan result plans with the new prices (here the fake plan has no colonies, so it can't be saved,
    # but its figures must be the current ones).
    assert response.status_code == 200, response.text
    assert response.json()['totals']['isk_per_day'] == 120


def test_gate_accept_replans_a_rejected_entry_and_a_rejected_shared_solve():
    gate = SolveGate()
    gate.remember('k', {'v': 1})

    async def main():
        assert (await gate.cached('k', lambda: {'v': 2}))['v'] == 1
        assert (await gate.cached('k', lambda: {'v': 2}, accept=lambda r: r['v'] == 2))['v'] == 2
        assert not await gate.warm('k', lambda: {'v': 3}, accept=lambda r: r['v'] >= 2)
        assert await gate.warm('k', lambda: {'v': 3}, accept=lambda r: r['v'] == 3)
        assert gate.get_cached('k')['v'] == 3
        # a waiter that rejects the shared result solves again instead of returning it
        started = threading.Event()

        def blocking():
            started.set()
            time.sleep(0.05)
            return {'v': 4}

        first = asyncio.create_task(gate.cached('j', blocking))
        while not started.is_set():
            await asyncio.sleep(0.001)
        second = await gate.cached('j', lambda: {'v': 5}, accept=lambda r: r['v'] == 5)
        assert (await first)['v'] == 4 and second['v'] == 5
    asyncio.run(main())
