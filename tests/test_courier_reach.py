"""A courier pickup outside the selected area, found by real gate distance (#376).

Offline: a fake ESI answers the name lookup and the route endpoint. The home and its area are fictional; the
pickups are Humpback's (R-ARKN, O4T-Z5), which no fictional area contains.
"""
import asyncio
import json
from pathlib import Path

import pytest

from astracore import config, db
from astracore.esi.client import ESI_ROOT, ESIUnavailable
from astracore.modules.pi.planner import compare, courier_reach, optimizer, selling
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import carrier
from astracore.modules.pi.static_data.sde_loader import PIData
from conftest import REAL_COURIER_REACH

HOME = "Fictional home"
IDS = {HOME: 1, "Fictional neighbour": 2, "R-ARKN": 30001, "O4T-Z5": 30002}


def area():
    planets = [{"planet_id": 100 + i, "name": f"Fictional planet {i}", "type": kind}
               for i, kind in enumerate(["Barren", "Temperate", "Gas", "Ice", "Lava", "Oceanic", "Plasma", "Storm",
                                         "Barren", "Gas"])]
    return {"systems": {
        "1": {"system_id": 1, "name": HOME, "region": "Fictional region", "security": -0.4, "planets": planets,
              "neighbours": [2]},
        "2": {"system_id": 2, "name": "Fictional neighbour", "region": "Fictional region", "security": -0.4,
              "planets": [], "neighbours": [1]},
    }}


class FakeESI:
    """Answers /universe/ids/ and /route/ like ESI; `jumps` = gate jumps from the home to each pickup."""

    def __init__(self, jumps, fail=False):
        self.jumps, self.fail, self.calls = jumps, fail, []

    async def post(self, path, body, ttl=None, stale_ok=False, base=None):
        self.calls.append(path)
        if self.fail:
            raise ESIUnavailable("ESI is down", "unreachable")
        if path == "/universe/ids/":
            return {"systems": [{"id": IDS[n], "name": n} for n in body if n in IDS]}
        assert path.startswith("/route/") and base == ESI_ROOT and body == {"preference": "Shorter"}
        origin, dest = (int(x) for x in path.split("/")[2:4])
        name = next(n for n, i in IDS.items() if i == dest)
        n = self.jumps[name]
        return {"route": [origin] + [90000 + k for k in range(n - 1)] + [dest]}


@pytest.fixture(autouse=True)
def humpback_only(monkeypatch):
    monkeypatch.setattr(config, "COURIERS", ["humpback"])
    for p in carrier.PROVIDERS:
        db.kv_set(p.routes_key, {})
    db.kv_set(courier_reach._key(HOME), None)
    assert carrier.courier_origins() == ["O4T-Z5", "R-ARKN"]


def reach(esi, dropoff=HOME, a=None):
    loop = asyncio.new_event_loop()   # not asyncio.run: on Python 3.9 that leaves no default loop for later tests
    try:
        return loop.run_until_complete(REAL_COURIER_REACH(esi, dropoff, a if a is not None else area()))
    finally:
        loop.close()


def test_pickup_outside_the_area_is_found_by_gate_distance_and_kept():
    assert selling.courier_origin(HOME, area()) == (None, 0)
    assert selling.coverage(HOME, area())["courier"] is False
    esi = FakeESI({"R-ARKN": 8, "O4T-Z5": 9})
    assert reach(esi) == ("R-ARKN", 8)
    assert esi.calls.count("/universe/ids/") == 1             # the home's id comes from the area
    assert selling.courier_origin(HOME, area()) == ("R-ARKN", 8)
    cov = selling.coverage(HOME, area())
    assert cov["courier"] is True
    assert cov["stage"] == {"pickup": "R-ARKN", "jumps": 8, "provider": "Humpback"}
    again = FakeESI({"R-ARKN": 8, "O4T-Z5": 9})
    assert reach(again) == ("R-ARKN", 8) and again.calls == []   # static: asked once


def test_pickups_beyond_the_cap_give_no_courier():
    assert reach(FakeESI({"R-ARKN": 16, "O4T-Z5": 22})) == (None, 0)
    assert selling.courier_origin(HOME, area()) == (None, 0)
    assert "stage" not in selling.coverage(HOME, area())
    assert courier_reach.MAX_STAGE_JUMPS == 15
    assert reach(FakeESI({"R-ARKN": 15, "O4T-Z5": 22})) == (None, 0)   # cached answer stands


