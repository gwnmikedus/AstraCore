"""#232: a wider answer card never shows less ISK than an answer it contains. #246: the result reconciles the
plan's ISK/day with what its batches pay out."""
import asyncio
import json
import time

import pytest

from astracore.modules.pi import routes, service
from astracore.modules.pi.settings import Settings

from test_core import browser, csrf, eve, new_id, sso_login  # noqa: F401 - pytest fixtures

TIERS = [{'id': t, 'patch': {'max_tier': t}} for t in (1, 2, 3, 4)]
AREAS = [{'id': 'compact', 'patch': {'max_systems': 1, 'max_jumps': 1}},
         {'id': 'near', 'patch': {'max_systems': 3, 'max_jumps': 3}},
         {'id': 'wide', 'patch': {'max_systems': 0, 'max_jumps': 6}}]
BUYS = [{'id': 'own', 'patch': {'buy_inputs': False, 'input_budget_isk': 0}},
        {'id': 'b1', 'patch': {'buy_inputs': True, 'input_budget_isk': 1e9}},
        {'id': 'b5', 'patch': {'buy_inputs': True, 'input_budget_isk': 5e9}},
        {'id': 'free', 'patch': {'buy_inputs': True, 'input_budget_isk': 0}}]
GOALS = [{'id': 'passive', 'patch': {'effort': 0}}, {'id': 'balanced', 'patch': {'effort': 50}},
         {'id': 'max', 'patch': {'effort': 100}}]


ON_P1 = {'max_tier': 1}   # the pilot's current answer in the endpoint tests: Up to P4 is a preview


def card(oid, isk, mix='mix'):
    return {'id': oid, 'totals': {'isk_per_day': isk, 'systems': 2}, 'mix': f'{mix} {oid}',
            'facts': {'minutes_per_week': 60}}


def test_nesting_follows_what_each_answer_allows():
    contains = service.answer_contains
    assert contains({'max_tier': 4}, {'max_tier': 3}) and not contains({'max_tier': 3}, {'max_tier': 4})
    assert not contains({'max_tier': 3}, {'max_tier': 3})
    near, wide, compact = AREAS[1]['patch'], AREAS[2]['patch'], AREAS[0]['patch']
    assert contains(wide, near) and contains(near, compact) and contains(wide, compact)
    assert not contains(compact, wide)
    assert contains({'max_systems': 3, 'max_jumps': 6}, compact)
    assert not contains({'max_systems': 5, 'max_jumps': 1}, {'max_systems': 1, 'max_jumps': 3})
    own, b1, b5, free = (o['patch'] for o in BUYS)
    assert contains(b1, own) and contains(b5, b1) and contains(free, b5) and contains(free, own)
    assert not contains(b1, b5) and not contains(own, b1) and not contains(b5, free)
    # Answers to questions that don't only widen limits never nest.
    assert not contains({'cycle_days': 1}, {'cycle_days': 3})
    assert not contains({'ship_every_days': 28}, {'ship_every_days': 7})
    assert not contains({'max_tier': 4, 'cycle_days': 1}, {'max_tier': 3, 'cycle_days': 1})


def test_wider_answer_below_a_contained_one_shows_the_best_contained_plan():
    cards = [card(1, 50e6), card(2, 80e6), card(3, 95.4e6), card(4, 89.7e6)]
    fixed = service.same_plan_cards(TIERS, cards)
    assert len(fixed) == 1
    p4 = fixed[0]
    assert p4['id'] == 4 and p4['same_as'] == 3
    assert p4['totals'] == cards[2]['totals'] and p4['mix'] == 'mix 3'
    assert cards[3]['totals']['isk_per_day'] == 89.7e6          # the originals are left alone
    # Deterministic: the same cards always give the same answer.
    assert service.same_plan_cards(TIERS, cards) == fixed


def test_the_best_of_all_contained_answers_wins_and_errors_are_skipped():
    cards = [card(1, 90e6), card(2, 70e6), {'id': 3, 'error': 'No plan'}, card(4, 60e6)]
    fixed = {c['id']: c for c in service.same_plan_cards(TIERS, cards)}
    assert fixed[2]['same_as'] == 1 and fixed[4]['same_as'] == 1
    assert 3 not in fixed


