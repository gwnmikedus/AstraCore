"""Saved input sources keep the plan's delivery assumption, with synthetic markets and tariffs only."""
import copy

import pytest

from astracore.modules.pi import service
from astracore.modules.pi.planner import checklist
from test_core import browser, eve  # noqa: F401
from test_planner import pi  # noqa: F401
from test_first_build import PLAN, CHARS, CC_BOOKS, _templates, ROUTES, AREA


def _active(sources, **settings):
    return {'result': {'hub': '7G-QIG', 'bought': [{'item': 'Biofuels', 'type_id': 2396, 'units_per_day': 1000,
                        'sources': sources}], 'totals': {'capital_isk': 987654},
                        'colonies': [{'tax_per_day': 1234}]},
            'settings': {'cycle_days': 2, 'use_self_haul': True, 'use_jita': True, 'use_amarr': False,
                         'use_local': False, **settings}}


def _source(channel='jita_self', units=1000, unit=500, goods=None):
    source = {'channel': channel, 'units_per_day': units, 'isk_per_unit': unit}
    if goods is not None:
        source['goods_isk_per_unit'] = goods
    return source


def _context(pi):
    return {'pi': pi, 'books': {2396: {'jita_sell': 900, 'amarr_sell': 1}}, 'area': AREA}


def test_self_haul_preserves_recorded_price_market_and_capital_despite_changed_quotes(pi, monkeypatch):
    from astracore.modules.pi.static_data import carrier
    monkeypatch.setattr(carrier, 'routes_cached', lambda: ROUTES)
    active = _active([_source()])
    before = copy.deepcopy(active)
    quote = service.restock_purchases(_context(pi), active)
    assert quote['landed'] == 1000000 and quote['hauling'] == 0 and quote['contracts'] == []
    assert quote['rows'][0]['market'] == 'jita' and quote['rows'][0]['qty'] == 2000
    assert quote['rows'][0]['haul_note'] == 'Own hauling (not priced).'      # the full note is said once per page (#370)
    assert quote['capital_isk'] == 987654 and quote['customs_per_day'] == 1234
    assert not quote['legacy_fallback'] and active == before


def test_courier_snapshot_breakdown_is_an_allowance_not_a_new_contract(pi):
    quote = service.restock_purchases(_context(pi), _active([_source('jita', unit=600, goods=500)], use_self_haul=False))
    assert quote['isk'] == 1000000 and quote['hauling'] == 200000 and quote['landed'] == 1200000
    assert quote['contracts'] == [] and not quote['combined_quotes']
    assert quote['rows'][0]['haul_note'] == 'Courier delivery assumed.'          # the caveat is a note (#543)
    assert 'not a current contract quote' in quote['rows'][0]['note']


def test_legacy_courier_combined_cost_is_never_invented_as_goods_or_extra_freight(pi):
    quote = service.restock_purchases(_context(pi), _active([_source('jita', unit=600)], use_self_haul=False))
    row = quote['rows'][0]
    assert quote['landed'] == 1200000 and quote['combined_quotes']
    assert row['goods_isk'] is None and row['haul_isk'] == 0
    assert 'combined' in row['note']


def test_mixed_sources_stay_split_and_whole_quantities_sum_to_one_round(pi):
    active = _active([_source('jita_self', 666.7), _source('amarr', 333.3, 700, goods=600)])
    quote = service.restock_purchases(_context(pi), active)
    assert [r['channel'] for r in quote['rows']] == ['jita_self', 'amarr']
    assert sum(r['qty'] for r in quote['rows']) == 2000
    assert quote['rows'][0]['haul_isk'] == 0 and quote['rows'][1]['haul_isk'] > 0


def test_legacy_missing_sources_uses_saved_self_haul_and_enabled_market_with_visible_fallback(pi, monkeypatch):
    from astracore.modules.pi.static_data import carrier
    monkeypatch.setattr(carrier, 'routes_cached', lambda: ROUTES)
    active = _active([])
    quote = service.restock_purchases(_context(pi), active)
    assert quote['legacy_fallback'] and quote['rows'][0]['market'] == 'jita'
    assert quote['landed'] == 1800000 and quote['hauling'] == 0 and not quote['contracts']
    active['settings'].pop('use_self_haul')
    unknown = service.restock_purchases(_context(pi), active)
    assert unknown['transport_unknown'] and not unknown['contracts']
    assert 'transport costs unknown' in unknown['rows'][0]['haul_note']


def test_first_build_uses_recorded_input_sources_and_no_courier_for_self_haul(pi):
    plan = copy.deepcopy(PLAN)
    plan['hub'] = '7G-QIG'
    plan['bought'] = _active([_source()])['result']['bought']
    result = checklist.build(pi, plan, CHARS, CC_BOOKS, _templates(),
                             {'cycle_days': 2, 'use_self_haul': True}, area=AREA, courier_routes=ROUTES)
    fuel = next(row for row in result['supplies'] if row['item'] == 'Biofuels')
    assert fuel['plan_quote'] and fuel['market'] == 'jita'
    assert fuel['landed_isk'] == fuel['qty'] * 500 and fuel['haul_isk'] == 0
    assert result['hauling']['contracts'] == []
    assert all(row['haul_isk'] == 0 for row in result['command_centers'])


