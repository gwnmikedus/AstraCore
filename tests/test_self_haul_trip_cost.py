"""Own trip to Jita / Amarr timed by gate distance (#389) and charged in the solve (#386).

Offline: a fake ESI answers the route endpoint; the drop-offs, area and books are fictional.
"""
import asyncio

import pytest

from astracore import db
from astracore.esi.client import ESI_ROOT, ESIUnavailable
from astracore.modules.pi.planner import compare, haul, hub_reach, optimizer, selling
from astracore.modules.pi.settings import HOUR_DEFAULTS, Settings, time_weights
from conftest import REAL_HUB_REACH
from test_planner import CHARS, TEMPLATES, _area, pi  # noqa: F401
from test_self_haul_volume import plan

HOME = "Fictional nullsec home"


@pytest.fixture(autouse=True)
def fresh_distance():
    for name in (HOME, "HUB"):
        db.kv_set(hub_reach._key(name), None)


def remember(dropoff, jita=None, amarr=None):
    db.kv_set(hub_reach._key(dropoff), {"jumps": {k: v for k, v in (("jita", jita), ("amarr", amarr))
                                                  if v is not None}})


class FakeESI:
    """Answers /route/ like ESI: `jumps` per hub system id; `fail` = ESI is down."""

    def __init__(self, jumps, fail=False):
        self.jumps, self.fail, self.calls = jumps, fail, []

    async def post(self, path, body, ttl=None, stale_ok=False, base=None):
        self.calls.append(path)
        if self.fail:
            raise ESIUnavailable("ESI is down", "unreachable")
        if path == "/universe/ids/":
            return {"systems": [{"id": 1, "name": HOME}]}
        assert path.startswith("/route/") and base == ESI_ROOT
        origin, dest = (int(x) for x in path.split("/")[2:4])
        n = self.jumps[dest]
        return {"route": [origin] + [90000 + k for k in range(n - 1)] + [dest]}


def test_hub_distance_is_looked_up_once_and_kept():
    esi = FakeESI({30000142: 43, 30002187: 31})
    found = asyncio.run(REAL_HUB_REACH(esi, HOME))
    assert found == {"jita": 43, "amarr": 31}
    assert hub_reach.cached(HOME) == {"jita": 43, "amarr": 31}
    calls = len(esi.calls)
    assert asyncio.run(REAL_HUB_REACH(esi, HOME)) == found and len(esi.calls) == calls   # kept: no new lookup
    assert hub_reach.cached("Jita") == {"jita": 0, "amarr": None}


def test_hub_distance_uses_the_area_and_survives_esi_failures():
    area = {"systems": {"1": {"system_id": 7, "name": HOME}}}
    esi = FakeESI({30000142: 12, 30002187: 20})
    assert asyncio.run(REAL_HUB_REACH(esi, HOME, area)) == {"jita": 12, "amarr": 20}
    assert "/universe/ids/" not in esi.calls and esi.calls[0] == "/route/7/30000142"
    db.kv_set(hub_reach._key(HOME), None)
    assert asyncio.run(REAL_HUB_REACH(FakeESI({}, fail=True), HOME)) == {"jita": None, "amarr": None}
    assert db.kv_get(hub_reach._key(HOME)) is None      # nothing stored: the next plan asks again


def test_trip_time_follows_the_jumps_and_labels_an_estimate():
    s = Settings(ship_every_days=7, effort=50, hour_isk=-1)
    res = plan(20000)
    res["selling"]["dropoff"] = HOME
    unknown = haul.trip(res, s)
    assert unknown["estimated"] and unknown["jumps"] is None and unknown["minutes_per_trip"] == haul.TRIP_MINUTES
    assert "an estimate" in haul.trip_text(unknown)
    remember(HOME, jita=43, amarr=31)
    known = haul.trip(res, s)
    minutes = 2 * 43 * compare.MIN_PER_JUMP + haul.DOCK_MINUTES
    assert known["hub"] == "Jita" and known["jumps"] == 43 and not known["estimated"]
    assert known["minutes_per_trip"] == minutes and known["minutes_per_week"] == minutes
    assert "Jita 43 jumps each way" in haul.trip_text(known)
    facts = compare.plan_facts({**res, "self_haul_trip": known}, s)
    assert facts["trip_minutes_per_week"] == minutes


def test_each_hub_is_its_own_trip():
    remember(HOME, jita=43, amarr=31)
    res = plan(20000, bought_units=1000, buy_channel="amarr_self")
    res["selling"]["dropoff"] = HOME
    t = haul.trip(res, Settings(ship_every_days=7))
    assert [h["hub"] for h in t["hubs"]] == ["Jita", "Amarr"] and t["trips"] == 2
    assert t["minutes_per_week"] == haul.round_trip_minutes(43) + haul.round_trip_minutes(31)


