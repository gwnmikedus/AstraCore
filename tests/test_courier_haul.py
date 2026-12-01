"""Courier legs per contract and bought-input share for courier plans (#390). Fictional space and synthetic books only."""
from astracore.modules.pi import service, store
from astracore.modules.pi.planner import haul, selling
from astracore.modules.pi.settings import Settings
from test_core import browser, csrf, eve, me, new_id, sso_login  # noqa: F401
from test_planner import pi  # noqa: F401
from test_self_haul_plans import outside_context

JITA = selling.carrier.JITA
COURIER = {'use_self_haul': False, 'use_buyback': False, 'use_local': False,
           'use_jita': True, 'use_amarr': False, 'use_sell_orders': False}


def routes(max_out=60000, max_in=340000, pickup='PICKUP', min_fee=1e6):
    return [{'origin': pickup, 'dest': JITA, 'min_fee': min_fee, 'per_m3': 1, 'collateral_pct': 1, 'max_m3': max_out},
            {'origin': JITA, 'dest': pickup, 'min_fee': min_fee, 'per_m3': 1, 'collateral_pct': 1, 'max_m3': max_in}]


def plan(out_m3, bought_units=0.0, *, sales=100e6, buy_isk=0.0, channel='jita_sell', buy_channel='jita',
         pickup='PICKUP'):
    """A solved courier plan as the check reads it: sell batches per batch, bought inputs per day."""
    bought = []
    if bought_units:
        bought.append({'item': 'Example input', 'units_per_day': bought_units, 'm3_per_week': bought_units * 7 * 0.75,
                       'sources': [{'channel': buy_channel, 'units_per_day': bought_units}]})
    batch = {'channel': channel, 'm3': out_m3, 'net': 1}
    if not channel.endswith('_self'):
        batch['contract'] = {'type': 'Courier', 'from': pickup, 'to': JITA}
    return {'selling': {'batches': [batch], 'origin': pickup, 'dropoff': 'HOME'},
            'bought': bought, 'sold': [{'isk_per_day': sales}],
            'totals': {'buy_isk_per_day': buy_isk}}


def test_each_courier_leg_is_checked_against_its_routes_max_per_contract():
    s = Settings(ship_every_days=7)
    # 7 days of 13,000 units/day at 0.75 m³ = 68,250 m³ of inputs back; 130,000 m³ of products out
    c = haul.courier(plan(130000, bought_units=13000, sales=100e6, buy_isk=86e6), s, routes())
    legs = {leg['direction']: leg for leg in c['legs']}
    assert legs['out'] == {'direction': 'out', 'hub': 'Jita', 'from': 'PICKUP', 'to': 'Jita', 'm3': 130000,
                           'max_m3': 60000, 'contracts': 3}
    assert legs['in']['m3'] == 68250 and legs['in']['max_m3'] == 340000 and legs['in']['contracts'] == 1
    assert legs['in']['from'] == 'Jita' and legs['in']['to'] == 'PICKUP'
    assert c['over_capacity'] and c['contracts'] == 4 and c['pickup'] == 'PICKUP'
    assert c['trip_m3'] == 130000 and c['capacity_m3'] == 60000      # the fullest leg
    assert c['inputs_dominate'] and c['bought_share'] == 0.86
    text = haul.courier_volume_text(c)
    assert 'PICKUP → Jita 130,000 m³' in text and '60,000 m³ per contract' in text and '3 contracts' in text
    assert 'Jita → PICKUP' not in text                                 # that leg fits one contract


def test_inputs_back_past_the_contract_maximum_warn_like_the_issue():
    # #390: about 704,000 m³ a week of inputs against 340,000 m³ per contract Jita → pickup
    s = Settings(ship_every_days=7)
    c = haul.courier(plan(10000, bought_units=134096, sales=700e6, buy_isk=603e6), s, routes())
    legs = {leg['direction']: leg for leg in c['legs']}
    assert legs['in']['m3'] == 704004 and legs['in']['contracts'] == 3
    assert legs['out']['contracts'] == 1
    assert c['over_capacity'] and c['inputs_dominate']


def test_fitting_courier_plan_has_no_warning_and_buy_orders_count_as_couriered():
    s = Settings(ship_every_days=14)
    c = haul.courier(plan(20000, bought_units=1000, buy_isk=5e6, buy_channel='jita_order'), s, routes())
    assert not c['over_capacity'] and not c['inputs_dominate'] and c['contracts'] == 2
    assert c['in_m3'] == 1000 * 0.75 * 14


def test_no_courier_check_for_own_trips_holds_or_unknown_routes():
    s = Settings()
    assert haul.courier(plan(50000, channel='jita_self', buy_channel='jita_self'), s, routes()) is None
    held = plan(50000)
    held['selling']['batches'][0]['hold'] = True
    assert haul.courier(held, s, routes()) is None
    assert haul.courier(plan(50000), s, []) is None                   # no route: nothing to check against
    assert haul.courier({'error': 'x'}, s, routes()) is None
    own_trip = haul.trip(plan(1000, bought_units=5000, buy_channel='jita'), s)
    assert own_trip is None                                            # couriered inputs aren't your trip


def test_courier_plans_warn_per_contract_and_compare_own_production(browser, eve, pi, monkeypatch):
    outside_context(monkeypatch, pi)
    # 1 m³ a contract, and (#546: each contract pays the minimum fee) next to no minimum fee
    monkeypatch.setattr(selling.carrier, 'routes_cached', lambda: routes(max_out=1, max_in=1, pickup='HUB', min_fee=0))
    client = browser()
    sso_login(client, eve, new_id(), 'Fictional courier pilot')
    pid = me(client)
    store.save_settings(pid, Settings(effort=50, max_tier=2, max_systems=0, max_jumps=1, hub_system='HUB',
                                      selected_constellations=[1], **COURIER))
    headers = {'X-CSRF-Token': csrf(client)}
    options = [{'id': 'courier_own', 'patch': {**COURIER, 'buy_inputs': False, 'input_budget_isk': 0}},
               {'id': 'courier', 'patch': {**COURIER, 'buy_inputs': True, 'input_budget_isk': 0}}]
    cards = {c['id']: c for c in client.post('/pi/api/whatif', json={'base': {}, 'options': options},
                                             headers=headers).json()}
    own, bought = cards['courier_own'], cards['courier']
    assert own['courier_haul'] and own['courier_haul']['over_capacity']
    assert own['courier_haul']['in_m3'] == 0 and not own['courier_haul']['inputs_dominate']
    assert not own['self_haul_trip']
    if bought['totals']['buy_isk_per_day']:
        assert bought['courier_haul']['in_m3'] > 0

    result = client.post('/pi/api/suggest', json=options[0]['patch'], headers=headers).json()
    codes = {w['code']: w for w in result['warnings']}
    assert codes['courier_volume']['level'] == 'warn' and 'sell' in codes['courier_volume']['steps']
    assert 'per contract' in codes['courier_volume']['text']
    assert 'courier_inputs' not in codes and 'self_haul_volume' not in codes
    assert result['courier_haul']['pickup'] == 'HUB'


def test_saved_plans_without_the_courier_check_still_summarise():
    summary = service.whatif_summary({'totals': {}, 'colonies': [], 'hub': 'HUB', 'selling': {}}, Settings())
    assert summary['courier_haul'] is None
