"""#361: qualified fallback snapshots preserve the requested permissions across later questions."""
import asyncio
import copy
import json
import threading
import time

import pytest

import astracore.app  # noqa: F401 - initialize Python 3.9 module locks before asyncio.run
from astracore import db
from astracore.core.solvegate import SolveGate, Superseded
from astracore.modules.pi import routes, service, store
from astracore.modules.pi.settings import Settings
from test_core import browser, csrf, eve, me, new_id, sso_login  # noqa: F401
from test_planner import CHARS, _plan, pi  # noqa: F401
from test_market_inputs import PI as P4_DATA, P4, INPUT_COST, METADATA, scenario
from astracore.modules.pi.planner import optimizer

TIERS = [{'id': n, 'patch': {'max_tier': n}} for n in (1, 4)]


def synthetic_plan(settings, pi_data, character_id):
    """Controlled bounded-solver gap first; real P4 optimizer after buying is allowed."""
    if settings.buy_inputs:
        ss, area, systems, chars = scenario()
        for name, value in json.loads(settings.solve_json()).items():
            setattr(ss, name, value)
        ss.hub_system = 'Fictional system 1'
        chars[0]['character_id'] = character_id
        return optimizer.plan(P4_DATA, ss, area, systems, chars, {P4: 2_000_000}, METADATA['templates'],
                              head_yield=3000, buy=INPUT_COST)
    chars = [dict(CHARS[0], character_id=character_id)]
    result = _plan(pi_data, chars=chars, max_tier=1)
    if settings.max_tier > 1:
        # Simulate the inferior wide solve which #232 corrects, without relying on machine timing.
        result['totals']['isk_per_day'] *= 0.9
    return result


@pytest.fixture
def setup_comparison(browser, eve, pi, monkeypatch):
    client = browser()
    cid = new_id()
    sso_login(client, eve, cid, 'Fictional fallback pilot')
    pid = me(client)
    now = time.time()
    version = {'value': 1}
    gate = SolveGate()
    from astracore.core import solvegate
    monkeypatch.setattr(solvegate, 'GATE', gate)
    monkeypatch.setattr(routes, 'GATE', gate)
    monkeypatch.setattr(service, 'GATE', gate)
    monkeypatch.setattr(service, 'data_stamp', lambda profile: (profile, store.plan_generation(profile), version['value']))
    monkeypatch.setattr(service.prices, 'cached', lambda: {'at': now, 'failed': 0})
    monkeypatch.setattr(service.prices, 'history_cached', lambda: {'at': now})
    calls = []

    async def context(profile, settings, **kwargs):
        return {'s': settings, 'solve_s': settings}

    def run(context, **kwargs):
        settings = context['s']
        calls.append(settings.solve_json())
        return synthetic_plan(settings, pi, cid)

    monkeypatch.setattr(service, 'planning_context', context)
    monkeypatch.setattr(service, 'run_plan', run)
    settings = Settings(max_tier=4, buy_inputs=False, auto_area=False, selected_constellations=[1],
                        effort=100, hour_isk=0, max_jumps=1, max_systems=1, cycle_days=1)
    store.save_settings(pid, settings)
    return client, pid, settings, gate, calls, version


def comparison(client, settings, options=TIERS, stream=False):
    base = json.loads(settings.to_json())
    if options is TIERS:
        base['max_tier'] = 1   # the pilot is on Up to P1 and previews Up to P4: the current answer never borrows
    response = client.post('/pi/api/whatif', json={'base': base,
                           'options': options, 'stream': stream}, headers={'X-CSRF-Token': csrf(client)})
    assert response.status_code == 200, response.text
    if stream:
        events = [json.loads(line) for line in response.text.splitlines()]
        return [event['card'] for event in events if 'card' in event]
    return response.json()


