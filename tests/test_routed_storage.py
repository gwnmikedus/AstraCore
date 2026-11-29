"""Factory plans and Operate restocks fit the storage routed to the plants (#406).

One Sterile Conduits factory: eight High-Tech Production Plants and one 10,000 m³ launchpad, as in
DalShooth's template. Offline: public recipe metadata, fictional planets and pilots."""
import json
import time
from pathlib import Path

import pytest

from astracore.modules.pi.planner import optimizer, upkeep
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data.sde_loader import PIData

METADATA = json.loads((Path(__file__).parent / 'fixtures/sterile_conduits_metadata.json').read_text())
PI = PIData.from_json(METADATA['pi'])
P4 = METADATA['target']                     # Sterile Conduits: 6 Smartfab Units + 6 Vaccines + 40 Water an hour
SMARTFAB, VACCINES, WATER = 2351, 28974, 3645
INPUT_COST = {SMARTFAB: {'jita': 100_000.0}, VACCINES: {'jita': 100_000.0}, WATER: {'jita': 500.0}}
LAUNCHPAD, CC, PLANT = 2544, 2524, 2475
PAD = 10_000


def _iso(t):
    return time.strftime('%Y-%m-%dT%H:%M:%SZ', time.gmtime(t))


def _colony(now, on_pad=(), cc_routed=False):
    """Pin 1 the launchpad, pin 2 the command center, pins 3-10 the plants, each routed to the pad
    for its three inputs and back with its product."""
    pins = [{'pin_id': 1, 'type_id': LAUNCHPAD, 'contents': [{'type_id': t, 'amount': q} for t, q in on_pad]},
            {'pin_id': 2, 'type_id': CC, 'contents': []}]
    pins += [{'pin_id': 3 + i, 'type_id': PLANT, 'schematic_id': 113} for i in range(8)]
    routes = []
    for p in range(3, 11):
        routes += [{'source_pin_id': 1, 'destination_pin_id': p, 'content_type_id': t, 'quantity': q}
                   for t, q in ((SMARTFAB, 6), (VACCINES, 6), (WATER, 40))]
        routes.append({'source_pin_id': p, 'destination_pin_id': 1, 'content_type_id': P4, 'quantity': 1})
    if cc_routed:
        routes.append({'source_pin_id': 1, 'destination_pin_id': 2, 'content_type_id': P4, 'quantity': 1})
    return {'planet_id': 1, 'last_update': _iso(now), 'pins': pins, 'links': [], 'routes': routes}


def _restock_load(u, on_pad_inputs=None):
    """Peak m³ of one restock: what's brought plus inputs already there, versus what it becomes."""
    per_day = {SMARTFAB: 1152, VACCINES: 1152, WATER: 7680}     # eight plants at full speed
    have = dict(on_pad_inputs or {})
    load = {t: u['restock'].get(PI.name(t), 0) + have.get(t, 0) for t in per_day}
    days = min(load[t] / q for t, q in per_day.items())         # the scarcest input stops the plants
    made = 192 * days * PI.volume(P4)
    return sum(q * PI.volume(t) for t, q in load.items()), made


@pytest.mark.parametrize('cc_routed', [False, True])
def test_operate_restock_for_an_empty_factory_fits_the_routed_launchpad(cc_routed):
    now = time.time()
    u = upkeep.colony_upkeep(PI, _colony(now, cc_routed=cc_routed), None, now)
    cap = PAD + (500 if cc_routed else 0)       # an unrouted command center doesn't count
    assert u['capacity_m3'] == cap and u['idle'] and u['next'] == 'restock'
    brought, made = _restock_load(u)
    assert brought <= cap and made <= cap
    assert brought == pytest.approx(cap, rel=0.01)             # and it uses the space it has
    assert u['restock_m3'] == pytest.approx(brought, abs=1)
    assert u['pickup_m3'] == 0
    assert u['full_out_m3_day'] == pytest.approx(192 * 50)


def test_operate_restock_with_products_on_the_pad_assumes_they_leave_on_the_visit():
    now = time.time()
    empty = upkeep.colony_upkeep(PI, _colony(now), None, now)
    full = upkeep.colony_upkeep(PI, _colony(now, on_pad=[(P4, 48)]), None, now)
    assert full['used_m3'] == 2_400 and full['pickup_m3'] == 2_400
    assert full['restock'] == empty['restock']                  # the 2,400 m³ goes out as the load comes in
    brought, made = _restock_load(full)
    assert brought <= PAD and made <= PAD


