"""Self-haul in a jump freighter, and trips you fly anyway (#427).

A fictional star map, offline: no Fuzzwork, no ESI. The hub system uses Jita's id only because hub_reach knows the
trade hubs by id; every name and position is made up.
"""
import asyncio
import json

import httpx
import pytest

from astracore import db
from astracore.modules.pi.planner import haul, hub_reach, skills
from astracore.modules.pi.settings import Settings, time_weights
from astracore.modules.pi.static_data import jump_map
from test_planner import pi  # noqa: F401

HUB = 30000142                     # hub_reach.HUB_SYSTEM_IDS["jita"]
DROP = "Fictional Drop"
NULL, LOW, HIGH = -0.2, 0.4, 0.9


def run(coro):
    """Run on a private loop: asyncio.run would leave no current loop for modules imported later (Python 3.9)."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


def system(sid, name, x, sec, region=10000039):
    return [sid, name, float(x), 0.0, 0.0, sec, region]


# On a line, x in light years. Gates: hub - near high-sec - low-sec L1 - low-sec L2 (two and three gates out).
# Null-sec every 8 LY from L1 out to the drop-off; a high-sec and a Pochven system sit where a jump would help.
RAW = {
    "systems": [
        system(HUB, "Fictional Hub", 0, HIGH, 10000002),
        system(2, "Near Highsec", 1, 0.6, 10000002),
        system(3, "Lowsec One", 2, LOW, 10000002),
        system(4, "Lowsec Two", 3, 0.3, 10000002),
        system(5, "Null A", 10, NULL), system(6, "Null B", 18, NULL), system(7, "Null C", 26, NULL),
        system(8, DROP, 34, NULL),
        system(9, "Bright Highsec", 14, 0.7, 10000002),
        system(10, "Fictional Pochven", 22, NULL, 10000070),
        system(11, "Highsec Drop", 50, 0.8, 10000002),
    ],
    "gates": [[2, HUB], [2, 3], [3, 4]],
}


@pytest.fixture
def star_map(monkeypatch):
    m = jump_map.loaded(RAW)
    monkeypatch.setattr(jump_map, "loaded", lambda raw=None: m)
    monkeypatch.setattr(jump_map, "fuel_prices", lambda: {17888: 500.0})   # Nitrogen Isotopes, the Rhea's
    monkeypatch.setattr(jump_map, "ships", lambda: {n: {**b, "sde": False} for n, b in jump_map.SHIPS.items()})
    for name in (DROP, "Highsec Drop", "Unknown Drop"):
        db.kv_set(hub_reach._key(name), {"jumps": {"jita": 40}})
    return m


def test_route_jumps_to_the_quickest_lowsec_and_never_through_highsec_or_pochven(star_map):
    r = jump_map.route(star_map, DROP, HUB, 9.0, 5, 1.5)
    assert r["path"] == [DROP, "Null C", "Null B", "Null A", "Lowsec One"]
    assert r["cyno_jumps"] == 4 and r["gate_jumps"] == 2 and r["via"] == "Lowsec One" and r["ly"] == 32
    # a shorter range needs more jumps (or none at all)
    assert jump_map.route(star_map, DROP, HUB, 7.0, 5, 1.5) is None
    # from high-sec a jump freighter can't jump at all
    assert jump_map.route(star_map, "Highsec Drop", HUB, 9.0, 5, 1.5) is None
    assert not jump_map.jumpable(star_map["by_id"][10])        # Pochven
    assert jump_map.lowsec(star_map["by_id"][3]) and not jump_map.lowsec(star_map["by_id"][5])


def test_build_reads_the_sde_map_in_light_years(monkeypatch):
    monkeypatch.setattr(jump_map, "MIN_SYSTEMS", 2)
    ly = jump_map.LY_M
    systems = ('"regionID","solarSystemID","solarSystemName","x","y","z","security"\n'
               f'"10000002","1","One","{2 * ly}","0","0","0.946"\n'
               f'"10000039","2","Two","0","{ly}","0","-0.21"\n'
               '"11000001","3","J-space","0","0","0","-0.99"\n')
    jumps = '"fromSolarSystemID","toSolarSystemID"\n"1","2"\n"2","1"\n"1","3"\n'
    built = jump_map.build(systems, jumps)
    assert built["systems"] == [[1, "One", 2.0, 0.0, 0.0, 0.9, 10000002], [2, "Two", 0.0, 1.0, 0.0, -0.2, 10000039]]
    assert built["gates"] == [[1, 2]]


def test_jump_freighter_range_and_fuel_follow_the_sde_and_skills():
    jf = haul.jump_ship(Settings(self_haul_ship="Rhea"))
    assert jf["reach_ly"] == 9.0 and jf["fuel_per_ly"] == 3600.0 and jf["character"] is None   # stated IV/IV/IV
    pilot = Settings(self_haul_ship="Rhea")
    pilot.jump_pilot = {"name": "Fictional JF pilot", "levels": {"Jump Drive Calibration": 5,
                                                                 "Jump Fuel Conservation": 5, "Jump Freighters": 5}}
    jf = haul.jump_ship(pilot)
    assert jf["reach_ly"] == 10.0 and jf["fuel_per_ly"] == 2500.0 and jf["character"] == "Fictional JF pilot"
    assert haul.jump_ship(Settings()) is None and haul.ship({"self_haul_ship": "Titan"}) == haul.GATE


def test_jump_pilot_comes_from_synced_skills():
    chars = [{"name": "Miner", "skills": {"Accounting": 5}},
             {"name": "Hauler", "skills": {"Jump Freighters": 4, "Jump Drive Calibration": 5, "Jump Fuel Conservation": 3}},
             {"name": "Alt", "skills": {"Jump Freighters": 1, "Jump Drive Calibration": 1}}]
    assert skills.jump_pilot(chars) == {"name": "Hauler", "levels": {
        "Jump Drive Calibration": 5, "Jump Fuel Conservation": 3, "Jump Freighters": 4}}
    assert skills.jump_pilot(chars[:1]) is None
    assert skills.with_jump_pilot(Settings(), chars).jump_pilot["name"] == "Hauler"


def test_a_jump_freighter_trip_charges_isotopes_and_cyno_time(star_map):
    s = Settings(effort=50, self_haul_ship="Rhea", use_self_haul=True)
    trip = haul.hub_trips(DROP, s)["jita"]
    assert trip["cyno_jumps"] == 4 and trip["gate_jumps"] == 2 and trip["via"] == "Lowsec One"
    assert trip["minutes"] == 2 * (4 * haul.MIN_PER_CYNO_JUMP + 2 * 1.5) + haul.DOCK_MINUTES
    assert trip["fuel_units"] == 2 * 32 * 3600 and trip["fuel_isk"] == 2 * 32 * 3600 * 500.0
    hour = haul.charge_hour_isk(s)
    assert haul.isk_per_m3(s, DROP)["jita"] == pytest.approx(
        (hour / 60 * trip["minutes"] + trip["fuel_isk"]) / haul.JF_CAPACITY_M3)
    # #534: the default ("gate") from null-sec is priced as the default jump freighter, never 40 gates in a freighter
    gate = Settings(effort=50, use_self_haul=True)
    assert haul.ship(gate, DROP) == "Rhea" and haul.isk_per_m3(gate, DROP) == haul.isk_per_m3(s, DROP)
    # from high-sec the gate freighter is unchanged
    assert haul.ship(gate, "Highsec Drop") == haul.GATE
    assert haul.isk_per_m3(gate, "Highsec Drop")["jita"] == pytest.approx(
        hour / 60 * (2 * 40 * 1.5 + 15) / haul.TRIP_CAPACITY_M3)
    s.hub_system = DROP
    assert time_weights(s)["self_haul_isk_per_m3"] == haul.isk_per_m3(s, DROP)


def test_a_trip_you_fly_anyway_charges_nothing_or_only_its_isotopes(star_map):
    flown = Settings(self_haul_ship="Rhea", self_haul_anyway=True)
    assert haul.isk_per_m3(flown, DROP)["jita"] == 0
    fuel = Settings(self_haul_ship="Rhea", self_haul_anyway=True, self_haul_anyway_fuel=True)
    assert haul.isk_per_m3(fuel, DROP)["jita"] == pytest.approx(2 * 32 * 3600 * 500.0 / haul.JF_CAPACITY_M3)
    assert haul.isk_per_m3(Settings(self_haul_anyway=True), DROP)["jita"] == 0   # gate freighter, flown anyway


def test_highsec_and_unknown_dropoffs_fly_gates_or_say_it_is_an_estimate(star_map, monkeypatch):
    s = Settings(self_haul_ship="Rhea")
    high = haul.hub_trips("Highsec Drop", s)["jita"]
    assert high["gates_only"] and high["jumps"] == 40 and high["fuel_isk"] == 0 and not high["estimated"]
    monkeypatch.setattr(jump_map, "loaded", lambda raw=None: None)     # the star map isn't loaded yet
    guess = haul.hub_trips(DROP, s)["jita"]
    assert guess["estimated"] and guess["cyno_jumps"] == haul.JUMP_ESTIMATE["cyno_jumps"]
    assert guess["fuel_isk"] == 2 * haul.JUMP_ESTIMATE["ly"] * 3600 * 500.0


def _res(m3=100_000.0, dropoff=DROP):
    return {"selling": {"dropoff": dropoff, "batches": [{"channel": "jita_self", "m3": m3}]}, "sold": [], "bought": [],
            "totals": {}}


def test_the_plan_says_which_trip_was_priced_and_how(star_map):
    s = Settings(effort=50, self_haul_ship="Rhea", ship_every_days=7)
    t = haul.trip(_res(), s)
    assert t["ship"] == "jump" and t["hull"] == "Rhea" and t["capacity_m3"] == haul.JF_CAPACITY_M3
    assert t["fuel_isk_per_day"] == round(2 * 32 * 3600 * 500.0 / 7) and t["minutes_per_week"] > 0
    text = t["priced"]
    assert text.startswith("Priced as your own jump freighter trip (Rhea, 9 LY per jump with assumed skills "
                           "Jump Drive Calibration IV, Jump Fuel Conservation IV, Jump Freighters IV")
    assert "4 cyno jumps (32 LY) to Lowsec One, then 2 gates each way" in text
    assert "Isotopes (Nitrogen Isotopes, 3,600 per LY) at the Jita sell price" in text
    assert text.count("loss risk") == 1 and "Not priced: your cyno alt, jump fatigue and loss risk." in text
    # flown anyway: no trip time, and the cargo check stays
    flown = haul.trip(_res(700_000.0), Settings(self_haul_ship="Rhea", self_haul_anyway=True))
    assert flown["minutes_per_week"] == 0 and flown["isk_per_day"] == 0 and flown["over_capacity"] and flown["trips"] == 3
    assert "You fly there anyway, so the trip's time and fuel are not charged; the cargo still has to fit." in flown["priced"]
    assert "(a jump freighter)" in haul.volume_text(flown)
    # #534: no hull chosen, from null-sec: the planner's jump freighter, and it says so
    picked = haul.trip(_res(), Settings(effort=50))
    assert picked["ship"] == "jump" and picked["hull"] == "Rhea" and not picked["hull_chosen"]
    assert "so the planner prices a jump freighter; pick your own hull under Ship)" in picked["priced"]
    assert "Rhea" in t["priced"] and "pick your own hull" not in t["priced"]
    gate = haul.trip(_res(dropoff="Highsec Drop"), Settings(effort=50))
    assert gate["ship"] == "gate" and "hull" not in gate
    assert gate["priced"].startswith("Priced as your own freighter trip through gates (about 350,000 m³ per load): "
                                     "Jita 40 jumps each way")


def test_plans_saved_before_427_keep_working():
    old = Settings.from_json(json.dumps({"use_self_haul": True, "effort": 50}))
    assert old.self_haul_ship == "gate" and not old.self_haul_anyway
    assert haul.ship({"use_self_haul": True}) == haul.GATE and not haul.anyway({})
    assert haul.plan_trip_note({"result": {"self_haul_trip": {"hub": "Jita", "jumps": 40}}}) is None
    note = haul.plan_trip_note({"result": {"self_haul_trip": {"priced": "Priced as your own freighter trip."}}})
    assert note == "Your active plan was priced as your own freighter trip."
    assert "self_haul_ship" in Settings(self_haul_ship="Ark").solve_json()


def test_jump_data_refresh_reads_dogma_and_isotope_prices(monkeypatch):
    infos = {28844: {"dogma_attributes": [{"attribute_id": 867, "value": 6.0}, {"attribute_id": 866, "value": 17888},
                                          {"attribute_id": 868, "value": 9000.0}, {"attribute_id": 1312, "value": -10.0}]}}

    async def type_info(esi, type_id):
        return infos.get(type_id, {})

    async def region_orders(esi, region_id, type_id, force=False):
        if type_id != 17888:
            return None
        return [{"is_buy_order": False, "location_id": jump_map.JITA_STATION, "price": 610.0},
                {"is_buy_order": False, "location_id": 1, "price": 1.0},
                {"is_buy_order": True, "location_id": jump_map.JITA_STATION, "price": 900.0}]

    monkeypatch.setattr(jump_map.public, "type_info", type_info)
    monkeypatch.setattr(jump_map.public, "region_orders", region_orders)
    run(jump_map.refresh_ships(None))
    run(jump_map.refresh_fuel(None))
    ships = jump_map.ships()
    assert ships["Rhea"]["sde"] and ships["Rhea"]["range_ly"] == 6.0 and ships["Rhea"]["fuel_per_ly"] == 9000.0
    assert not ships["Ark"]["sde"] and ships["Ark"]["fuel_per_ly"] == jump_map.SHIPS["Ark"]["fuel_per_ly"]
    assert jump_map.fuel_prices() == {17888: 610.0}
    db.kv_set(jump_map.SHIPS_KEY, None)       # later tests use the stated values
    db.kv_set(jump_map.FUEL_KEY, None)


def test_star_map_refresh_failure_keeps_going_offline():
    run(jump_map.refresh_map())       # conftest: Fuzzwork is unreachable
    stored = db.kv_get(jump_map.MAP_KEY)
    assert stored["source"]["error"] and not stored.get("systems")
    assert jump_map.loaded() is None


def test_star_map_refresh_stores_the_built_map(monkeypatch):
    monkeypatch.setattr(jump_map, "MIN_SYSTEMS", 1)
    tables = {"mapSolarSystems": '"regionID","solarSystemID","solarSystemName","x","y","z","security"\n'
                                 '"10000002","1","One","0","0","0","0.4"\n"10000002","2","Two","0","0","0","0.3"\n',
              "mapSolarSystemJumps": '"fromSolarSystemID","toSolarSystemID"\n"1","2"\n'}

    def answer(request):
        name = request.url.path.rsplit("/", 1)[-1].removesuffix(".csv")
        return httpx.Response(200, text=tables[name], headers={"etag": f'"{name}"'})

    monkeypatch.setattr(jump_map, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(answer)))
    run(jump_map.refresh_map(force=True))
    m = jump_map.loaded()
    assert m and set(m["by_name"]) == {"one", "two"} and m["adj"] == {1: [2], 2: [1]}


# #432: products sold in Jita and inputs bought in Amarr are two trips, one per hub, each named with its own
# distance and cargo; "loads" only counts one hub's cargo past a load.
def _two_hubs(in_m3):
    res = _res(24_444.0)
    res["bought"] = [{"units_per_day": 1, "m3_per_week": 7.0, "sources": [{"channel": "amarr_self", "units_per_day": in_m3 / 7}]}]
    return res


def test_a_batch_that_sells_in_one_hub_and_buys_in_the_other_names_both_trips():
    db.kv_set(hub_reach._key(DROP), {"jumps": {"jita": 42, "amarr": 33}})
    t = haul.trip(_two_hubs(183_622.0), Settings(effort=50, ship_every_days=7))
    assert t["trips"] == 2 and not t["over_capacity"]
    assert [(h["hub"], h["jumps"], h["out_m3"], h["in_m3"], h["trips"]) for h in t["hubs"]] == [
        ("Jita", 42, 24_444, 0, 1), ("Amarr", 33, 0, 183_622, 1)]
    text = t["priced"]
    assert "Jita 42 jumps each way" in text and "Amarr 33 jumps each way" in text
    assert ("Every 7 days: 24,444 m³ of products to Jita; 183,622 m³ of inputs from Amarr. "
            "That's 2 round trips (1 to Jita, 1 to Amarr).") in text
    assert "2 loads" not in text and "freighter loads" not in text
    # one hub past a load: that hub says its loads, the warning names it
    big = haul.trip(_two_hubs(700_000.0), Settings(effort=50, ship_every_days=7))
    assert big["over_capacity"] and big["trips"] == 3
    assert "That's 3 round trips (1 to Jita, 2 to Amarr)." in big["priced"]
    warning = haul.volume_text(big)
    assert "Amarr about 700,000 m³, 2 loads" in warning and "Jita" not in warning
    # one hub only: its loads are loads
    single = haul.trip(_res(700_000.0), Settings(effort=50, ship_every_days=7))
    assert "That's 2 round trips (2 loads of up to 350,000 m³)." in single["priced"]


# #448: a jump freighter's isotopes are cash, taken off the ISK like a courier fee, and the solve charges a whole
# trip, not a trip spread over a full load.
def test_a_trip_costs_its_time_and_isotopes_once(star_map):
    s = Settings(effort=50, self_haul_ship="Rhea", use_self_haul=True, hub_system=DROP)
    trip = haul.hub_trips(DROP, s)["jita"]
    hour = haul.charge_hour_isk(s)
    assert haul.trip_isk(s, DROP)["jita"] == pytest.approx(hour / 60 * trip["minutes"] + trip["fuel_isk"])
    assert haul.fuel_per_trip(s, DROP)["jita"] == trip["fuel_isk"] == 2 * 32 * 3600 * 500.0
    assert time_weights(s)["self_haul_trips"]["jita"] == {"isk": haul.trip_isk(s, DROP)["jita"], "load": haul.JF_CAPACITY_M3}
    flown = Settings(self_haul_ship="Rhea", self_haul_anyway=True)
    assert haul.trip_isk(flown, DROP)["jita"] == 0 and haul.fuel_per_trip(flown, DROP)["jita"] == 0
    paid = Settings(self_haul_ship="Rhea", self_haul_anyway=True, self_haul_anyway_fuel=True)
    assert haul.fuel_per_trip(paid, DROP)["jita"] == trip["fuel_isk"] == haul.trip_isk(paid, DROP)["jita"]
    assert haul.fuel_per_trip(Settings(effort=50), "Highsec Drop")["jita"] == 0   # a gate freighter burns none
    assert haul.fuel_per_trip(Settings(effort=50), DROP)["jita"] == trip["fuel_isk"]   # #534: null-sec jumps


def test_only_a_highsec_dropoff_flies_a_freighter_through_gates(star_map, monkeypatch):
    """#534: low- and null-sec drop-offs need a jump freighter; high-sec and unknown ones keep the gate freighter. The
    default hull burns the isotope that costs least per light year."""
    assert haul.needs_jump(DROP) and haul.needs_jump("Lowsec One")
    assert not haul.needs_jump("Highsec Drop") and not haul.needs_jump("Unknown Drop") and not haul.needs_jump("")
    assert haul.ship({"hub_system": DROP}) == "Rhea" and haul.ship({"home_system": "Highsec Drop"}) == haul.GATE
    assert haul.ship({"hub_system": DROP, "self_haul_ship": "Ark"}) == "Ark"     # a hull you chose stays
    monkeypatch.setattr(jump_map, "fuel_prices", lambda: {17888: 500.0, 17889: 400.0})
    assert haul.default_hull() == "Nomad"                                      # Hydrogen: 8,200 x 400 < 10,000 x 500
    monkeypatch.setattr(jump_map, "fuel_prices", lambda: {})
    assert haul.default_hull() == haul.DEFAULT_JF
    assert haul.capacity_m3(Settings(), DROP) == haul.JF_CAPACITY_M3 and haul.ship_name(Settings(), DROP) == haul.DEFAULT_JF


def test_the_batch_pays_its_trip_isotopes_and_the_totals_all_of_them(star_map, pi, monkeypatch):
    from astracore.modules.pi import service
    from astracore.modules.pi.planner import optimizer, selling
    monkeypatch.setattr(selling.carrier, "routes_cached", lambda: [])
    books = {2396: {"jita_buy": 500.0, "amarr_buy": 400.0}}
    s = Settings(effort=50, self_haul_ship="Rhea", use_self_haul=True, use_local=False, use_buyback=False,
                 sales_tax_pct=0, ship_every_days=7)
    fuel = 2 * 32 * 3600 * 500.0
    sp = selling.sell_plan(pi, s, books, DROP, {2396: 10_000})
    batch = sp["batches"][0]
    assert batch["channel"] == "jita_self" and batch["fuel_isk"] == round(fuel)
    assert batch["net"] == round(500 * 70_000 - fuel) and sp["net_per_cycle"] == batch["net"]
    assert "after the jump freighter's isotopes" in batch["note"]
    # flown anyway: no isotopes come off
    flown = selling.sell_plan(pi, Settings(**{**s.__dict__, "self_haul_anyway": True}), books, DROP, {2396: 10_000})
    assert "fuel_isk" not in flown["batches"][0] and flown["batches"][0]["net"] == 500 * 70_000

    # The plan's ISK/day is after every trip's isotopes: here a second trip only brings inputs from Amarr.
    res = {"totals": {"isk_per_day": 100_000_000, "isk_per_week": 700_000_000}, "selling": sp, "colonies": [],
           "sold": [], "bought": []}
    trip = {"fuel_charged": True, "fuel_priced": True, "fuel_isk_per_day": round(2 * fuel / 7), "every_days": 7}
    service.isotopes_off(res, trip)
    assert res["totals"]["fuel_isk_per_day"] == round(2 * fuel / 7)
    assert res["totals"]["isk_per_day"] == round(100_000_000 - 2 * fuel / 7)
    assert res["totals"]["isk_per_week"] == res["totals"]["isk_per_day"] * 7
    assert sp["fuel_apart_per_day"] == round(fuel / 7)       # the input-only trip's isotopes, paid apart
    c = service.income_check(res)
    assert c["fuel"] == round(fuel / 7)
    assert c["paid"] == c["plan"] + c["customs"] + c["inputs"] + c["fuel"] - c["held"] + c["other"]
    # nothing to take off: a trip you fly anyway, or isotopes whose price isn't loaded
    for skip in ({**trip, "fuel_charged": False}, {**trip, "fuel_priced": False}):
        again = {"totals": {"isk_per_day": 1, "isk_per_week": 7}, "selling": {}}
        service.isotopes_off(again, skip)
        assert again["totals"] == {"isk_per_day": 1, "isk_per_week": 7}
    # the export adds up: colony rows, the isotopes row and the rest make the headline
    ex = optimizer.export_rows({"totals": res["totals"], "colonies": []})
    assert ex["fuel"] == -round(2 * fuel / 7) and ex["total"] + 0 == ex["fuel"] + ex["rest"]


def test_a_trip_that_doesnt_pay_sends_the_batch_another_way_unless_inputs_come_from_there(star_map, pi, monkeypatch):
    from astracore.modules.pi.planner import selling
    monkeypatch.setattr(selling.carrier, "routes_cached", lambda: [])
    books = {2396: {"jita_buy": 500.0, "amarr_buy": 400.0, "home_buy": 480.0}}
    s = Settings(effort=50, self_haul_ship="Rhea", use_self_haul=True, use_local=True, use_buyback=False,
                 sales_tax_pct=0)
    small = selling.sell_plan(pi, s, books, DROP, {2396: 10_000})      # gains 20 x 70,000 = 1.4M < one trip
    assert [b["channel"] for b in small["batches"]] == ["local_buy"]
    anyway = selling.sell_plan(pi, s, books, DROP, {2396: 10_000}, inbound_hubs={"jita"})
    assert [b["channel"] for b in anyway["batches"]] == ["jita_self"]   # you fly there for inputs anyway