def test_esi_failure_is_retried_after_a_while_not_on_every_plan():
    assert reach(FakeESI({}, fail=True)) == (None, 0)
    row = db.kv_get(courier_reach._key(HOME))
    assert row["failed_at"] and not courier_reach._checked(row)          # nothing learned, only when it failed
    soon = FakeESI({"R-ARKN": 8, "O4T-Z5": 9})
    assert reach(soon) == (None, 0) and soon.calls == []                # an outage doesn't slow every plan down
    db.kv_set(courier_reach._key(HOME), {**row, "failed_at": row["failed_at"] - courier_reach.RETRY_AFTER - 1})
    assert reach(FakeESI({"R-ARKN": 8, "O4T-Z5": 9})) == ("R-ARKN", 8)
    assert "failed_at" not in db.kv_get(courier_reach._key(HOME))


def test_answers_are_kept_per_pickup_so_a_changed_courier_list_asks_only_for_new_pickups(monkeypatch):
    reach(FakeESI({"R-ARKN": 8, "O4T-Z5": 9}))
    monkeypatch.setattr(config, "COURIERS", ["voc"])          # another set of pickups: none looked up yet
    assert courier_reach.cached(HOME) == (None, 0)
    voc = FakeESI({"7G-QIG": 4, "E3OI-U": 30, "Q-02UL": 30, "RF-K9W": 30})
    IDS.update({"7G-QIG": 30004001, "E3OI-U": 30004002, "Q-02UL": 30004003, "RF-K9W": 30004004})
    try:
        assert reach(voc) == ("7G-QIG", 4)
        monkeypatch.setattr(config, "COURIERS", ["humpback", "voc"])
        again = FakeESI({})
        assert reach(again) == ("7G-QIG", 4) and again.calls == []   # both sets were looked up before
        monkeypatch.setattr(config, "COURIERS", ["humpback"])
        assert courier_reach.cached(HOME) == ("R-ARKN", 8)           # a profile without VOC still has its answer
    finally:
        for name in ("7G-QIG", "E3OI-U", "Q-02UL", "RF-K9W"):
            IDS.pop(name, None)


def test_a_closer_pickup_inside_the_area_still_wins():
    a = area()
    a["systems"]["2"]["name"] = "R-ARKN"
    db.kv_set(courier_reach._key(HOME), {"pickups": carrier.courier_origins(), "jumps": {"O4T-Z5": 3}})
    assert selling.courier_origin(HOME, a) == ("R-ARKN", 1)


# --- selling and buying through the staged pickup -----------------------------------------------------
METADATA = json.loads((Path(__file__).parent / "fixtures/sterile_conduits_metadata.json").read_text())
PI = PIData.from_json(METADATA["pi"])
P4 = METADATA["target"]
SMARTFAB, VACCINES, WATER = 2351, 28974, 3645
BOOKS = {P4: {"jita_buy": 3_000_000.0, "home_buy": 1_000.0},
         SMARTFAB: {"jita_sell": 100_000.0, "jita_buy": 90_000.0},
         VACCINES: {"jita_sell": 100_000.0, "jita_buy": 90_000.0},
         WATER: {"jita_sell": 500.0, "jita_buy": 450.0}}


def settings():
    return Settings(max_tier=4, effort=100, hour_isk=0, per_planet=1, cycle_days=1, max_jumps=1, max_systems=1,
                    hub_system=HOME, use_amarr=False, use_buyback=False, use_sell_orders=False)


def test_staged_courier_is_a_sell_and_a_buy_channel():
    s = settings()
    assert "jita_buy" not in selling.channel_values(PI, s, BOOKS, P4, HOME)
    assert "jita" not in selling.buy_channels(PI, s, BOOKS, SMARTFAB, HOME)
    reach(FakeESI({"R-ARKN": 8, "O4T-Z5": 9}))
    origin, jumps = selling.courier_origin(HOME, area())
    assert selling.channel_values(PI, s, BOOKS, P4, HOME, origin=origin)["jita_buy"] > 0
    assert selling.buy_channels(PI, s, BOOKS, SMARTFAB, HOME, origin=origin)["jita"] > 100_000.0
    plan = selling.sell_plan(PI, s, BOOKS, HOME, {P4: 50}, per_day=False, local=False, origin=origin,
                             origin_jumps=jumps)
    batch = next(b for b in plan["batches"] if b["channel"] == "jita_buy")
    assert batch["contract"]["from"] == "R-ARKN"
    assert "R-ARKN first (8 jumps)" in batch["contract"]["move_first"]