def test_p4_fallback_survives_continue_replay_and_buying_enables_real_factories(setup_comparison):
    client, pid, settings, gate, calls, _ = setup_comparison
    cards = comparison(client, settings)
    p4 = next(card for card in cards if card['id'] == 4)
    assert p4['same_as'] == 1 and p4['tier_need']['allowed'] == 4
    assert p4['totals']['factories'] == 0
    assert '_comparison_stamp' not in p4
    response = client.post('/pi/api/save', json={'max_tier': 4, 'answered': ['tier'], 'guide_step': 4},
                           headers={'X-CSRF-Token': csrf(client)})
    assert response.status_code == 200 and store.load_settings(pid).max_tier == 4
    before = len(calls)
    gate.clear()  # simulate a restart/eviction: durable replay must not call the bounded solver again
    result = asyncio.run(service.solve(pid))
    assert len(calls) == before and result['totals'] == p4['totals']
    assert result['tier_need']['allowed'] == 4
    displayed = client.post('/pi/api/suggest', json={}, headers={'X-CSRF-Token': csrf(client)}).json()
    saved = client.post('/pi/api/plans', json={'result_id': displayed['result_id'], 'label': 'Requested P4'},
                        headers={'X-CSRF-Token': csrf(client)})
    assert saved.status_code == 200, saved.text
    snapshot = store.get_plan_run(pid, saved.json()['id'])
    assert snapshot['settings']['max_tier'] == 4
    assert snapshot['result']['colonies'] == displayed['colonies']
    assert snapshot['result']['totals'] == p4['totals']
    settings = store.load_settings(pid)
    buying = comparison(client, settings, [{'id': 'free', 'patch': {'buy_inputs': True, 'input_budget_isk': 0}}])
    assert buying[0]['totals']['factories'] > 0
    client.post('/pi/api/save', json={'buy_inputs': True, 'input_budget_isk': 0},
                headers={'X-CSRF-Token': csrf(client)})
    final = asyncio.run(service.solve(pid))
    assert any(colony['tier'] == 4 for colony in final['colonies'])
    assert store.load_settings(pid).max_tier == 4


def test_nested_area_and_buying_fallbacks_preserve_the_requested_limits(setup_comparison):
    client, pid, settings, gate, _, _ = setup_comparison
    options = [{'id': 'near', 'patch': {'max_systems': 1, 'max_jumps': 1}},
               {'id': 'wide', 'patch': {'max_systems': 0, 'max_jumps': 6}}]
    stamp = service.fallback_stamp(pid)
    raw = synthetic_plan(settings, __import__('test_planner').pi.__wrapped__(), 1)
    raw['home_anchor'] = {'system': 'Fictional Home', 'max_jumps': 1, 'max_systems': 1}
    cards = []
    for option, income in zip(options, [100, 90]):
        ss = routes._whatif_settings(settings, option)
        result = copy.deepcopy(raw)
        result['totals']['isk_per_day'] = income
        result['comparison_stamp'] = stamp
        gate.remember(service.plan_key(pid, ss), result)
        cards.append({'id': option['id'], '_comparison_stamp': stamp, **service.whatif_summary(result, ss)})
    fixed, = service.reconcile_plan_cards(pid, settings, options, cards)
    wide = routes._whatif_settings(settings, options[-1])
    assert wide.max_systems == 0 and wide.max_jumps == 6
    assert asyncio.run(service.solve(pid, wide))['totals']['isk_per_day'] == 100
    assert fixed['same_as'] == 'near'
    assert asyncio.run(service.solve(pid, wide))['home_anchor'] == {
        'system': 'Fictional Home', 'max_jumps': 6, 'max_systems': 0}
    options = [{'id': 'small', 'patch': {'buy_inputs': True, 'input_budget_isk': 1e9}},
               {'id': 'free', 'patch': {'buy_inputs': True, 'input_budget_isk': 0}}]
    cards = []
    for option, income in zip(options, [100, 90]):
        ss = routes._whatif_settings(settings, option)
        result = dict(raw, totals={**raw['totals'], 'isk_per_day': income}, comparison_stamp=stamp)
        gate.remember(service.plan_key(pid, ss), result)
        cards.append({'id': option['id'], '_comparison_stamp': stamp, **service.whatif_summary(result, ss)})
    assert service.reconcile_plan_cards(pid, settings, options, cards)[0]['same_as'] == 'small'
    assert routes._whatif_settings(settings, options[-1]).input_budget_isk == 0


def test_snapshot_rejects_changed_data_other_profiles_and_expired_quotes(setup_comparison, monkeypatch):
    client, pid, settings, gate, calls, version = setup_comparison
    comparison(client, settings, stream=True)
    expected = len(calls)
    other = db.create_profile('Other fictional pilot')
    assert store.plan_fallback(other, settings, service.fallback_stamp(pid)) is None
    version['value'] += 1
    gate.clear()
    asyncio.run(service.solve(pid, settings))
    assert len(calls) == expected + 1
    comparison(client, settings)
    key = service.plan_key(pid, settings)
    result = gate.get_cached(key)
    if result.get('comparison_fallback'):
        result['comparison_fallback']['expires'] = time.time() - 1
    with db.session() as connection:
        connection.execute('UPDATE plan_fallbacks SET expires=0 WHERE profile_id=?', (pid,))
    expected = len(calls)
    asyncio.run(service.solve(pid, settings))
    assert len(calls) == expected + 1


