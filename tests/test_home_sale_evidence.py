"""Regional home buy books are conditional estimates, never proof of an executable sale."""
import astracore.app  # noqa: F401 - Python 3.9 module locks need an event loop before asyncio.run tests
from astracore.modules.pi import service
from astracore.modules.pi.planner import compare, demand, operate, selling
from astracore.modules.pi.settings import Settings
from test_core import browser, eve  # noqa: F401
from test_planner import pi  # noqa: F401


HOME_ONLY = dict(use_buyback=False, use_jita=False, use_amarr=False, use_local=True)


def test_regional_sale_keeps_value_but_never_claims_instant_execution(pi):
    settings = Settings(**HOME_ONLY)
    books = {2396: {'home_buy': 100, 'home_buy_depth': [[100, 1000000]]}}
    result = selling.sell_plan(pi, settings, books, 'Fictional drop-off', {2396: 10})
    batch, = result['batches']
    assert batch['channel'] == 'local_buy' and batch['net'] > 0
    assert batch['location_unverified']
    assert batch['speed'] != 'instant'
    assert 'buyer unverified' in batch['label']
    assert 'buy-order range' in batch['note'] and 'access' in batch['note']
    assert 'Delivery time, fuel and loss risk are not priced' in batch['note']
    channels = selling.compare_table(pi, settings, books, 'Fictional drop-off', [2396])
    assessment = demand.assess(pi, settings, books, {}, result, channels, {2396: 10})
    row, = assessment['rows']
    assert row['location_unverified']
    assert row['immediate']['filled'] == 70
    # Say it once (#368): the row carries the flag; the caveat itself is shown once per page and per export.
    assert 'confirm an actual buyer' not in row['advice']


def test_legacy_and_mixed_results_flag_any_regional_batch():
    result = {'totals': {'colonies': 2}, 'colonies': [], 'characters': [],
              'yield': {'calibrated': True}, 'selling': {'batches': [
                  {'channel': 'jita_buy', 'label': 'Courier to Jita', 'items': {'A': 1}, 'net': 100},
                  {'channel': 'local_buy', 'label': 'Legacy home market', 'items': {'B': 1}, 'net': 200}]}}
    assert selling.home_sale_unverified(result)
    facts = compare.plan_facts(result)
    assert facts['uncertainty']['level'] != 'lower'
    assert any(f['key'] == 'home_buyer_unverified' for f in facts['uncertainty']['factors'])
    assert 'Measured yield and instant sales' not in facts['uncertainty']['reasons']
    summary = service.whatif_summary({**result, 'hub': 'Fictional drop-off', 'warnings': []})
    assert summary['home_sale_unverified']
    result['selling']['batches'].pop()
    assert not selling.home_sale_unverified(result)
    assert not any(f['key'] == 'home_buyer_unverified' for f in compare.plan_facts(result)['uncertainty']['factors'])


def test_hangar_consolidation_keeps_the_regional_verification_note(pi):
    settings = Settings(**HOME_ONLY)
    plan = selling.sell_plan(pi, settings, {2396: {'home_buy': 100}}, 'Fictional drop-off', {2396: 10})
    stock = [{'character': 'Fictional pilot', 'location': 'Fictional station', 'system': 'Fictional system',
              'm3': 10, 'jita_value': 1000, 'plan': plan}]
    consolidated = operate.consolidate(stock)
    assert consolidated['home_sale_unverified']
    assert consolidated['advice'][0]['note'] == selling.HOME_SALE_NOTE


def test_nonheld_hangar_batch_keeps_quantities_alongside_verification_note():
    from pathlib import Path
    from jinja2 import Environment

    template = Path('src/astracore/modules/pi/templates/pi/operate.html').read_text()
    start = template.index('      {% for b in g.plan.batches %}')
    end = template.index('    </div>\n    {% endfor %}', start)
    env = Environment()
    env.filters.update(m3=str, num=str, isk=str)
    batch = {'channel': 'local_buy', 'label': selling.LABELS['local_buy'], 'm3': 10, 'net': 123,
             'items': {'Fictional product': 42}, 'note': selling.HOME_SALE_NOTE}
    html = env.from_string(template[start:end]).render(g={'plan': {'batches': [batch]}}, eve_img=lambda *args: '')
    assert '42 Fictional product' in html
    assert 'buy-order range' in html and 'access' in html


def test_legacy_regional_plan_exports_keep_conditional_value_evidence(browser, eve, pi, monkeypatch):
    import csv
    import io
    from astracore.modules.pi import store
    from test_first_build import _saved_plan

    client = browser()
    pid, plan = _saved_plan(client, eve, pi, monkeypatch, 'Fictional regional exporter')
    plan['selling'] = {'every_days': 7, 'dropoff': 'Fictional drop-off', 'batches': [{
        'channel': 'local_buy', 'label': 'Sell to home-market buy orders', 'speed': 'instant',
        'items': {'Biofuels': 70}, 'm3': 10, 'net': 123}]}
    run = store.save_plan_run(pid, 'Legacy regional estimate', Settings(), plan)
    markdown = client.get(f'/pi/export/plan.md?plan={run}')
    assert markdown.status_code == 200
    assert selling.HOME_SALE_NOTE in markdown.text
    assert selling.LABELS['local_buy'] in markdown.text
    exported = client.get(f'/pi/export/plan.csv?plan={run}')
    rows = [row for row in csv.DictReader(io.StringIO(exported.text)) if row['planet']]   # colony rows (#407)
    assert rows and all(row['valuation_note'] == selling.HOME_SALE_NOTE for row in rows)
    assert [float(row['value_added_per_day']) for row in rows] == [col['value_per_day'] for col in plan['colonies']]
