"""Auto area uses real plans, with synthetic geography and no profile mutations."""
import asyncio
import copy
import json

import astracore.app  # noqa: F401 - initialize module locks before asyncio.run on Python 3.9
from astracore.modules.pi import service
from astracore.modules.pi.planner import areas
from astracore.modules.pi.settings import Settings
from test_planner import _area, pi, TEMPLATES, CHARS  # noqa: F401


def separate_areas():
    area = _area()
    for key, row in area['systems'].items():
        row['neighbours'] = []
        row['constellation_id'] = int(key)
    return area


def test_candidates_cover_loaded_space_and_obey_jumps_not_manual_ticks():
    area = separate_areas()
    settings = Settings(auto_area=True, selected_constellations=[3], max_jumps=0)
    rows = areas.candidates(area, settings, {})
    assert len(rows) == 3
    assert {row['hub']['system_id'] for row in rows} == {1, 2, 3}
    assert all(set(row['systems']) == {row['hub']['system_id']} for row in rows)


def test_shortlist_is_bounded_deterministic_and_does_not_repeat_identical_areas():
    area = _area()
    rows = areas.candidates(area, Settings(max_jumps=10), {})
    assert len(rows) == 1
    many = separate_areas()
    for index in range(4, 20):
        row = copy.deepcopy(many['systems']['1'])
        row.update(system_id=index, name=f'System {index:02}', constellation_id=index)
        many['systems'][str(index)] = row
    first = areas.candidates(many, Settings(max_jumps=0), {})
    assert len(first) == areas.MAX_AREAS
    assert first == areas.candidates(many, Settings(max_jumps=0), {})


def context(pi, settings):
    return dict(s=settings, solve_s=copy.deepcopy(settings), pi=pi, chars=copy.deepcopy(CHARS),
                tpl=TEMPLATES, area=separate_areas(), systems={1: separate_areas()['systems']['1']},
                overrides={}, head_yield=1000, books={}, history={})


def test_actual_plan_can_choose_a_lower_heuristic_score(pi, monkeypatch):
    settings = Settings(auto_area=True, effort=100, max_tier=1, max_jumps=0, buy_inputs=False)
    ctx = context(pi, settings)
    # The smaller gas/storm system makes valuable Electrolytes, while the highest scored
    # system's extra temperate/barren planet types do not imply more income.
    ctx['area']['systems']['2']['planets'].append(
        {'planet_id': 24, 'name': 'P24', 'type': 'Gas', 'type_id': 0})
    ctx['area']['systems']['1']['planets'].extend([
        {'planet_id': 14, 'name': 'P14', 'type': 'Temperate', 'type_id': 0},
        {'planet_id': 15, 'name': 'P15', 'type': 'Barren', 'type_id': 0}])
    from astracore.modules.pi.planner import optimizer
    ranked = areas.candidates(ctx['area'], settings, {})
    assert ranked[0]['hub']['system_id'] == 1

    def actual(candidate_ctx):
        return optimizer.plan(pi, candidate_ctx['solve_s'], ctx['area'], candidate_ctx['systems'],
                              ctx['chars'], {2390: 10000, 2396: 1, 2399: 1, 3645: 1}, TEMPLATES)

    monkeypatch.setattr(service, '_run_plan', actual)
    monkeypatch.setattr(service, '_area_context', lambda base, candidate: {
        **base, 's': Settings(hub_system=candidate['hub']['name'], selected_constellations=[candidate['hub']['constellation_id']]),
        'solve_s': Settings(hub_system=candidate['hub']['name'], max_tier=1, max_jumps=0, effort=100),
        'systems': candidate['systems']})
    before = settings.to_json()
    progress = []
    result = service.run_plan(ctx, progress=progress.append)
    assert result['hub'] == 'NEXT'
    assert result['area_choice']['compared'] == 3
    assert settings.to_json() == before
    assert progress[-1] == {'completed': 3, 'total': 3}
    assert result['totals']['systems'] <= settings.max_systems


def test_time_preference_selects_the_plan_fitting_the_goal(pi, monkeypatch):
    ctx = context(pi, Settings(auto_area=True, effort=0, max_jumps=0))
    monkeypatch.setattr(service, '_area_context', lambda base, candidate: {
        **base, 's': Settings(selected_constellations=[candidate['hub']['constellation_id']]),
        'hub': candidate['hub']['name']})

    # the busy area's extra 10M ISK a day takes 10 system stops and 40 gate jumps a week: trips, which the goal
    # weighs (#497); restarts alone fit in logins and wouldn't tip it
    def plan(candidate_ctx):
        busy = candidate_ctx['hub'] == 'HUB'
        return {'hub': candidate_ctx['hub'], 'totals': {'isk_per_day': 100e6 if busy else 90e6,
                'colonies': 10 if busy else 1, 'restarts_per_week': 100 if busy else 1,
                'system_visits': 10 if busy else 1, 'route_jumps': 40 if busy else 0},
                'characters': [{'used': True}], 'colonies': [], 'selling': {}}

    monkeypatch.setattr(service, '_run_plan', plan)
    assert service.run_plan(ctx)['hub'] != 'HUB'
    ctx['solve_s'].effort = 100
    assert service.run_plan(ctx)['hub'] == 'HUB'


def test_comparison_stops_starting_candidates_after_budget(pi, monkeypatch):
    ctx = context(pi, Settings(auto_area=True, max_jumps=0))
    monkeypatch.setattr(service, '_area_context', lambda base, candidate: {
        **base, 's': Settings(selected_constellations=[1])})
    monkeypatch.setattr(service, '_run_plan', lambda ctx: {'error': 'Fictional failed solve'})
    clock = iter([0, areas.COMPARE_SECONDS])
    monkeypatch.setattr(service.time, 'monotonic', lambda: next(clock))
    progress = []
    assert service.run_plan(ctx, progress=progress.append)['error'] == 'Fictional failed solve'
    assert len(progress) == 1