def test_up_to_p4_with_buying_plans_factories_once_the_pickup_is_known():
    s = settings()
    a = area()
    systems = {1: a["systems"]["1"]}
    chars = [{"character_id": 1, "name": "Fictional pilot", "slots": 6, "ccu_level": 5, "colonies": []}]

    def solve():
        origin, _ = selling.courier_origin(HOME, a)
        values = selling.best_values(PI, s, BOOKS, HOME, local=False, origin=origin)
        buy = selling.buy_costs(PI, s, BOOKS, HOME, local=False, origin=origin)
        return optimizer.plan(PI, s, a, systems, chars, values, METADATA["templates"], head_yield=3000, buy=buy)

    before = solve()
    assert not before["bought"] and not [c for c in before["colonies"] if c["product_id"] == P4]
    reach(FakeESI({"R-ARKN": 8, "O4T-Z5": 9}))
    after = solve()
    assert [c for c in after["colonies"] if c["product_id"] == P4 and c["kind"] == "factory"], after["totals"]
    assert {SMARTFAB, VACCINES} <= {r["type_id"] for r in after["bought"]}


def test_the_staging_trip_counts_in_your_time():
    totals = {"colonies": 2, "factories": 1, "restarts_per_week": 0, "systems": 1, "m3_per_week": 0}
    s = Settings(ship_every_days=7)
    base = compare.effort_minutes(totals, s, 1)
    assert compare.effort_minutes(totals, s, 1, stage_jumps=8) - base == pytest.approx(2 * 8 * compare.MIN_PER_JUMP)
    res = {"totals": totals, "colonies": [{"character_id": 1}],
           "selling": {"dropoff": HOME, "origin": "R-ARKN", "origin_jumps": 8,
                       "batches": [{"channel": "jita_buy", "net": 1}]}}
    facts = compare.plan_facts(res, s)
    assert facts["stage_jumps"] == 8 and facts["minutes_per_week"] == compare.effort_minutes(totals, s, 1, 8)
    res["selling"]["batches"] = [{"channel": "local_buy", "net": 1}]
    assert compare.plan_facts(res, s)["stage_jumps"] == 0         # nothing goes by courier: no trip
    res["bought"] = [{"sources": [{"channel": "jita"}]}]
    assert compare.plan_facts(res, s)["stage_jumps"] == 8         # bought inputs are collected there


def test_plans_look_the_pickup_up_only_when_the_area_has_none_and_survive_esi_errors(monkeypatch):
    from astracore.modules.pi import service
    calls = []

    async def ensure(esi, dropoff, a=None):
        calls.append(dropoff)
        if dropoff == "Broken":
            raise ESIUnavailable("ESI is down", "unreachable")
        db.kv_set(courier_reach._key(dropoff), {"pickups": carrier.courier_origins(), "jumps": {"R-ARKN": 8}})

    monkeypatch.setattr(courier_reach, "ensure", ensure)
    loop = asyncio.new_event_loop()
    try:
        near = area()
        near["systems"]["2"]["name"] = "R-ARKN"
        loop.run_until_complete(service.courier_reach(HOME, near))       # pickup next door: no lookup
        loop.run_until_complete(service.courier_reach("Broken", area()))  # ESI down: no courier, no error
        loop.run_until_complete(service.courier_reach(HOME, area()))
    finally:
        loop.close()
    assert calls == ["Broken", HOME]
    assert selling.coverage(HOME, area())["stage"]["pickup"] == "R-ARKN"


def test_bought_inputs_say_where_the_courier_delivers_them():
    from astracore.modules.pi import service
    res = {"bought": [{"type_id": SMARTFAB, "units_per_day": 10,
                       "sources": [{"channel": "jita", "isk_per_unit": 101_000.0},
                                   {"channel": "jita_self", "isk_per_unit": 100_000.0}]}]}
    ctx = {"s": settings(), "books": BOOKS, "origin": "R-ARKN", "origin_jumps": 8, "dropoff": HOME}
    service._buy_side(ctx, res)
    labels = [src["label"] for src in res["bought"][0]["sources"]]
    assert labels == ["Buy in Jita, courier to R-ARKN, carry it 8 jumps home", "Buy in Jita, haul it in yourself"]
    service._buy_side({**ctx, "origin": HOME, "origin_jumps": 0}, res)
    assert res["bought"][0]["sources"][0]["label"] == "Buy in Jita, courier to your drop-off"