def test_legacy_courier_fallback_is_current_quantity_specific_quote(pi, monkeypatch):
    from astracore.modules.pi.static_data import carrier
    monkeypatch.setattr(carrier, 'routes_cached', lambda: ROUTES)
    quote = service.restock_purchases(_context(pi), _active([], use_self_haul=False))
    assert quote['legacy_fallback'] and quote['hauling'] == 10000000
    assert quote['landed'] == quote['isk'] + quote['hauling']
    assert quote['contracts'] and not quote['rows'][0].get('plan_quote')


def test_new_source_snapshot_records_goods_without_recalculating_unit_allowance(pi):
    from astracore.modules.pi.settings import Settings
    result = _active([_source('jita', unit=600)])['result']
    context = {**_context(pi), 's': Settings(), 'books': {2396: {'jita_sell': 500}}}
    service._buy_side(context, result)
    source = result['bought'][0]['sources'][0]
    assert source['isk_per_unit'] == 600 and source['goods_isk_per_unit'] == 500
    quote = service.restock_purchases(context, {'result': result, 'settings': {'cycle_days': 2}})
    assert quote['rows'][0]['haul_isk'] == 200000 and not quote['combined_quotes']


def test_mixed_source_starter_multibuy_aggregates_same_item_across_markets(pi):
    plan = copy.deepcopy(PLAN)
    plan['hub'] = '7G-QIG'
    plan['bought'] = _active([_source('jita_self', 600), _source('amarr', 400, 700, goods=600)])['result']['bought']
    result = checklist.build(pi, plan, CHARS, CC_BOOKS, _templates(),
                             {'cycle_days': 2, 'use_self_haul': True}, area=AREA, courier_routes=ROUTES)
    rows = [row for row in result['supplies'] if row['item'] == 'Biofuels']
    multibuy = dict(line.split('\t') for line in result['supplies_multibuy'].splitlines())
    assert len(rows) == 2
    assert int(multibuy['Biofuels']) == sum(row['qty'] for row in rows) == 1920


@pytest.mark.parametrize('mode', ['legacy', 'mixed'])
def test_real_shopping_exports_keep_split_source_quantities_and_unknown_components(browser, eve, pi, monkeypatch, mode):
    import csv
    import io
    from astracore.modules.pi import store
    from astracore.modules.pi.settings import Settings
    from test_first_build import _saved_plan
    c = browser()
    pid, plan = _saved_plan(c, eve, pi, monkeypatch, name='Purchase Export Tester')
    plan = copy.deepcopy(plan)
    plan['hub'] = '7G-QIG'
    sources = ([_source('jita', unit=600)] if mode == 'legacy' else
               [_source('jita_self', 600), _source('amarr', 400, 700, goods=600)])
    plan['bought'] = _active(sources)['result']['bought']
    rid = store.save_plan_run(pid, 'Input quote', Settings(cycle_days=2, use_self_haul=True), plan, active=True)
    response = c.get(f'/pi/export/shopping.csv?plan={rid}')
    assert response.status_code == 200
    rows = [row for row in csv.DictReader(io.StringIO(response.text))
            if row['section'] == 'starter_stock' and row['item'] == 'Biofuels']
    assert sum(int(row['qty']) for row in rows) == 1920
    assert all(row['quote_basis'] == 'saved plan unit quote' for row in rows)
    md = c.get(f'/pi/export/plan.md?plan={rid}').text
    assert 'Biofuels\t1920' in md
    assert 'no courier route to your drop-off is known' not in md
    if mode == 'legacy':
        assert len(rows) == 1 and rows[0]['isk'] == rows[0]['haul_isk'] == ''
        assert rows[0]['landed_isk'] == '1152000'
        assert 'combined' in rows[0]['notes'] and 'Included in combined quote' in md
        assert rows[0]['hauling'] == 'Courier delivery assumed.'             # a short column; notes apart (#543)
    else:
        assert len(rows) == 2 and rows[0]['where'] != rows[1]['where']


@pytest.mark.parametrize('flat', [False, True])
def test_current_courier_row_fees_reconcile_to_full_contract_including_flat_only_tariffs(pi, flat):
    routes = [{**route, 'min_fee': 50000, 'per_m3': 0 if flat else 13,
               'collateral_pct': 0 if flat else 0.3} for route in ROUTES]
    quote = checklist.purchases(pi, {}, {'Biofuels': 10, 'Water': 11},
                                 {2396: {'jita_sell': 10}, 3645: {'jita_sell': 13}}, False, '7G-QIG', AREA,
                                 routes, settings={'use_self_haul': False, 'use_jita': True,
                                                   'use_amarr': False, 'use_local': False})
    freight = sum(contract['fee'] for contract in quote['contracts'])
    assert freight == 50000 and sum(row['haul_isk'] for row in quote['stock']) == freight
    assert sum(row['landed_isk'] for row in quote['stock']) == sum(row['isk'] for row in quote['stock']) + freight
    if flat:
        assert all(row['haul_isk'] > 0 for row in quote['stock'])
