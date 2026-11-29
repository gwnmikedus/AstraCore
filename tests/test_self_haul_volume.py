"""Own-trip volume, trip time and bought-input share (#379). Fictional space and synthetic books only."""
from astracore.modules.pi import service, store
from astracore.modules.pi.planner import compare, haul
from astracore.modules.pi.settings import HOUR_DEFAULTS, Settings
from test_core import browser, csrf, eve, me, new_id, sso_login  # noqa: F401
from test_planner import pi  # noqa: F401
from test_self_haul_plans import outside_context

SELF = {'use_self_haul': True, 'use_buyback': False, 'use_local': False,
        'use_jita': True, 'use_amarr': True, 'use_sell_orders': False}


def plan(out_m3, bought_units=0.0, *, sales=100e6, buy_isk=0.0, channel='jita_self', buy_channel='jita_self'):
    """A solved plan as the trip estimate reads it: sell batches per batch, bought inputs per day."""
    bought = []
    if bought_units:
        bought.append({'item': 'Example input', 'units_per_day': bought_units, 'm3_per_week': bought_units * 7 * 0.75,
                       'sources': [{'channel': buy_channel, 'units_per_day': bought_units}]})
    return {'selling': {'batches': [{'channel': channel, 'm3': out_m3, 'net': 1}]},
            'bought': bought, 'sold': [{'isk_per_day': sales}],
            'totals': {'buy_isk_per_day': buy_isk, 'colonies': 4, 'restarts_per_week': 0, 'systems': 1,
                       'factories': 4, 'm3_per_week': 0}}


def test_trip_counts_products_out_and_bought_inputs_back_per_batch():
    s = Settings(ship_every_days=7, effort=50, hour_isk=-1)
    t = haul.trip(plan(20000, bought_units=1000, buy_isk=10e6), s)
    assert t['out_m3'] == 20000
    assert t['in_m3'] == 1000 * 0.75 * 7          # a batch's worth of inputs, per unit volume
    assert t['trip_m3'] == 20000 and t['trips'] == 1 and not t['over_capacity']
    assert t['minutes_per_week'] == haul.TRIP_MINUTES   # one round trip a week
    # valued at the same hour as the planner's upkeep weights (settings.hour_value)
    assert t['isk_per_day'] == round(HOUR_DEFAULTS['balanced'] * haul.TRIP_MINUTES / 60 / 7)
    assert not t['inputs_dominate'] and t['bought_share'] == 0.1


def test_trip_past_a_freighter_load_needs_several_loads_and_more_time():
    s = Settings(ship_every_days=7, effort=100, hour_isk=-1)      # max ISK: time valued at 0
    t = haul.trip(plan(955000), s)
    assert t['over_capacity'] and t['trips'] == 3
    assert t['minutes_per_week'] == 3 * haul.TRIP_MINUTES
    assert t['isk_per_day'] == 0
    assert '955,000 m³' in haul.volume_text(t) and '3 loads' in haul.volume_text(t)


def test_bought_inputs_dominate_when_they_cost_half_of_sales_or_more():
    s = Settings()
    t = haul.trip(plan(50000, bought_units=5000, sales=1000e6, buy_isk=678e6), s)
    assert t['inputs_dominate'] and t['bought_share'] == 0.678
    assert '68%' in haul.inputs_text(t)
    assert not haul.trip(plan(50000, bought_units=5000, sales=1000e6, buy_isk=300e6), s)['inputs_dominate']


def test_no_trip_without_self_haul_and_courier_bought_inputs_dont_count():
    s = Settings()
    assert haul.trip(plan(50000, channel='jita_buy'), s) is None
    assert haul.trip({'error': 'x'}, s) is None
    t = haul.trip(plan(1000, bought_units=5000, buy_channel='jita'), s)
    assert t['in_m3'] == 0                       # a courier brings these in, not you


def test_time_estimate_includes_the_trip_for_self_haul_plans():
    s = Settings(ship_every_days=7)
    res = plan(955000)
    base = compare.plan_facts(res, s)['minutes_per_week']
    res['self_haul_trip'] = haul.trip(res, s)
    facts = compare.plan_facts(res, s)
    assert facts['trip_minutes_per_week'] == 3 * haul.TRIP_MINUTES
    assert facts['minutes_per_week'] == round(base + 3 * haul.TRIP_MINUTES, 1)


def test_selling_compares_own_production_with_bought_inputs_and_warns(browser, eve, pi, monkeypatch):
    outside_context(monkeypatch, pi)
    monkeypatch.setattr(haul, 'TRIP_CAPACITY_M3', 5000)   # this small fixture's batch is past a "load"
    monkeypatch.setattr(haul, 'trip_isk', lambda s, dropoff: {})   # about the warning, not the trip charge (#386, #448)
    client = browser()
    sso_login(client, eve, new_id(), 'Fictional hauling pilot')
    pid = me(client)
    store.save_settings(pid, Settings(effort=50, max_tier=2, max_systems=0, max_jumps=1, hub_system='HUB',
                                      selected_constellations=[1], **SELF))
    headers = {'X-CSRF-Token': csrf(client)}
    options = [{'id': 'self_own', 'patch': {**SELF, 'buy_inputs': False, 'input_budget_isk': 0}},
               {'id': 'self', 'patch': {**SELF, 'buy_inputs': True, 'input_budget_isk': 0}}]
    cards = {c['id']: c for c in client.post('/pi/api/whatif', json={'base': {}, 'options': options},
                                             headers=headers).json()}
    own, bought = cards['self_own'], cards['self']
    for card in (own, bought):
        trip = card['self_haul_trip']
        assert trip and trip['trip_m3'] > 0 and trip['over_capacity'] and trip['trips'] > 1
        assert card['facts']['trip_minutes_per_week'] == trip['minutes_per_week'] > 0
    assert own['self_haul_trip']['in_m3'] == 0 and not own['self_haul_trip']['inputs_dominate']
    assert not own['totals']['buy_isk_per_day']
    if bought['totals']['buy_isk_per_day']:
        assert bought['self_haul_trip']['in_m3'] > 0

    result = client.post('/pi/api/suggest', json=options[0]['patch'], headers=headers).json()
    codes = {w['code']: w for w in result['warnings']}
    assert 'self_haul_volume' in codes and codes['self_haul_volume']['level'] == 'warn'
    assert 'sell' in codes['self_haul_volume']['steps']
    assert 'self_haul_inputs' not in codes
    assert 'a week of your time' in codes['self_haul']['text']