def test_nothing_changes_when_wider_answers_earn_at_least_as_much():
    assert service.same_plan_cards(TIERS, [card(1, 50e6), card(2, 50e6), card(3, 60e6), card(4, 61e6)]) == []
    assert service.same_plan_cards(AREAS, [card('compact', 10e6), card('near', 20e6), card('wide', 30e6)]) == []
    cycles = [{'id': d, 'patch': {'cycle_days': d}} for d in (1, 3)]
    assert service.same_plan_cards(cycles, [card(1, 10e6), card(3, 50e6)]) == []


def test_area_and_budget_answers_are_corrected_too():
    fixed = service.same_plan_cards(AREAS, [card('compact', 40e6), card('near', 30e6), card('wide', 35e6)])
    assert [(c['id'], c['same_as']) for c in fixed] == [('near', 'compact'), ('wide', 'compact')]
    fixed = service.same_plan_cards(BUYS, [card('own', 10e6), card('b1', 30e6), card('b5', 29e6), card('free', 40e6)])
    assert [(c['id'], c['same_as']) for c in fixed] == [('b5', 'b1')]


def test_a_higher_goal_never_shows_less_isk():
    # Maximum ISK weighs no trip, so the Balanced plan is one it allows: its card never shows less than that
    passive, balanced, mx = (o['patch'] for o in GOALS)
    assert service.answer_contains(mx, balanced) and service.answer_contains(balanced, passive)
    assert not service.answer_contains(passive, mx)
    fixed = service.same_plan_cards(GOALS, [card('passive', 17.5e6), card('balanced', 17.7e6), card('max', 14.9e6)])
    assert [(c['id'], c['same_as']) for c in fixed] == [('max', 'balanced')]
    assert service.same_plan_cards(GOALS, [card('passive', 10e6), card('balanced', 12e6), card('max', 15e6)]) == []


def test_a_wider_card_never_borrows_a_plan_with_flagged_buyers():
    """A narrower plan whose buyers are flagged (slow, thin, short) is never shown on a wider answer's card: the
    wider answer keeps its own plan, or borrows the best clean one."""
    for slow in ({**card('compact', 80e6), 'doubts': ['demand']}, {**card('compact', 80e6), 'doubts': ['demand', 'resale']}):
        assert service.same_plan_cards(AREAS, [slow, card('near', 30e6), card('wide', 40e6)]) == []
        fixed = service.same_plan_cards(AREAS, [slow, card('near', 50e6), card('wide', 40e6)])
        assert [(c['id'], c['same_as']) for c in fixed] == [('wide', 'near')]
    # a doubtful wider plan may still borrow a clean narrower one
    fixed = service.same_plan_cards(AREAS, [card('compact', 60e6), card('near', 50e6),
                                            {**card('wide', 40e6), 'doubts': ['demand']}])
    assert [(c['id'], c['same_as']) for c in fixed] == [('near', 'compact'), ('wide', 'compact')]


def test_a_wider_card_shows_a_resale_heavy_plan_it_contains():
    """#522: Up to P2 made 531M on mostly bought inputs, Up to P3/P4 solved to 228M of their own. A plan that resells
    bought inputs is a normal factory setup (its warning goes with it): the wider cards show it, not less ISK."""
    resale = {**card('compact', 80e6), 'doubts': ['resale']}
    fixed = service.same_plan_cards(AREAS, [resale, card('near', 30e6), card('wide', 40e6)])
    assert [(c['id'], c['same_as']) for c in fixed] == [('near', 'compact'), ('wide', 'compact')]
    assert all(c['doubts'] == ['resale'] for c in fixed)


def test_doubts_name_flagged_buyers_and_resale():
    from astracore.modules.pi.planner import compare
    clean = {'totals': {'buy_isk_per_day': 10e6}, 'sold': [{'isk_per_day': 100e6}],
             'demand': {'rows': [{'status': 'ok'}, {'status': 'unknown'}]}}
    assert compare.doubts(clean) == []
    for status in ('slow', 'thin', 'short'):
        flagged = {**clean, 'demand': {'rows': [{'status': 'ok'}, {'status': status, 'hold': True}]}}
        assert compare.doubts(flagged) == ['demand']
    # #522: a batch today's book can't take at once, but that buyers take a day's output at a time within the share
    # they take a day, is counted that way in the headline: no doubt about the ISK
    day_by_day = {'status': 'short', 'side': 'buy', 'volume_share': 0.2, 'immediate': {'daily': {'short': 0}}}
    assert compare.doubts({**clean, 'demand': {'rows': [day_by_day]}}) == []
    from astracore.modules.pi.planner.demand import BUY_VOLUME_CAPTURE
    for row in ({**day_by_day, 'volume_share': BUY_VOLUME_CAPTURE + 0.05}, {**day_by_day, 'immediate': {'daily': {'short': 5}}},
                {**day_by_day, 'immediate': {}}, {**day_by_day, 'side': 'sell'}):
        assert compare.doubts({**clean, 'demand': {'rows': [row]}}) == ['demand']
    resale = {**clean, 'totals': {'buy_isk_per_day': 80e6}}
    assert compare.doubts(resale) == ['resale']
    assert compare.doubts({'totals': {'buy_isk_per_day': 1e6}, 'sold': []}) == ['resale']
    assert compare.doubts({'error': 'No plan'}) == [] and compare.doubts({}) == []
    assert service.whatif_summary({**clean, 'colonies': [], 'hub': 'Fictional drop-off', 'warnings': []},
                                  Settings())['doubts'] == []