def test_stale_card_provenance_cannot_be_relabelled_with_the_new_data_stamp(setup_comparison):
    client, pid, settings, gate, _, version = setup_comparison
    comparison(client, settings)
    stale = service.fallback_stamp(pid)
    version['value'] += 1
    # Even equal totals do not turn the old card into proof of a newly refreshed snapshot.
    cards = [{'id': 1, '_comparison_stamp': stale, 'totals': {'isk_per_day': 100}},
             {'id': 4, '_comparison_stamp': stale, 'totals': {'isk_per_day': 90}}]
    assert service.reconcile_plan_cards(pid, settings, TIERS, cards) == []


def test_reset_and_profile_deletion_remove_durable_and_only_owned_memory_snapshots(setup_comparison):
    client, pid, settings, gate, _, _ = setup_comparison
    comparison(client, settings)
    other = db.create_profile('Other cache owner')
    other_key = service.plan_key(other, settings)
    gate.remember(other_key, {'owned': other})
    old_stamp = service.fallback_stamp(pid)
    store.reset_profile(pid)
    assert service.fallback_stamp(pid) != old_stamp
    assert gate.get_cached(other_key) == {'owned': other}
    assert not any(json.loads(key)[0][0] == pid for key in gate._cache)
    assert store.plan_fallback(pid, settings, old_stamp) is None
    comparison(client, settings)
    db.delete_profile(pid)
    with db.session() as connection:
        assert connection.execute('SELECT COUNT(*) FROM plan_fallbacks WHERE profile_id=?', (pid,)).fetchone()[0] == 0
    assert gate.get_cached(other_key) == {'owned': other}


