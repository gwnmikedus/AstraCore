"""Teamwork plans: each character's output feeds its own factories first, no two characters swap the same goods,
transfers are as few as the chains need, and slivers of bought inputs aren't bought. Offline, fictional items."""
from astracore.modules.pi.planner import optimizer
from astracore.modules.pi.planner.setups import Setup

from test_p4_chains import scenario as p4_scenario

FIBRE, GRIT, PANEL = 1, 2, 10   # two fictional P1s and the P2 a factory makes of them


class FakePI:
    def tier(self, t):
        return 2 if t >= PANEL else 1


def _miner(item, units):
    return Setup("miner", item, {"file": f"miner {item}.json"}, {item: float(units)})


def _factory(need=4000.0):
    return Setup("factory", PANEL, {"file": "factory.json"}, {PANEL: need / 8}, {FIBRE: need, GRIT: need})


def _world(setups):
    """One colony per planet, all in one fictional system; instances in the given order."""
    planets = {100 + i: {"planet_id": 100 + i, "system_id": 1, "system": "Fictional system"}
               for i in range(len(setups))}
    instances = [{"planet_id": 100 + i, "setup": st, "util": 1.0, "share": 0} for i, st in enumerate(setups)]
    return instances, planets


def _chars(n, slots):
    return [{"character_id": i + 1, "name": f"Fictional pilot {i + 1}", "slots": slots, "ccu_level": 5,
             "colonies": []} for i in range(n)]


def _rows(owner, links):
    """(from character, to character, item) -> units/day, like the plan's Transfers list."""
    rows = {}
    for p, c, t, q in links:
        if p != optimizer.MARKET and p in owner and c in owner and owner[p] != owner[c]:
            rows[(owner[p], owner[c], t)] = rows.get((owner[p], owner[c], t), 0.0) + q
    return rows


def _no_swaps(rows):
    senders = {(a, t) for a, _, t in rows}
    receivers = {(b, t) for _, b, t in rows}
    assert not senders & receivers, "a character both sends and receives the same item"


def test_own_output_feeds_own_factory_whatever_the_order_of_the_colonies():
    # Each character has a factory and exactly the miners it needs, listed so that matching producers to
    # factories in list order would hand character 2's goods to character 1 and the other way round.
    instances, _ = _world([_factory(), _factory(),
                           _miner(FIBRE, 4000), _miner(FIBRE, 4000), _miner(GRIT, 4000), _miner(GRIT, 4000)])
    owner = {0: 1, 1: 2, 2: 2, 3: 1, 4: 2, 5: 1}
    links = optimizer._owner_links(FakePI(), instances, owner)
    assert _rows(owner, links) == {}
    assert all(owner[p] == owner[c] for p, c, _, _ in links)


def test_a_character_sends_only_what_its_own_factory_leaves_over():
    # Character 1 makes more fibre than its factory uses, character 2 less: one transfer, one way.
    instances, _ = _world([_factory(), _miner(FIBRE, 6000), _miner(GRIT, 4000),
                           _factory(), _miner(FIBRE, 2000), _miner(GRIT, 4000)])
    owner = {0: 1, 1: 1, 2: 1, 3: 2, 4: 2, 5: 2}
    links = optimizer._owner_links(FakePI(), instances, owner)
    assert _rows(owner, links) == {(1, 2, FIBRE): 2000.0}


def test_chains_too_big_for_one_character_need_few_one_way_transfers():
    # Two factories each need two fibre and two grit miners: five colonies, but characters have four slots.
    # Interleaved colonies used to scatter over the characters and swap goods both ways.
    setups = [_factory(), _factory()] + [_miner(item, 2000) for _ in range(4) for item in (FIBRE, GRIT)]
    instances, planets = _world(setups)
    owner, links = optimizer._assign_teamwork(FakePI(), instances, _chars(3, 4), planets)
    assert len(owner) == len(instances)
    rows = _rows(owner, links)
    _no_swaps(rows)
    # Each factory's character mines one input in full; the other comes from the third character.
    assert len(rows) == 2 and {t for _, _, t in rows} == {GRIT}
    assert all(x["util"] == 1.0 for x in instances)                       # nothing lost to the reshuffle
    assert sum(q for p, c, t, q in links if c == 0 and t == GRIT) == 4000.0


def test_a_sliver_of_a_bought_input_is_not_bought_and_the_factory_runs_that_much_slower():
    instances, planets = _world([_factory(), _miner(FIBRE, 4000), _miner(GRIT, 1980), _miner(GRIT, 1980)])
    pool = optimizer.without_top_ups(instances, {GRIT: 40.0})                # 1% of what the factory uses
    assert pool == {}
    owner, links = optimizer._assign_teamwork(FakePI(), instances, _chars(1, 4), planets, pool)
    assert not [lk for lk in links if lk[0] == optimizer.MARKET]
    assert abs(instances[0]["util"] - 0.99) < 1e-9
    assert abs(sum(q for p, c, t, q in links if c == 0 and t == FIBRE) - 3960.0) < 1e-6   # the rest is sold


def test_an_input_the_plan_really_buys_is_kept():
    instances, _ = _world([_factory(), _miner(FIBRE, 4000), _miner(GRIT, 2000)])
    assert optimizer.without_top_ups(instances, {GRIT: 2000.0, FIBRE: 1.0}) == {GRIT: 2000.0}


def test_factories_on_bought_inputs_stay_in_one_system_per_character():
    # Eight factories with every input bought (no feeders), four planets in each of two systems, two characters
    # with four slots: each character takes one system rather than the factories being dealt out in turn.
    planets = {pid: {"planet_id": pid, "system_id": sid, "system": f"Fictional system {sid}"}
               for sid in (1, 2) for pid in range(100 * sid + 1, 100 * sid + 5)}
    instances = [{"planet_id": pid, "setup": _factory(), "util": 1.0, "share": 0} for pid in sorted(planets)]
    pool = {FIBRE: 8 * 4000.0, GRIT: 8 * 4000.0}
    owner, links = optimizer._assign_teamwork(FakePI(), instances, _chars(2, 4), planets, pool)
    assert len(owner) == 8
    stops = {cid: {planets[instances[i]["planet_id"]]["system_id"] for i, c in owner.items() if c == cid}
             for cid in set(owner.values())}
    assert all(len(s) == 1 for s in stops.values()) and len(stops) == 2
    assert all(lk[0] == optimizer.MARKET for lk in links)


def test_teamwork_p4_plan_has_no_swaps_and_few_transfers():
    pi, s, area, systems, chars, target, templates = p4_scenario()
    res = optimizer.plan(pi, s, area, systems, chars, {target: 1e9}, templates, head_yield=3000)
    assert 'error' not in res
    rows = {(t["from"], t["to"], t["item"]) for t in res["transfers"]}
    _no_swaps(rows)
    # 28 colonies on 5 characters: no swaps (was 28 transfers, then 11). Since travel counts, characters keep to
    # fewer systems (14 character-system stops down to 7) at more transfers: here every factory needs a restock
    # visit daily (1-day cycle), so a stop costs 35 min a week and a transfer 2.
    assert len(rows) <= 24
    assert res["totals"]["system_visits"] <= 7
    assert res["totals"]["transfers"] == len(rows)