def test_a_fallback_is_a_display_choice_not_the_saved_limit():
    wide, narrow = TIERS[-1], TIERS[0]
    assert service.answer_contains(wide["patch"], narrow["patch"])
    saved = routes._whatif_settings(Settings(), wide)
    assert saved.max_tier == 4


# ----------------------------------------------------------------------------- the endpoint
@pytest.fixture
def pilot(browser, eve):  # noqa: F811
    client = browser()
    sso_login(client, eve, new_id(), 'Fictional Same Plan Pilot')
    return client, {'X-CSRF-Token': csrf(client)}


def fake_cards(monkeypatch, isk):
    monkeypatch.setattr(service, "data_stamp", lambda pid: (pid, "fictional comparison"))
    monkeypatch.setattr(service.prices, "cached", lambda: {"at": time.time(), "failed": 0})
    monkeypatch.setattr(service.prices, "history_cached", lambda: {"at": None})

    async def whatif_card(pid, base, opt):
        await asyncio.sleep({1: 0.03, 2: 0.0, 3: 0.02, 4: 0.01}[opt['id']])
        row = card(opt['id'], isk[opt['id']])
        stamp = service.fallback_stamp(pid)
        result = {**row, "colonies": [], "hub": "Fictional drop-off", "warnings": [], "comparison_stamp": stamp}
        settings = routes._whatif_settings(base, opt)
        routes.GATE.remember(service.plan_key(pid, settings), result)
        return {**row, "_comparison_stamp": stamp}
    monkeypatch.setattr(routes, '_whatif_card', whatif_card)


def test_streamed_comparison_corrects_a_wider_card_once_every_card_is_in(pilot, monkeypatch):
    client, headers = pilot
    fake_cards(monkeypatch, {1: 50e6, 2: 80e6, 3: 95.4e6, 4: 89.7e6})
    r = client.post('/pi/api/whatif', json={'base': ON_P1, 'options': TIERS, 'stream': True}, headers=headers)
    events = [json.loads(x) for x in r.text.splitlines() if x.strip()]
    cards = [e['card'] for e in events if 'card' in e]
    assert [c['id'] for c in cards] == [2, 4, 3, 1, 4]                 # each card as it's ready, then the fix
    assert 'same_as' not in cards[1] and cards[1]['totals']['isk_per_day'] == 89.7e6
    assert cards[-1]['same_as'] == 3 and cards[-1]['totals']['isk_per_day'] == 95.4e6
    assert events[-1] == {'done': True}


def test_list_comparison_returns_corrected_cards_in_order(pilot, monkeypatch):
    client, headers = pilot
    fake_cards(monkeypatch, {1: 50e6, 2: 80e6, 3: 95.4e6, 4: 89.7e6})
    rows = client.post('/pi/api/whatif', json={'base': ON_P1, 'options': TIERS}, headers=headers).json()
    assert [r['id'] for r in rows] == [1, 2, 3, 4]
    assert rows[3]['same_as'] == 3 and rows[3]['totals']['isk_per_day'] == 95.4e6
    assert all('same_as' not in r for r in rows[:3])


