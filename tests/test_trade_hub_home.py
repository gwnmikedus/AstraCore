"""Home in Jita or Amarr: products sell where they are, so nothing names a courier or its days in transit."""
import astracore.app  # noqa: F401 - Python 3.9 module locks need an event loop before asyncio.run tests
from astracore.modules.pi.planner import compare, demand, selling
from astracore.modules.pi.settings import Settings
from test_core import browser, eve  # noqa: F401
from test_planner import pi  # noqa: F401

HUBS = dict(use_buyback=False, use_local=False, use_jita=True, use_amarr=False)


def test_a_hub_channel_at_its_own_hub_is_no_courier():
    assert selling.label('jita_buy', 'Jita') == 'Sell to buy orders in Jita'
    assert selling.label('jita_sell', 'Jita') == 'List sell orders in Jita'
    assert selling.speed('jita_buy', 'Jita') == 'instant'
    assert not selling.courier_channel('jita_buy', 'Jita')
    # Anywhere else, and Amarr from Jita, it is still the courier it always was.
    assert selling.label('jita_buy', 'Fictional drop-off') == selling.LABELS['jita_buy']
    assert selling.label('amarr_buy', 'Jita') == selling.LABELS['amarr_buy']
    assert selling.courier_channel('amarr_buy', 'Jita') and selling.courier_channel('jita_buy')


def test_selling_at_home_in_jita_names_no_courier_and_no_transit(pi):
    settings = Settings(**HUBS)
    books = {2396: {'jita_buy': 100, 'jita_buy_depth': [[100, 1000000]]}}
    plan = selling.sell_plan(pi, settings, books, 'Jita', {2396: 10})
    batch, = plan['batches']
    assert batch['channel'] == 'jita_buy'
    assert batch['label'] == 'Sell to buy orders in Jita' and batch['speed'] == 'instant'
    channels = selling.compare_table(pi, settings, books, 'Jita', [2396])
    row, = demand.assess(pi, settings, books, {}, plan, channels, {2396: 10})['rows']
    assert 'Courier' not in row['label']
    facts = compare.plan_facts({'totals': {'colonies': 1, 'miners': 0}, 'colonies': [], 'characters': [],
                                'selling': plan})
    keys = [f['key'] for f in facts['uncertainty']['factors']]
    assert 'courier' not in keys
    assert not any('transit' in reason for reason in facts['uncertainty']['reasons'])


def test_the_same_batch_from_elsewhere_still_counts_its_transit():
    plan = {'dropoff': 'Fictional drop-off', 'batches': [
        {'channel': 'jita_buy', 'label': selling.LABELS['jita_buy'], 'items': {'A': 1}, 'net': 100}]}
    facts = compare.plan_facts({'totals': {'colonies': 1, 'miners': 0}, 'colonies': [], 'characters': [],
                                'selling': plan})
    assert 'courier' in [f['key'] for f in facts['uncertainty']['factors']]


def test_inputs_bought_in_the_hub_you_live_in_name_no_courier():
    from astracore.modules.pi import service
    res = {'bought': [{'type_id': 1, 'units_per_day': 10, 'sources': [
        {'channel': 'jita', 'isk_per_unit': 5.0}, {'channel': 'jita_order', 'isk_per_unit': 4.0},
        {'channel': 'amarr', 'isk_per_unit': 6.0}]}]}
    service._buy_side({'s': Settings(), 'dropoff': 'Jita', 'origin': 'Jita', 'books': {}}, res)
    labels = [src['label'] for src in res['bought'][0]['sources']]
    assert labels == ['Buy in Jita', 'Buy order in Jita', selling.BUY_LABELS['amarr']]
