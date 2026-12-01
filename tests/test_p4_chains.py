"""Offline higher-tier regression using public SDE and DalShooth structure-count metadata."""
import json
from pathlib import Path

from astracore.modules.pi.planner import optimizer
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data.sde_loader import PIData


def scenario():
    metadata = json.loads((Path(__file__).parent / 'fixtures/sterile_conduits_metadata.json').read_text())
    pi = PIData.from_json(metadata['pi'])
    kinds = ['Barren', 'Temperate', 'Gas', 'Ice', 'Lava', 'Oceanic', 'Plasma', 'Storm']
    planets = [{'planet_id': 100 + i, 'name': f'Fictional planet {i}', 'type': kinds[i % 8]} for i in range(30)]
    systems = {i + 1: {'system_id': i + 1, 'name': f'Fictional system {i + 1}', 'security': -0.5,
                      'planets': planets[i * 10:(i + 1) * 10],
                      'neighbours': [j for j in range(1, 4) if j != i + 1]} for i in range(3)}
    area = {'systems': {str(k): v for k, v in systems.items()}}
    chars = [{'character_id': i + 1, 'name': f'Fictional pilot {i + 1}', 'slots': 6,
              'ccu_level': 5, 'colonies': []} for i in range(5)]
    s = Settings(max_tier=4, effort=100, hour_isk=0, cross_character=True, per_planet=1, cycle_days=1,
                 max_jumps=3, max_systems=3, hub_system='Fictional system 1')
    return pi, s, area, systems, chars, metadata['target'], metadata['templates']


def test_every_tier_offers_every_usable_factory_site():
    """P2 too: two representative planets capped a P2 plan at two factories per system, below an Up to P3 plan
    made of P2 factories only."""
    system = {'planets': [{'planet_id': i, 'type': kind} for i, kind in
                         enumerate(['Barren', 'Temperate', 'Gas', 'Lava', 'Shattered', 'Unknown'])]}
    for tier in (2, 3, 4):
        assert optimizer._factory_planets(system, tier) == {0, 1, 2, 3}


def test_self_supplied_p4_chain_fits_within_thirty_slots():
    pi, settings, area, systems, chars, target, templates = scenario()
    # Deliberately make this P4 valuable: this tests feasibility, not a market-profit promise.
    result = optimizer.plan(pi, settings, area, systems, chars, {target: 1e9}, templates, head_yield=3000)
    assert 'error' not in result
    p4 = [c for c in result['colonies'] if c['product_id'] == target]
    assert p4 and 0.02 <= p4[0]['utilisation'] <= 1
    assert result['totals']['colonies'] <= 30
    assert result['totals']['max_tier_used'] == 4
    assert {2, 3, 4} <= {c['tier'] for c in result['colonies']}
    assert sum(c['kind'] == 'factory' for c in result['colonies']) > 6


def test_factories_counted_per_system_land_on_allowed_planets():
    """Factories are solved as counts per system and then given planets: never more of your miners on a planet
    than `per_planet`, never more colonies than one per character, and every P4 factory on a high-tech planet."""
    from astracore.modules.pi.static_data.pi_rules import HIGH_TECH_PLANETS
    pi, settings, area, systems, chars, target, templates = scenario()
    result = optimizer.plan(pi, settings, area, systems, chars, {target: 1e9}, templates, head_yield=3000)
    assert 'error' not in result
    planet_type = {p['planet_id']: p['type'] for sys in systems.values() for p in sys['planets']}
    per_planet, miners = {}, {}
    for c in result['colonies']:
        per_planet[c['planet_id']] = per_planet.get(c['planet_id'], 0) + 1
        if c['kind'] == 'miner':
            miners[c['planet_id']] = miners.get(c['planet_id'], 0) + 1
        if c['kind'] == 'factory' and c['tier'] == 4:
            assert planet_type[c['planet_id']] in HIGH_TECH_PLANETS
    assert max(miners.values()) <= settings.per_planet
    assert max(per_planet.values()) <= len(chars)


def test_factories_share_planets_one_per_character_in_a_small_home():
    """#520: "one of mine per planet" limits miners (they share deposits). Factories use no deposits, so five
    characters in one system with few planets put several factories on a planet: never more colonies on a planet
    than characters (EVE's rule, each character one per planet), and every character's colonies on different
    planets."""
    pi, settings, area, systems, chars, target, templates = scenario()
    home = dict(systems[1], planets=systems[1]['planets'][:4], neighbours=[])
    settings.max_jumps, settings.max_systems = 0, 1
    settings.max_tier, settings.cross_character, settings.buy_inputs = 2, False, True
    p1 = [t for t in pi.items if pi.tier(t) == 1]
    prices = {t: 20000.0 for t in pi.items if pi.tier(t) == 2}
    prices.update({t: 100.0 for t in p1})
    buy, cap = {t: {'jita': 50.0} for t in p1}, {t: {'jita': 1e9} for t in p1}
    result = optimizer.plan(pi, settings, {'systems': {'1': home}}, {1: home}, chars, prices, templates,
                            head_yield=3000, buy=buy, buy_cap=cap)
    assert 'error' not in result, result
    on_planet, miners, owned = {}, {}, set()
    for c in result['colonies']:
        on_planet[c['planet_id']] = on_planet.get(c['planet_id'], 0) + 1
        if c['kind'] == 'miner':
            miners[c['planet_id']] = miners.get(c['planet_id'], 0) + 1
        assert (c['character_id'], c['planet_id']) not in owned   # one colony per planet per character
        owned.add((c['character_id'], c['planet_id']))
    assert len(result['colonies']) > len(home['planets'])          # the old cap: one of mine per planet
    assert max(on_planet.values()) > 1 and max(on_planet.values()) <= len(chars)
    assert not miners or max(miners.values()) <= settings.per_planet
    assert sum(c['kind'] == 'factory' for c in result['colonies']) > len(home['planets']) - len(miners)