def test_the_current_answer_shows_a_contained_plan_that_earns_more(pilot, monkeypatch):
    """#532: the current answer's card is no exception. Buying unanswered (no budget limit by default), "Buy whatever
    pays" showed 330M for more trips than own production's 346M: a plan those answers allow. It shows that plan."""
    client, headers = pilot
    fake_cards(monkeypatch, {1: 50e6, 2: 80e6, 3: 95.4e6, 4: 89.7e6})
    rows = client.post('/pi/api/whatif', json={'base': {'max_tier': 4}, 'options': TIERS}, headers=headers).json()
    assert rows[3]['same_as'] == 3 and rows[3]['totals']['isk_per_day'] == 95.4e6
    r = client.post('/pi/api/whatif', json={'base': {'max_tier': 4}, 'options': TIERS, 'stream': True}, headers=headers)
    cards = [json.loads(x)['card'] for x in r.text.splitlines() if '"card"' in x]
    assert len(cards) == 5 and cards[-1]['id'] == 4 and cards[-1]['same_as'] == 3   # the correction follows


def test_a_borrowed_plan_keeps_the_pilots_own_buying_answer(pilot, monkeypatch):
    """#543: "Buy whatever pays" showing the 5B card's plan said "your budget: 5.00B" once opened. The opened plan
    keeps the budget the pilot chose: no limit."""
    client, headers = pilot
    monkeypatch.setattr(service, "data_stamp", lambda pid: (pid, "fictional comparison"))
    monkeypatch.setattr(service.prices, "cached", lambda: {"at": time.time(), "failed": 0})
    monkeypatch.setattr(service.prices, "history_cached", lambda: {"at": None})
    isk = {'own': 50e6, 'b1': 80e6, 'b5': 95.4e6, 'free': 89.7e6}
    planned = {}

    async def whatif_card(pid, base, opt):
        row = card(opt['id'], isk[opt['id']])
        stamp = service.fallback_stamp(pid)
        settings = routes._whatif_settings(base, opt)
        result = {**row, "colonies": [], "hub": "Fictional drop-off", "warnings": [], "comparison_stamp": stamp,
                  "buying": {"enabled": settings.buy_inputs, "budget_isk": settings.input_budget_isk}}
        routes.GATE.remember(service.plan_key(pid, settings), result)
        planned[opt['id']] = (pid, settings)
        return {**row, "_comparison_stamp": stamp}
    monkeypatch.setattr(routes, '_whatif_card', whatif_card)
    rows = client.post('/pi/api/whatif', json={'base': {'buy_inputs': True}, 'options': BUYS}, headers=headers).json()
    assert rows[3]['same_as'] == 'b5'
    pid, settings = planned['free']
    opened = service.cached_plan(routes.GATE, service.plan_key(pid, settings))
    assert opened['totals']['isk_per_day'] == 95.4e6                       # the 5B card's plan...
    assert opened['buying'] == {"enabled": True, "budget_isk": 0.0}       # ...under the pilot's own answer
    pid, settings = planned['b5']
    assert service.cached_plan(routes.GATE, service.plan_key(pid, settings))['buying']['budget_isk'] == 5e9


def test_every_card_carries_the_answers_key_it_was_planned_for(pilot, monkeypatch):
    """#408: the page drops a card planned for answers it no longer shows, so each card names its answers."""
    client, headers = pilot
    fake_cards(monkeypatch, {1: 50e6, 2: 80e6, 3: 95.4e6, 4: 89.7e6})
    r = client.post('/pi/api/whatif', json={'base': ON_P1, 'options': TIERS, 'stream': True, 'basis': 'a1b2c3'},
                    headers=headers)
    cards = [json.loads(x)['card'] for x in r.text.splitlines() if '"card"' in x]
    assert len(cards) == 5 and all(c['basis'] == 'a1b2c3' for c in cards)   # the correction too
    assert all(not k.startswith('_') for c in cards for k in c)
    rows = client.post('/pi/api/whatif', json={'base': ON_P1, 'options': TIERS, 'basis': 'a1b2c3'}, headers=headers).json()
    assert all(row['basis'] == 'a1b2c3' for row in rows)
    # Anything but a short plain token is not echoed (it is only ever compared by the page).
    for odd in ('<b>x</b>', 'x' * 65, 7, None):
        rows = client.post('/pi/api/whatif', json={'base': ON_P1, 'options': TIERS, 'basis': odd}, headers=headers).json()
        assert all('basis' not in row for row in rows)


# ----------------------------------------------------------------------------- #246
def plan_with_batches(paid_per_day, held=False):
    return {
        'totals': {'isk_per_day': 80_000_000, 'buy_isk_per_day': 10_000_000},
        'colonies': [{'tax_per_day': 3_000_000}, {'tax_per_day': 2_000_000}],
        'sold': [{'item': 'Fictional Gel', 'isk_per_day': 90_000_000},
                 {'item': 'Fictional Dust', 'isk_per_day': 5_000_000}],
        'selling': {'net_per_day': paid_per_day, 'batches': [
            {'items': {'Fictional Gel': 100}, 'net': 1},
            {'items': {'Fictional Dust': 10}, 'net': -1, 'hold': held}]},
    }