def test_manual_mode_and_cache_keys_remain_distinct(pi, monkeypatch):
    settings = Settings(auto_area=False)
    ctx = context(pi, settings)
    monkeypatch.setattr(service, '_run_plan', lambda c, s=None: {'manual': True})
    assert service.run_plan(ctx) == {'manual': True}
    monkeypatch.setattr(service, 'data_stamp', lambda pid: (pid, 'fictional stamp'))
    manual = service.plan_key(1, settings)
    settings.auto_area = True
    assert service.plan_key(1, settings) != manual
    assert service.plan_key(1, settings) != service.plan_key(2, settings)


def test_each_candidate_prices_its_own_dropoff(pi, monkeypatch):
    from astracore.modules.pi.planner import selling, demand
    s = Settings(auto_area=True, buy_inputs=True)
    ctx = context(pi, s)
    seen = []
    monkeypatch.setattr(selling, 'in_home', lambda name, area: name == 'NEXT')
    monkeypatch.setattr(selling, 'courier_origin', lambda name, area, s=None: ('Fictional pickup', 2))
    monkeypatch.setattr(selling, 'sell_channels', lambda pi, s, books, name, local, origin, hist:
                        seen.append(('sell', name, local)) or {1: {'jita_self': 2}})
    monkeypatch.setattr(selling, 'buy_costs', lambda pi, s, books, name, local, origin:
                        seen.append(('buy', name, local)) or {1: {}})
    monkeypatch.setattr(demand, 'buy_limits', lambda pi, s, books, hist, local, days:
                        seen.append(('limits', local)) or {1: 3})
    row = service._area_context(ctx, {'hub': ctx['area']['systems']['2'],
                                     'systems': {2: ctx['area']['systems']['2']}})
    assert row['solve_s'].hub_system == row['dropoff'] == 'NEXT'
    assert row['s'].selected_constellations == [2]
    assert row['buy_cap'] == {1: 3}
    assert not row['solve_s'].auto_area
    assert row['solve_s'].max_jumps == s.max_jumps and row['solve_s'].max_systems == s.max_systems
    assert seen == [('sell', 'NEXT', True), ('buy', 'NEXT', True), ('limits', True)]
    assert ctx['s'].auto_area and ctx['s'].hub_system == ''


def test_optional_comparisons_use_the_winning_area(pi, monkeypatch):
    from astracore.core.solvegate import SolveGate
    s = Settings(auto_area=True)
    ctx = context(pi, s)

    async def planning(pid, settings, **kwargs):
        return ctx

    monkeypatch.setattr(service, 'planning_context', planning)
    monkeypatch.setattr(service, 'data_stamp', lambda pid: ('fictional', pid))
    monkeypatch.setattr(service, 'GATE', SolveGate())
    monkeypatch.setattr(service, 'run_plan', lambda ctx: {
        'area_choice': {'hub': 'NEXT', 'system_ids': [2]}})
    monkeypatch.setattr(service, '_area_context', lambda ctx, candidate: candidate)
    selected = asyncio.run(service.comparison_context(77, s))
    assert selected['hub']['name'] == 'NEXT' and set(selected['systems']) == {2}


def test_stream_progress_is_not_a_terminal_event(monkeypatch):
    from astracore.modules.pi import routes
    from astracore.core.solvegate import SolveGate

    async def card(pid, base, opt, progress=None):
        progress({'completed': 1, 'total': 2})
        await asyncio.sleep(0)
        progress({'completed': 2, 'total': 2})
        return {'id': opt['id'], 'totals': {'isk_per_day': 1}}

    monkeypatch.setattr(routes, '_whatif_card', card)
    monkeypatch.setattr(routes, 'GATE', SolveGate())

    async def read():
        return [json.loads(row) async for row in routes._whatif_stream(
            44, Settings(auto_area=True), [{'id': 'near', 'patch': {}}])]

    rows = asyncio.run(read())
    assert [row['area_progress']['completed'] for row in rows if 'area_progress' in row] == [1, 2]
    assert [row['card']['id'] for row in rows if 'card' in row] == ['near']
    assert rows[-1] == {'done': True}


def test_empty_candidate_never_hides_a_productive_plan(pi, monkeypatch):
    ctx = context(pi, Settings(auto_area=True, effort=0, max_jumps=0))
    monkeypatch.setattr(service, '_area_context', lambda base, candidate: {
        **base, 's': Settings(selected_constellations=[candidate['hub']['constellation_id']]),
        'hub': candidate['hub']['name']})

    def plan(candidate_ctx):
        productive = candidate_ctx['hub'] == 'NEXT'
        return {'hub': candidate_ctx['hub'], 'totals': {'isk_per_day': 1 if productive else 0,
                'colonies': int(productive)}, 'characters': [{'used': True}], 'colonies': [], 'selling': {}}

    monkeypatch.setattr(service, '_run_plan', plan)
    assert service.run_plan(ctx)['hub'] == 'NEXT'
    ctx['area']['systems'].pop('2')
    result = service.run_plan(ctx)
    assert 'error' in result and 'goal that takes on more work' in result['error']


def test_comparison_errors_keep_actionable_selling_recovery_steps():
    row = service.whatif_summary({'error': 'No productive plan', 'error_steps': ['area', 'sell', 'goal']})
    assert row['error_steps'] == ['area', 'sell', 'goal']
    assert service.whatif_summary({'error': 'Skills missing'})['error_steps'] == []
