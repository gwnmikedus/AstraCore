"""#410: where a higher-tier candidate dropped out, and which cap holds a planned factory below full speed.

Offline: public SDE recipes and DalShooth structure counts (tests/fixtures/sterile_conduits_metadata.json),
fictional prices, books and planets."""
import json
from pathlib import Path

import pytest

from astracore.modules.pi.planner import dropouts, optimizer
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data.sde_loader import PIData

STERILE, SMARTFAB, WATER, VACCINES = 2875, 2351, 3645, 28974
META = json.loads((Path(__file__).parent / 'fixtures/sterile_conduits_metadata.json').read_text())
PI = PIData.from_json(META['pi'])
TEMPLATES = META['templates']
# Fictional market: one Sterile Conduits sells for 1.3M; its inputs cost 60k, 60k and 300 ISK landed.
PRICES = {STERILE: 1.3e6, SMARTFAB: 50e3, VACCINES: 50e3, WATER: 250}
BUY = {SMARTFAB: {'jita': 60e3}, VACCINES: {'jita': 60e3}, WATER: {'jita': 300}}


def settings(**kw):
    base = dict(max_tier=4, effort=100, hour_isk=0, cycle_days=1, ship_every_days=1, poco_tax_pct=5,
                use_self_haul=False, buy_inputs=True, hub_system='Jita')
    base.update(kw)
    return Settings(**base)


def judge(s=None, *, templates=TEMPLATES, max_ccu=5, planets=('Barren',), prices=PRICES, buy=BUY, cap=None,
          per_colony=None):
    s = s or settings()
    return dropouts.candidate(PI, s, STERILE, templates, max_ccu, set(planets), prices, buy, cap,
                              optimizer.capital_days(s), per_colony)


def codes(row):
    return [r['code'] for r in row['reasons']]


def test_a_candidate_that_passes_every_gate_runs_at_full_speed_and_says_what_it_nets():
    row = judge()
    assert row['util'] == 1 and row['per_day'] > 0
    assert row['code'] == 'margin' and 'solver found better uses' in row['text']


@pytest.mark.parametrize('kw, code, words', [
    (dict(s=settings(product_blacklist=['sterile conduits'])), 'never', 'Never produce'),
    (dict(templates=[t for t in TEMPLATES if t.get('product_id') != STERILE]), 'template', 'No DalShooth template'),
    (dict(max_ccu=2), 'skill', 'Command Center Upgrades 3; your best character has 2'),
    (dict(planets=('Gas', 'Lava')), 'planet', 'Barren or Temperate'),
    (dict(prices={k: v for k, v in PRICES.items() if k != STERILE}), 'quote', 'No buyer price for Sterile Conduits'),
])
def test_template_skill_planet_and_quote_gates_rule_a_candidate_out(kw, code, words):
    row = judge(**kw)
    assert row['code'] == code and words in row['text']
    assert row['util'] is None and row['per_day'] is None


def test_a_missing_input_quote_outranks_every_cap():
    row = judge(settings(cycle_days=3), buy={k: v for k, v in BUY.items() if k != WATER},
                prices={k: v for k, v in PRICES.items() if k != WATER})
    assert row['code'] == 'input_quote' and 'No seller quote for Water' in row['text']
    assert row['per_day'] is None   # an input without any price can't be costed


def test_buying_off_means_an_input_chain_of_its_own():
    row = judge(buy={})
    assert row['code'] == 'own_chain' and 'Buying inputs is off' in row['text']


def test_a_thin_input_book_caps_the_speed():
    row = judge(cap={VACCINES: {'jita': 100.0}, SMARTFAB: {'jita': 1e6}, WATER: {'jita': 1e7}})
    assert row['code'] == 'thin_book'
    assert row['util'] == pytest.approx(100 / 1152, abs=1e-3)
    assert 'about 100 Vaccines/day' in row['text'] and '1,152/day at full speed' in row['text']


def test_a_binding_input_budget_caps_the_speed():
    s = settings(input_budget_isk=100e6)
    row = judge(s)
    cost = (1152 * 60e3 * 2 + 7680 * 300) * optimizer.capital_days(s)
    assert row['code'] == 'budget' and row['util'] == pytest.approx(100e6 / cost, abs=1e-3)
    assert 'input budget is 100.0M' in row['text']


def test_binding_output_storage_caps_the_speed():
    row = judge(settings(cycle_days=3))
    room = 10_000 * dropouts.HEADROOM   # its one launchpad; the command center isn't on its routes (#406)
    per_cycle = (1152 * 3 * 2 + 7680 * 0.38) * 3
    assert row['code'] == 'storage' and row['util'] == pytest.approx(room / per_cycle, abs=1e-3)
    assert 'launchpad holds one 3-day restock only at' in row['text']


def test_the_cap_that_allows_the_lowest_speed_binds_and_every_cap_is_listed():
    row = judge(settings(cycle_days=3, input_budget_isk=50e6))
    assert row['code'] == 'budget'
    assert {'budget', 'storage'} <= set(codes(row))