def test_place_factories_stacks_up_to_one_per_character():
    class FakePI:
        def tier(self, product):
            return product

    class Setup:
        def __init__(self, product):
            self.product = product

    instances = [{'planet_id': 1, 'setup': Setup(1)}] + [
        {'planet_id': None, 'setup': Setup(2), '_site': (9, [1, 2])} for _ in range(5)]
    optimizer._place_factories(instances, 3, FakePI())
    planets = [x['planet_id'] for x in instances]
    assert planets.count(1) == 3 and planets.count(2) == 3


def test_place_factories_fills_high_tech_room_with_p4_first():
    class FakePI:
        def tier(self, product):
            return product

    class Setup:
        def __init__(self, product):
            self.product = product

    instances = [{'planet_id': 1, 'setup': Setup(1)},                        # a miner on high-tech planet 1
                 {'planet_id': None, 'setup': Setup(3), '_site': (9, [1, 2, 3])},
                 {'planet_id': None, 'setup': Setup(4), '_site': (9, [1, 2])}]
    optimizer._place_factories(instances, 1, FakePI())
    assert [x['planet_id'] for x in instances] == [1, 3, 2]
    assert all('_site' not in x for x in instances)


def test_up_to_p2_runs_as_many_factories_on_bought_inputs_as_up_to_p3():
    """Tester report: with cheap P1 to buy, Up to P3 made 30 P2 factories, while Up to P2 kept 24 miners and 6
    factories (two factory planets per system), so the narrower answer earned less for a plan it allows."""
    pi, settings, area, systems, chars, target, templates = scenario()
    p1 = [t for t in pi.items if pi.tier(t) == 1]
    prices = {t: 20000.0 for t in pi.items if pi.tier(t) == 2}
    prices.update({t: 100.0 for t in p1})
    buy, cap = {t: {'jita': 50.0} for t in p1}, {t: {'jita': 1e9} for t in p1}
    plans = {}
    for tier in (2, 3):
        settings.max_tier, settings.cross_character, settings.buy_inputs = tier, False, True
        plans[tier] = optimizer.plan(pi, settings, area, systems, chars, prices, templates, head_yield=3000,
                                     buy=buy, buy_cap=cap)
        assert 'error' not in plans[tier]
    assert plans[2]['totals']['factories'] > 6
    assert plans[2]['totals']['isk_per_day'] >= 0.99 * plans[3]['totals']['isk_per_day']


def test_a_daily_sales_cap_moves_factories_to_other_products_instead_of_dropping_them():
    """#515: the demand re-plan caps a product at what its buyers take a day (`sell_caps`): the solve sells no more
    than that of it (with no other buyer) and puts the factories on other products, not back to mining."""
    import copy
    pi, settings, area, systems, chars, target, templates = scenario()
    settings.max_tier, settings.cross_character, settings.buy_inputs = 3, False, True
    p1, p2 = [t for t in pi.items if pi.tier(t) == 1], [t for t in pi.items if pi.tier(t) == 2]
    prices = {t: 20000.0 for t in p2}
    prices.update({t: 100.0 for t in p1})
    buy, cap = {t: {'jita': 50.0} for t in p1}, {t: {'jita': 1e9} for t in p1}
    free = optimizer.plan(pi, settings, area, systems, chars, prices, templates, head_yield=3000, buy=buy, buy_cap=cap)
    sold = {x['type_id']: x['units_per_day'] for x in free['sold'] if x['type_id'] in p2}
    top = max(sold, key=sold.get)
    capped_s = copy.copy(settings)
    capped_s.sell_caps = {top: (sold[top] / 4, 0.0)}
    capped = optimizer.plan(pi, capped_s, area, systems, chars, prices, templates, head_yield=3000, buy=buy,
                            buy_cap=cap)
    after = {x['type_id']: x['units_per_day'] for x in capped['sold']}
    assert after.get(top, 0) <= sold[top] / 4 + 1e-6
    assert capped['totals']['factories'] >= free['totals']['factories']
    assert capped['totals']['isk_per_day'] >= 0.99 * free['totals']['isk_per_day']


def test_tier_need_names_the_customs_tax_the_tiers_were_judged_at():
    """#555: the card explains a missing tier with the customs tax used, and says when it is the assumed fallback."""
    pi, settings, area, systems, chars, target, templates = scenario()
    result = optimizer.plan(pi, settings, area, systems, chars, {target: 1e9}, templates, head_yield=3000)
    assert result['tier_need']['customs'] == {'pct': settings.poco_tax_pct, 'assumed': True}   # no offices read