def test_income_check_adds_up_the_two_daily_figures():
    c = service.income_check(plan_with_batches(94_000_000, held=True))
    assert c == {'paid': 94_000_000, 'plan': 80_000_000, 'customs': 5_000_000, 'inputs': 10_000_000,
                 'held': 5_000_000, 'fuel': 0, 'unpaid': 0, 'contracts_in': 0, 'other': 4_000_000}
    assert c['paid'] == c['plan'] + c['customs'] + c['inputs'] - c['held'] + c['other']
    c = service.income_check(plan_with_batches(95_000_000))
    assert c['held'] == 0 and c['other'] == 0


def test_income_check_needs_a_selling_plan():
    assert service.income_check({'totals': {'isk_per_day': 1}}) is None
    assert service.income_check({'totals': {'isk_per_day': 1}, 'selling': {'batches': []}}) is None


def test_a_new_build_never_serves_a_plan_the_previous_build_worked_out(monkeypatch):
    """Plans and answer cards are cached by the pilot's data stamp: it includes the running commit, so a deploy plans
    afresh instead of serving the previous planner's results until the next market refresh."""
    from astracore.core import releases
    monkeypatch.setattr(service.db, "list_characters", lambda pid: [])
    monkeypatch.setattr(service.store, "plan_generation", lambda pid: 0)
    monkeypatch.setattr(service.store, "planet_overrides", lambda pid: {})
    monkeypatch.setattr(service.store, "admin_defaults", lambda: {})
    monkeypatch.setattr(service.sde_loader, "stamp", lambda: "sde")
    monkeypatch.setattr(releases, "build", lambda: {"patch": 1, "commit": "aaaaaaa"})
    before = service.profile_stamp(1)
    monkeypatch.setattr(releases, "build", lambda: {"patch": 2, "commit": "bbbbbbb"})
    assert service.profile_stamp(1) != before and service.profile_stamp(1)[0] == 1


def test_a_narrower_answer_shows_a_wider_answers_plan_that_fits_it():
    """#553: Up to P4 made 315M with only P2 factories; Up to P2 showed 240M and Up to P3 304M. A plan built only up
    to P2 is an Up to P2 plan: Up to P2 and Up to P3 show it as their own (no "same as": the wider cards then say
    "Same plan as Up to P2"). A plan that buys nothing fits "own production only"; one within a budget fits it."""
    def tier_card(oid, isk, used):
        c = card(oid, isk)
        c['totals'].update(max_tier_used=used, buy_isk_per_day=0, capital_isk=0)
        c['tier_need'] = {'allowed': oid, 'used': used}
        return c
    fixed = {c['id']: c for c in service.same_plan_cards(
        TIERS, [tier_card(1, 240e6, 1), tier_card(2, 240.4e6, 2), tier_card(3, 304e6, 3), tier_card(4, 315e6, 2)])}
    assert set(fixed) == {2, 3}
    assert all(fixed[i]['totals']['isk_per_day'] == 315e6 and 'same_as' not in fixed[i] for i in (2, 3))
    assert fixed[2]['_found_by'] == 4 and fixed[2]['tier_need']['allowed'] == 2
    # a P4 plan that does build P4 fits no narrower answer
    assert service.same_plan_cards(TIERS, [tier_card(2, 240e6, 2), tier_card(4, 315e6, 4)]) == []
    # Buying: an unlimited plan that buys nothing is an own-production plan; one tying up 0.8B fits a 1B budget
    def buy_card(oid, isk, bought, capital):
        c = card(oid, isk)
        c['totals'].update(buy_isk_per_day=bought, capital_isk=capital)
        return c
    fixed = {c['id']: c for c in service.same_plan_cards(
        BUYS, [buy_card('own', 10e6, 0, 0), buy_card('b1', 12e6, 1e6, 0.5e9), buy_card('b5', 12e6, 1e6, 0.5e9),
               buy_card('free', 20e6, 5e6, 0.8e9)])}
    assert fixed['b1']['_found_by'] == 'free' and fixed['b5']['_found_by'] == 'free' and 'own' not in fixed