def test_reset_while_solver_runs_cannot_resurrect_a_fallback(setup_comparison, monkeypatch):
    _, pid, settings, gate, _, _ = setup_comparison
    entered, release = threading.Event(), threading.Event()
    original = service.run_plan

    def paused(context, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(context, **kwargs)

    monkeypatch.setattr(service, 'run_plan', paused)

    async def run():
        async def old_request():
            async with gate.request(pid, 'whatif'):
                return await service.solve(pid, settings)
        task = asyncio.create_task(old_request())
        while not entered.is_set():
            await asyncio.sleep(0)
        store.reset_profile(pid)
        release.set()
        with pytest.raises(Superseded):
            await task
    asyncio.run(run())
    assert not gate._cache
    with db.session() as connection:
        assert connection.execute('SELECT COUNT(*) FROM plan_fallbacks WHERE profile_id=?', (pid,)).fetchone()[0] == 0


def test_prefetched_and_direct_cached_plans_keep_exact_provenance_for_fallbacks(setup_comparison):
    client, pid, settings, gate, _, _ = setup_comparison
    asyncio.run(routes._prefetch(pid, settings, TIERS, gate.supersede(pid, 'prefetch')))
    cards = comparison(client, settings)
    assert next(card for card in cards if card['id'] == 4)['same_as'] == 1
    gate.clear()
    with db.session() as connection:
        connection.execute('DELETE FROM plan_fallbacks WHERE profile_id=?', (pid,))
    stamp = service.fallback_stamp(pid)
    for option in TIERS:
        ss = routes._whatif_settings(settings, option)
        plan = asyncio.run(service.solve(pid, ss))
        # Older trusted Gate producers may not have attached metadata; the exact key still proves ownership.
        plan.pop('comparison_stamp')
    cards = comparison(client, settings)
    assert next(card for card in cards if card['id'] == 4)['same_as'] == 1
    assert gate.get_cached(service.plan_key(pid, settings))['comparison_stamp'] == stamp


def test_snapshot_storage_is_bounded_and_never_extends_quote_validity(setup_comparison, monkeypatch):
    client, pid, settings, gate, _, _ = setup_comparison
    now = time.time()
    for index in range(store.MAX_FALLBACKS + 1):
        ss = copy.deepcopy(settings)
        ss.effort = index
        store.remember_plan_fallback(pid, ss, 'bounded', {'marker': index}, now + index + 100)
    with db.session() as connection:
        assert connection.execute('SELECT COUNT(*) FROM plan_fallbacks WHERE profile_id=?', (pid,)).fetchone()[0] == store.MAX_FALLBACKS
    settings.effort = 0
    assert store.plan_fallback(pid, settings, 'bounded') is None
    settings.effort = 100
    monkeypatch.setattr(service.prices, 'cached', lambda: {'at': now - service.prices.MAX_AGE + 10, 'failed': 0})
    comparison(client, settings)
    snapshot = store.plan_fallback(pid, settings, service.fallback_stamp(pid))
    assert snapshot['comparison_fallback']['expires'] <= now + 10


def test_qualified_cache_reads_touch_lru_and_respect_supersession():
    gate = SolveGate(cache_size=2)
    gate.remember('first', {})
    gate.remember('second', {})
    assert service.cached_plan(gate, 'first') == {}
    gate.remember('third', {})
    assert 'second' not in gate._cache

    async def run():
        async with gate.request(7, 'whatif'):
            gate.supersede(7, 'whatif')
            with pytest.raises(Superseded):
                service.cached_plan(gate, 'first')
    asyncio.run(run())


def test_reset_while_prefetch_runs_cannot_restore_its_old_cache_entry(setup_comparison, monkeypatch):
    _, pid, settings, gate, _, _ = setup_comparison
    entered, release = threading.Event(), threading.Event()
    original = service.run_plan

    def paused(context, **kwargs):
        entered.set()
        assert release.wait(5)
        return original(context, **kwargs)

    monkeypatch.setattr(service, 'run_plan', paused)

    async def run():
        task = asyncio.create_task(routes._prefetch(pid, settings, TIERS, gate.supersede(pid, 'prefetch')))
        while not entered.is_set():
            await asyncio.sleep(0)
        store.reset_profile(pid)
        release.set()
        await task
    asyncio.run(run())
    assert not gate._cache


def test_data_refresh_without_a_new_request_returns_visible_retry_instead_of_silent_supersession(setup_comparison, monkeypatch):
    client, _, settings, _, _, version = setup_comparison
    original = service.run_plan

    def changing_data(context, **kwargs):
        result = original(context, **kwargs)
        version['value'] += 1
        return result

    monkeypatch.setattr(service, 'run_plan', changing_data)
    body = {'base': json.loads(settings.to_json()), 'options': TIERS, 'stream': True}
    response = client.post('/pi/api/whatif', json=body, headers={'X-CSRF-Token': csrf(client)})
    events = [json.loads(line) for line in response.text.splitlines()]
    assert events[-1]['retryable'] and 'Retry with the latest data' in events[-1]['error']
    assert not any(event.get('superseded') for event in events)
    body['stream'] = False
    response = client.post('/pi/api/whatif', json=body, headers={'X-CSRF-Token': csrf(client)})
    assert response.status_code == 409 and response.json()['retryable']


def test_opening_a_question_never_swaps_the_current_answers_plan(setup_comparison):
    """The current answers' plan (the result, and the current card on every question) stays the same when a
    question opens with no answer changed, even when a contained answer earns more. Once the pilot picks the wider
    card that shows the contained plan, that plan is theirs and stays."""
    client, pid, settings, gate, _, _ = setup_comparison
    own = asyncio.run(service.solve(pid, settings))            # the result the pilot sees for Up to P4
    current = {'base': json.loads(settings.to_json()), 'options': TIERS}
    rows = client.post('/pi/api/whatif', json=current, headers={'X-CSRF-Token': csrf(client)}).json()
    assert all('same_as' not in row for row in rows)
    assert next(row for row in rows if row['id'] == 4)['totals'] == own['totals']
    assert asyncio.run(service.solve(pid, settings))['totals'] == own['totals']
    assert store.plan_fallback(pid, settings, service.fallback_stamp(pid)) is None
    # previewed from Up to P1, the P4 card shows the P1 plan; picking it makes that plan the P4 result
    p4 = next(card for card in comparison(client, settings) if card['id'] == 4)
    assert p4['same_as'] == 1 and p4['totals'] != own['totals']
    assert asyncio.run(service.solve(pid, settings))['totals'] == p4['totals']
    rows = client.post('/pi/api/whatif', json=current, headers={'X-CSRF-Token': csrf(client)}).json()
    assert next(row for row in rows if row['id'] == 4)['totals'] == p4['totals']
    assert asyncio.run(service.solve(pid, settings))['totals'] == p4['totals']