def test_a_loss_at_any_speed_is_the_margin_not_the_cap():
    row = judge(settings(cycle_days=3), prices={**PRICES, STERILE: 500e3})
    assert row['code'] == 'margin' and 'would lose about' in row['text'] and row['per_day'] < 0


def test_a_capped_candidate_compares_what_it_nets_with_the_plans_colonies():
    row = judge(settings(cycle_days=3), per_colony=1e9)
    assert row['code'] == 'storage'
    assert "At that speed one colony nets about" in row['text'] and "average 1.0B" in row['text']


def test_thin_bids_flag_a_shipment_the_buy_orders_cannot_take():
    rows = {'4': [judge(per_colony=1e9)]}
    books = {STERILE: {'jita_buy': 1.3e6, 'jita_buy_depth': [[1.3e6, 50]]}}
    dropouts.thin_bids(PI, settings(), books, {STERILE: {'jita_buy': 1.25e6}}, rows)
    row = rows['4'][0]
    assert row['code'] == 'thin_book' and 'take only 50 of the 192 Sterile Conduits' in row['text']
    deep = {'4': [judge()]}
    dropouts.thin_bids(PI, settings(), {STERILE: {'jita_buy': 1.3e6, 'jita_buy_depth': [[1.3e6, 1e4]]}},
                       {STERILE: {'jita_buy': 1.25e6}}, deep)
    assert 'thin_book' not in codes(deep['4'][0])
    unloaded = {'4': [judge()]}   # a book that didn't load says nothing about buyers
    dropouts.thin_bids(PI, settings(), {STERILE: {'jita_buy': 1.3e6}}, {STERILE: {'jita_buy': 1.25e6}}, unloaded)
    assert 'thin_book' not in codes(unloaded['4'][0])


@pytest.mark.parametrize('args, limit', [
    ((1.0, 0.4, {}, set(), False), None),
    ((0.4, 0.4, {SMARTFAB: 10}, {SMARTFAB}, True), 'storage'),
    ((0.2, 0.4, {SMARTFAB: 10}, {SMARTFAB}, True), 'thin_book'),
    ((0.2, None, {SMARTFAB: 10}, set(), True), 'budget'),
    ((0.2, None, {SMARTFAB: 0}, set(), True), 'inputs'),
    ((0.2, None, {}, set(), False), 'inputs'),
])
def test_a_row_names_the_cap_that_actually_binds(args, limit):
    assert dropouts.row_limit(*args) == limit


def one_slot(s, prices):
    planet = {'planet_id': 1, 'name': 'Fictional Barren I', 'type': 'Barren'}
    systems = {1: {'system_id': 1, 'name': 'Jita', 'security': 0.9, 'planets': [planet], 'neighbours': []}}
    area = {'systems': {'1': systems[1]}}
    chars = [{'character_id': 1, 'name': 'Fictional pilot', 'slots': 1, 'ccu_level': 5, 'colonies': []}]
    return optimizer.plan(PI, s, area, systems, chars, prices, TEMPLATES, buy=BUY, head_yield=3000)


def test_a_storage_capped_p4_row_says_storage_not_inputs():
    res = one_slot(settings(cycle_days=3, max_systems=1, max_jumps=0), PRICES)
    p4 = next(c for c in res['colonies'] if c['product_id'] == STERILE)
    assert p4['utilisation'] < 0.99 and p4['limit'] == 'storage'
    assert 'storage_share' not in p4


def test_a_plan_below_p4_explains_where_p4_dropped_out():
    res = one_slot(settings(cycle_days=3, max_systems=1, max_jumps=0), {**PRICES, STERILE: 500e3})
    need = res['tier_need']
    assert need['used'] < 4 and need['allowed'] == 4
    p4 = need['dropouts']['4']
    assert p4[0]['product'] == 'Sterile Conduits' and p4[0]['code'] == 'margin'


def test_a_tiny_budget_is_the_reason_even_when_restock_time_makes_that_speed_lose():
    row = judge(settings(input_budget_isk=5e6, effort=0))
    assert row['per_day'] < 0                     # the restock visit costs more than so little output earns
    assert row['code'] == 'budget' and 'At that speed one colony would lose about' in row['text']
    assert 'It can run at 2%' in row['text']
    assert dropouts._pct(0.003) == 'under 1%' and dropouts._pct(0) == '0%'


def test_thin_bids_name_a_coalition_market_without_crashing():
    """A coalition market (UALX-3, on by default) is no key of demand.MARKET_LABELS: the reason names it through
    demand.market_label instead of failing the whole plan with a KeyError (nullsec audit, 2026-12-01)."""
    rows = {'4': [judge(per_colony=1e9)]}
    books = {STERILE: {'ualx3_buy': 1.3e6, 'ualx3_buy_depth': [[1.3e6, 50]]}}
    dropouts.thin_bids(PI, settings(), books, {STERILE: {'ualx3_buy': 1.25e6}}, rows)
    row = rows['4'][0]
    assert row['code'] == 'thin_book' and 'take only 50 of the 192 Sterile Conduits' in row['text']