def test_trip_charge_per_m3_uses_hour_value_with_a_floor():
    remember(HOME, jita=45)
    balanced = Settings(effort=50, hour_isk=-1, use_self_haul=True, hub_system=HOME)
    max_isk = Settings(effort=100, hour_isk=-1, use_self_haul=True, hub_system=HOME)
    minutes = haul.round_trip_minutes(45)
    assert haul.isk_per_m3(balanced, HOME)["jita"] == pytest.approx(HOUR_DEFAULTS['balanced'] / 60 * minutes / haul.TRIP_CAPACITY_M3)
    assert haul.isk_per_m3(max_isk, HOME)["jita"] == pytest.approx(
        haul.TRIP_FLOOR_HOUR_ISK / 60 * minutes / haul.TRIP_CAPACITY_M3)
    assert haul.TRIP_FLOOR_HOUR_ISK == selling.EXTRA_TRIP_FLOOR_ISK * 60 / selling.EXTRA_TRIP_MIN
    assert haul.isk_per_m3(max_isk, HOME)["amarr"] == pytest.approx(        # distance unknown: the estimate
        haul.TRIP_FLOOR_HOUR_ISK / 60 * haul.TRIP_MINUTES / haul.TRIP_CAPACITY_M3)
    assert time_weights(max_isk)["self_haul_isk_per_m3"] == haul.isk_per_m3(max_isk, HOME)
    assert time_weights(Settings(hub_system=HOME))["self_haul_isk_per_m3"] == {}   # no own trips: nothing charged


def test_selling_prefers_a_home_buyer_over_a_long_own_trip(pi):
    books = {2396: {"jita_buy": 500.0, "amarr_buy": 400.0, "home_buy": 380.0}}
    s = Settings(use_self_haul=True, use_buyback=False, use_local=True, use_sell_orders=False, effort=50,
                 sales_tax_pct=0)
    # A whole trip is charged (#448): a nearly full load gains 120 ISK/unit x 896,000 = 108M over the home buyer,
    # more than the 60-minute estimate (90M at 90M ISK/h), but less than 45 jumps each way (150 min, 225M).
    near = selling.sell_plan(pi, s, books, "HUB", {2396: 128_000})
    assert [b["channel"] for b in near["batches"]] == ["jita_self"]
    remember(HOME, jita=45, amarr=50)
    far = selling.sell_plan(pi, s, books, HOME, {2396: 128_000})
    assert [b["channel"] for b in far["batches"]] == ["local_buy"]
    assert far["batches"][0]["net"] == round(380 * 896_000)               # proceeds stay what the buyer pays
    # a small batch doesn't pay for the trip, however near
    assert [b["channel"] for b in selling.sell_plan(pi, s, books, "HUB", {2396: 1000})["batches"]] == ["local_buy"]


def _solve(pi, s, prices, sell_channels=None, buy=None):
    area = _area()
    systems = {int(k): v for k, v in area["systems"].items()}
    return optimizer.plan(pi, s, area, systems, CHARS, prices, TEMPLATES, buy=buy, sell_channels=sell_channels)


def test_optimizer_charges_the_trip_on_self_hauled_products(pi):
    remember("HUB", jita=45)
    s = Settings(hub_system="HUB", max_jumps=1, max_systems=0, effort=100, max_tier=1, use_self_haul=True)
    prices = {2396: 100.0, 2399: 100.0, 2390: 100.0, 3645: 100.0}
    by_home = {t: {"local_buy": 100.0} for t in prices}
    by_trip = {t: {"jita_self": 100.0} for t in prices}
    home = _solve(pi, s, prices, by_home)
    trip = _solve(pi, s, prices, by_trip)
    uncharged = _solve(pi, s, prices)
    assert home["totals"]["colonies"] > 0 and uncharged["totals"]["colonies"] > 0
    # 45 jumps at the Max ISK floor cost about 109 ISK per P1 unit (0.38 m³): more than it sells for
    assert trip["totals"]["colonies"] == 0


def test_optimizer_charges_the_trip_on_self_hauled_inputs(pi):
    remember("HUB", jita=45)
    s = Settings(hub_system="HUB", max_jumps=1, max_systems=0, effort=100, max_tier=2, use_self_haul=True,
                 buy_inputs=True)
    prices = {2329: 32000.0}
    cost = 1500.0    # five P2 from 80 P1: buying is worth less once ~109 ISK of trip is added to each P1
    home = _solve(pi, s, prices, buy={2396: {"local": cost}, 2399: {"local": cost}})
    trip = _solve(pi, s, prices, buy={2396: {"jita_self": cost}, 2399: {"jita_self": cost}})
    assert home["totals"]["buy_isk_per_day"] > 0
    assert trip["totals"]["buy_isk_per_day"] < home["totals"]["buy_isk_per_day"]


def test_optimizer_charges_a_whole_trip_once_however_little_it_carries(pi):
    """#448: a trip costs the same for 20,000 m³ as for a full load, so the solve pays it once per trip: a short
    trip that pays for itself is made, and the plan's ISK is the same as with no charge."""
    remember("HUB", jita=0)          # the drop-off is the hub: 15 minutes to dock, sell and buy
    s = Settings(hub_system="HUB", max_jumps=1, max_systems=0, effort=100, max_tier=1, use_self_haul=True)
    prices = {2396: 1000.0, 2399: 1000.0, 2390: 1000.0, 3645: 1000.0}
    trip = _solve(pi, s, prices, {t: {"jita_self": 1000.0} for t in prices})
    free = _solve(pi, s, prices)
    assert trip["totals"]["colonies"] > 0
    assert trip["totals"]["isk_per_day"] == free["totals"]["isk_per_day"]
    assert time_weights(s)["self_haul_trips"]["jita"]["isk"] == pytest.approx(
        haul.charge_hour_isk(s) / 60 * haul.DOCK_MINUTES)
