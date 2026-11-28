"""Explicit home, distance and selling choices use fictional geography and offline data."""
import asyncio
import copy

import astracore.app  # noqa: F401 - initialize Python 3.9 locks before asyncio.run
from astracore import db
from astracore.modules.pi import service, store
from astracore.modules.pi.intel import space
from astracore.modules.pi.planner import areas, optimizer
from astracore.modules.pi.settings import Settings
from test_core import browser, csrf, eve  # noqa: F401
from test_guided_area import setup
from test_planner import _area, pi, TEMPLATES, CHARS  # noqa: F401


def test_home_neighbourhood_crosses_constellations_and_is_cached(monkeypatch):
    world = _area()
    calls = []

    async def names(esi, names):
        return {'systems': [{'id': 1, 'name': 'HUB'}]}

    async def system(esi, sid):
        calls.append(sid)
        return {'system_id': sid, 'name': world['systems'][str(sid)]['name'],
                'stargates': world['systems'][str(sid)]['neighbours']}

    async def gate(esi, destination):
        return {'destination': {'system_id': destination}}

    async def resolve(esi, query, **kwargs):
        want = set(query.split(', '))
        area = {**world, 'query': query,
                'systems': {k: v for k, v in world['systems'].items() if v['name'] in want}}
        db.kv_set(space.area_mod.AREA_KEY + query.lower(), area)
        return area

    monkeypatch.setattr(space.public, 'resolve_names', names)
    monkeypatch.setattr(space.public, 'system', system)
    monkeypatch.setattr(space.public, 'stargate', gate)
    monkeypatch.setattr(space.area_mod, 'resolve', resolve)
    db.kv_set('pi_home_area:hub:1', None)
    result = asyncio.run(space.load_home(None, ' hub ', 1))
    assert set(result['systems']) == {'1', '2'}
    assert calls == [1, 2]
    assert asyncio.run(space.load_home(None, 'HUB', 1)) == result
    assert calls == [1, 2]  # no second neighbourhood crawl


def test_invalid_home_and_oversized_ranges_do_not_fall_back(monkeypatch):
    async def names(*args):
        return {'regions': [{'id': 1, 'name': 'Fictional Region'}]}
    monkeypatch.setattr(space.public, 'resolve_names', names)
    assert 'not found' in asyncio.run(space.load_home(None, 'Fictional Region', 0))['home_error']
    async def missing(*args):
        raise space.ESIError('fictional unknown name', 404)
    monkeypatch.setattr(space.public, 'resolve_names', missing)
    assert 'not found' in asyncio.run(space.load_home(None, 'Unknown Home', 0))['home_error']
    assert '0 and 6' in asyncio.run(space.load_home(None, 'HUB', 20))['home_error']
    monkeypatch.setattr(space, 'HOME_MAX_SYSTEMS', 0)
    async def home(*args):
        return {'systems': [{'id': 1, 'name': 'Limit Home'}]}
    async def system(*args):
        return {'name': 'Limit Home', 'stargates': []}
    monkeypatch.setattr(space.public, 'resolve_names', home)
    monkeypatch.setattr(space.public, 'system', system)
    assert 'fewer jumps' in asyncio.run(space.load_home(None, 'Limit Home', 1))['home_error']


def test_home_pins_dropoff_even_when_auto_area_and_another_hub_are_requested(pi, monkeypatch):
    settings = Settings(home_system='HUB', hub_system='FAR', auto_area=True,
                        max_jumps=0, max_systems=1, max_tier=1, buy_inputs=False, effort=100)
    world = _area()
    systems = {int(k): row for k, row in world['systems'].items()}
    assert optimizer.resolve_hub(world, settings, systems, {})['name'] == 'HUB'
    assert [row['hub']['name'] for row in areas.candidates(world, settings, {})] == ['HUB']
    assert optimizer.resolve_hub(world, Settings(home_system='Missing'), systems, {}) is None
    ctx = {'solve_s': settings, 'area': world, 'systems': systems}
    def actual(context):
        return optimizer.plan(pi, settings, world, systems, copy.deepcopy(CHARS),
                              {2390: 100000, 2396: 100, 2399: 100, 3645: 100}, TEMPLATES)
    monkeypatch.setattr(service, '_run_plan', actual)
    result = service.run_plan(ctx)
    assert 'error' not in result and result['colonies']
    assert result['hub'] == 'HUB'
    assert {row['system_id'] for row in result['colonies']} == {1}
    assert result['home_anchor'] == {'system': 'HUB', 'max_jumps': 0, 'max_systems': 1}


def test_home_lookup_and_save_validate_without_replacing_active_plan(browser, eve, monkeypatch):
    client = browser()
    pid = setup(client, eve)
    initial = store.load_settings(pid).to_json()
    async def load(chars, settings, **kwargs):
        assert settings.max_jumps == 0
        return _area() if settings.home_system.lower() == 'hub' else {
            'systems': {}, 'home_error': 'Home system not found.'}
    monkeypatch.setattr(service, 'load_space', load)
    headers = {'X-CSRF-Token': csrf(client)}
    assert client.get('/pi/api/home', params={'name': 'bad'}).status_code == 400
    preview = client.get('/pi/api/home', params={'name': 'hub'}).json()
    assert preview['home_system'] == 'HUB'
    assert store.load_settings(pid).to_json() == initial
    assert client.post('/pi/api/save', json={'home_system': 'bad'}, headers=headers).status_code == 400
    assert store.load_settings(pid).to_json() == initial
    result = client.post('/pi/api/save', json={'home_system': 'hub', 'hub_system': 'FAR', 'auto_area': True,
                                             'max_jumps': 3}, headers=headers)
    assert result.json()['ok']
    saved = store.load_settings(pid)
    assert (saved.home_system, saved.hub_system, saved.auto_area) == ('HUB', 'HUB', False)
    old_plan = {'hub_system': 'FAR', 'max_jumps': 6}
    assert saved.for_plan(old_plan).home_system == ''
    assert saved.for_plan(old_plan).hub_system == 'FAR'
    assert Settings.from_json(saved.to_json()).home_system == 'HUB'
    assert saved.solve_json() != Settings(home_system='NEXT').solve_json()


def test_home_context_uses_entire_neighbourhood_not_old_constellation_ticks(pi, monkeypatch):
    async def static():
        return pi, TEMPLATES
    async def load(*args, **kwargs):
        return _area()
    async def markets(*args):
        return {}
    monkeypatch.setattr(service, 'load_static', static)
    monkeypatch.setattr(service, 'load_space', load)
    monkeypatch.setattr(service, 'market_data', markets)
    monkeypatch.setattr(service, 'planning_characters', lambda pid: copy.deepcopy(CHARS))
    settings = Settings(home_system='HUB', hub_system='FAR', selected_constellations=[999])
    ctx = asyncio.run(service.planning_context(-991, settings, persist_default=False))
    assert set(ctx['systems']) == {1, 2, 3}
    assert ctx['dropoff'] == 'HUB'
    assert ctx['solve_s'].home_system == 'HUB'
    before = settings.to_json()
    assert service.reconcile_space(-991, CHARS, _area(), settings) is None
    assert settings.to_json() == before


def test_invalid_home_result_offers_home_recovery(monkeypatch):
    monkeypatch.setattr(service, '_run_plan', lambda ctx: (_ for _ in ()).throw(AssertionError('must not solve')))
    result = service.run_plan({'solve_s': Settings(home_system='bad'), 'area': {
        'home_error': 'Home system not found.'}})
    assert result['error_steps'] == ['home', 'area']
