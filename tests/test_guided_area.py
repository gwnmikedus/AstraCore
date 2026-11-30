"""First-run area suggestions and searches remain read-only until confirmation."""
from astracore import db
from astracore.modules.pi import service, store
from test_core import PI_SCOPES, browser, csrf, eve, me, new_id, sso_login  # noqa: F401
from test_planner import _area
from plan_page import plan_data, script  # noqa: E402


def setup(client, eve):
    cid = new_id()
    sso_login(client, eve, cid, 'Fictional area pilot')
    db.save_token(cid, 'rt', 'at', 1199, PI_SCOPES)
    db.set_character(cid, ccu_level=5, slots=2)
    return me(client)


def test_entry_starts_goal_without_saved_area(browser, eve):
    c = browser()
    pid = setup(c, eve)
    assert not store.has_settings(pid)
    assert c.get('/pi', follow_redirects=False).headers['location'] == '/pi/plan'
    assert not store.has_settings(pid)


def test_area_suggestion_get_does_not_save_a_default(browser, eve, monkeypatch):
    c = browser()
    pid = setup(c, eve)
    async def area(chars, s, **kw):
        return _area()
    monkeypatch.setattr(service, 'load_space', area)
    assert c.get('/pi/area').status_code == 200
    response = c.get('/pi/api/area')
    assert response.status_code == 200 and response.json()['selected']
    assert not store.has_settings(pid)


def test_search_uses_experimental_region_without_changing_saved_settings(browser, eve, monkeypatch):
    c = browser()
    pid = setup(c, eve)
    s = store.load_settings(pid)
    s.answered = ['goal', 'cycle']
    s.guide_step = 2
    store.save_settings(pid, s)
    original = store.load_settings(pid).to_json()
    seen = []
    async def area(chars, s, **kw):
        seen.append(s.extra_area)
        return _area() if s.extra_area == 'The Forge' else None
    monkeypatch.setattr(service, 'load_space', area)
    assert c.get('/pi/api/area').json()['selected'] == []
    response = c.get('/pi/api/area?extra_area=The%20Forge')
    assert response.json()['selected'] and seen[-1] == 'The Forge'
    assert store.load_settings(pid).to_json() == original
    confirmed = response.json()['selected']
    r = c.post('/pi/api/save', json={'selected_constellations': confirmed, 'extra_area': 'The Forge',
                                   'answered': ['goal', 'cycle', 'area'], 'guide_step': 3},
               headers={'X-CSRF-Token': csrf(c)})
    assert r.json()['ok']
    saved = store.load_settings(pid)
    assert saved.selected_constellations == confirmed and saved.extra_area == 'The Forge'
    assert saved.answered == ['goal', 'cycle', 'area']


def test_guided_get_keeps_context_suggestions_unsaved(browser, eve, monkeypatch):
    c = browser()
    pid = setup(c, eve)
    async def context(profile_id, **kwargs):
        assert kwargs["persist_default"] is False
        s = store.load_settings(profile_id)
        s.selected_constellations = [20000001]
        return {"s": s, "chars": [{"character_id": 1, "slots": 2, "ccu_level": 5}],
                "systems": {}, "area": {}, "calibrated": False, "head_yield": 1500,
                "dropoff": None, "seller": None}
    monkeypatch.setattr(service, "planning_context", context)
    html = c.get("/pi/plan").text
    import json
    import re
    assert json.loads(plan_data(html)["settings_json"])["selected_constellations"] == []
    assert not store.has_settings(pid)


def test_area_preview_coverage_matches_search_and_dropoff_without_saving(browser, eve, monkeypatch):
    c = browser()
    pid = setup(c, eve)
    async def area(chars, s, **kwargs):
        if not s.extra_area:
            return None
        result = _area()
        for system in result["systems"].values():
            system["region"] = "Delve" if s.extra_area == "Covered region" else "Fictional remote region"
        result["systems"]["3"]["region"] = "Fictional remote region"
        return result
    monkeypatch.setattr(service, "load_space", area)
    assert not c.get('/pi/api/area').json()['selling_coverage']['local']
    covered = c.get('/pi/api/area', params={'extra_area': 'Covered region', 'hub_system': 'HUB'})
    assert covered.json()['selling_coverage']['local'] is True
    remote = c.get('/pi/api/area', params={'extra_area': 'Remote region', 'hub_system': 'HUB'})
    assert not any(remote.json()['selling_coverage'].values())
    changed_hub = c.get('/pi/api/area', params={'extra_area': 'Covered region',
                                              'selected_constellations': '1', 'hub_system': 'FAR'})
    assert not any(changed_hub.json()['selling_coverage'].values())
    empty = c.get('/pi/api/area', params={'extra_area': 'Covered region',
                                        'selected_constellations': '', 'hub_system': 'HUB'})
    assert empty.json()['selected'] == []
    assert not any(empty.json()['selling_coverage'].values())
    assert not store.has_settings(pid)


def test_auto_area_is_an_explicit_saved_answer_and_manual_form_turns_it_off(browser, eve, monkeypatch):
    c = browser()
    pid = setup(c, eve)
    headers = {'X-CSRF-Token': csrf(c)}
    response = c.post('/pi/api/save', json={'auto_area': True, 'selected_constellations': [1],
                     'answered': ['goal', 'cycle', 'area']}, headers=headers)
    assert response.status_code == 200 and store.load_settings(pid).auto_area
    response = c.post('/pi/plan/area', data={'con': '1', 'extra_area': '', 'hub_system': 'HUB',
                                            'csrf_token': csrf(c)}, follow_redirects=False)
    assert response.status_code == 303
    assert not store.load_settings(pid).auto_area


def test_real_comparison_api_retains_selling_recovery_steps(browser, eve, monkeypatch):
    import json
    from astracore.core.solvegate import SolveGate
    from astracore.modules.pi import routes

    c = browser()
    setup(c, eve)
    monkeypatch.setattr(routes, 'GATE', SolveGate())
    monkeypatch.setattr(service, 'data_stamp', lambda pid: (pid, 'fictional recovery data'))

    async def context(pid, settings, **kwargs):
        return {'solve_s': settings}

    monkeypatch.setattr(service, 'planning_context', context)
    monkeypatch.setattr(service, 'run_plan', lambda ctx, **kwargs: {
        'error': 'No productive PI plan fits', 'error_steps': ['area', 'sell', 'goal']})
    response = c.post('/pi/api/whatif', json={'base': {'auto_area': True}, 'stream': True,
                     'options': [{'id': 'near', 'patch': {'max_systems': 3, 'max_jumps': 3}}]},
                      headers={'X-CSRF-Token': csrf(c)})
    assert response.status_code == 200
    events = [json.loads(line) for line in response.text.splitlines() if line]
    card = next(event['card'] for event in events if 'card' in event)
    assert card['error_steps'] == ['area', 'sell', 'goal']
    assert events[-1] == {'done': True}


def test_what_you_make_an_hour_is_saved_from_the_plan_result(browser, eve):
    # #497: the "Worth your time?" form on the plan result saves through the wizard's save route
    c = browser()
    pid = setup(c, eve)
    headers = {'X-CSRF-Token': csrf(c)}
    response = c.post('/pi/api/save', json={'compare_isk_hour': 250e6}, headers=headers)
    assert response.status_code == 200 and store.load_settings(pid).compare_isk_hour == 250e6