def test_operate_restock_tops_up_inputs_already_on_the_pad():
    now = time.time()
    have = {WATER: 3000, SMARTFAB: 200}
    u = upkeep.colony_upkeep(PI, _colony(now, on_pad=[(P4, 48), *have.items()]), None, now)
    assert u['pickup_m3'] == 2_400
    empty = upkeep.colony_upkeep(PI, _colony(now), None, now)
    assert u['restock']['Water'] < empty['restock']['Water']
    assert u['restock']['Smartfab Units'] < empty['restock']['Smartfab Units']
    brought, made = _restock_load(u, have)
    assert brought <= PAD and made <= PAD


def test_operate_explains_full_speed_against_the_plan():
    now = time.time()
    plan_col = {'product': 'Sterile Conduits', 'out_per_day': {'Sterile Conduits': 64.4}}
    u = upkeep.colony_upkeep(PI, _colony(now, on_pad=[(SMARTFAB, 1000), (VACCINES, 1000), (WATER, 7000)]),
                             plan_col, now)
    assert u['output']['full_speed'] == 192 and u['output']['planned'] == 64.4
    assert u['pace'] and '64.4 Sterile Conduits/day' in u['pace'] and '192/day' in u['pace']


# --- the plan --------------------------------------------------------------------------------
def _solve(cycle_days, **settings):
    kinds = ['Barren', 'Temperate', 'Gas', 'Ice', 'Lava', 'Oceanic', 'Plasma', 'Storm']
    planets = [{'planet_id': 100 + i, 'name': f'Fictional planet {i}', 'type': kinds[i % 8]} for i in range(8)]
    systems = {1: {'system_id': 1, 'name': 'Fictional system 1', 'security': -0.5, 'planets': planets,
                   'neighbours': []}}
    chars = [{'character_id': 1, 'name': 'Fictional pilot', 'slots': 1, 'ccu_level': 5, 'colonies': []}]
    s = Settings(max_tier=4, effort=100, hour_isk=0, per_planet=1, cycle_days=cycle_days, max_jumps=1,
                 max_systems=1, hub_system='Fictional system 1', **settings)
    return optimizer.plan(PI, s, {'systems': {'1': systems[1]}}, systems, chars, {P4: 2_000_000.0},
                          METADATA['templates'], head_yield=3000, buy=INPUT_COST)


def test_plan_capacity_leaves_out_the_unrouted_command_center():
    assert upkeep.plan_capacity({'hightech': 8, 'launchpads': 1}) == PAD
    assert upkeep.plan_capacity({'launchpads': 1, 'storage': 1}) == 22_000
    assert upkeep.plan_capacity({'basic': 2}) == 500              # nothing else to buffer with


@pytest.mark.parametrize('cycle', [1, 3])
def test_planned_p4_load_fits_one_launchpad_and_says_why_it_is_slower(cycle):
    res = _solve(cycle)
    assert 'error' not in res
    (col,) = [c for c in res['colonies'] if c['product_id'] == P4]
    b = col['upkeep']
    assert b['capacity_m3'] == PAD and not b['issues']
    assert upkeep.load_m3(b['in_m3_day'], b['out_m3_day'], cycle) <= PAD
    per_day = col['out_per_day']['Sterile Conduits']
    assert per_day * cycle * PI.volume(P4) <= PAD                # three days of product: no more than the pad
    if cycle == 3:
        assert per_day < 192 and b['pace']['storage_bound']
        assert b['pace']['busy_days'] < cycle and 'of full speed' in b['pace']['text']


def test_plan_buffer_flags_a_load_that_overflows_the_launchpad():
    # the v0.6.28 plan: 69.3/day for three days, checked against the launchpad alone
    col = {'kind': 'factory', 'layout': {'hightech': 8, 'launchpads': 1}, 'utilisation': 69.3 / 192,
           'in_per_day': {'Smartfab Units': 415.8, 'Vaccines': 415.8, 'Water': 2772},
           'out_per_day': {'Sterile Conduits': 69.3}}
    b = upkeep.plan_buffer(PI, col, 3)
    assert b['capacity_m3'] == PAD and b['fill_days'] < 3 and b['issues']
