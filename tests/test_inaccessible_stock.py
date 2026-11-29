"""#404: stock in a structure EVE refuses (403) or that didn't resolve (5xx, timeouts) is never sold in Next up.

Fictional ids and names only; ESI is a stub, nothing reaches the network.
"""
from __future__ import annotations

import asyncio

from astracore.esi import character
from astracore.esi.client import ESIError, ESIUnavailable
from astracore.modules.pi.planner import nextup, operate
from astracore.modules.pi.settings import Settings

from test_planner import BOOKS, pi  # noqa: F401 (fixture)

DENIED, DOWN, KNOWN_ST, LOST_ST = 1_000_000_000_401, 1_000_000_000_503, 60_000_101, 60_000_102


class StubESI:
    cache_waits = {}

    def __init__(self):
        self.paths = []

    async def get(self, path, **options):
        self.paths.append(path)
        if path == f"/universe/structures/{DENIED}/":
            raise ESIError("403 Forbidden", 403)
        if path == f"/universe/structures/{DOWN}/":
            raise ESIUnavailable("ESI request kept failing (server)", "server", 503)
        if path == f"/universe/stations/{KNOWN_ST}/":
            return {"name": "Fictional IV - Trade Post", "system_id": 30000101}
        if path == f"/universe/stations/{LOST_ST}/":
            raise ESIUnavailable("ESI request kept failing (timeout)", "timeout", None)
        raise AssertionError(path)


def _names(monkeypatch):
    async def names(esi, ids):
        return {30000101: "Fictional", 30000102: "Elsewhere"}
    monkeypatch.setattr(character.public, "ids_to_names", names)


def test_structure_lookup_tells_a_403_from_a_503(monkeypatch):
    _names(monkeypatch)
    found = asyncio.run(character.resolve_locations(StubESI(), "token", [DENIED, DOWN, KNOWN_ST, LOST_ST], 4040))
    assert found[DENIED]["reason"] == "denied" and "no docking access" in found[DENIED]["name"]
    assert character.location_access(found[DENIED]) == "denied"
    assert found[DOWN]["reason"] == "unresolved" and "no docking access" not in found[DOWN]["name"]
    assert character.location_access(found[DOWN]) == "unresolved"
    assert character.location_access(found[LOST_ST]) == "unresolved"
    assert character.location_access(found[KNOWN_ST]) == "ok" and found[KNOWN_ST]["system"] == "Fictional"


def test_a_failed_lookup_keeps_the_characters_last_answer_but_a_403_does_not(monkeypatch):
    _names(monkeypatch)
    before = {DOWN: {"name": "Fictional Keepstar", "system_id": 30000102, "system": "Elsewhere"},
              DENIED: {"name": "Old Fortizar", "system_id": 30000102, "system": "Elsewhere"}}
    found = asyncio.run(character.resolve_locations(StubESI(), "token", [DENIED, DOWN], 4040, before))
    assert found[DOWN]["name"] == "Fictional Keepstar"                       # 503: last known answer still holds
    assert character.location_access(found[DENIED]) == "denied"             # 403: access really is gone


def _stock(pi, monkeypatch):
    monkeypatch.setattr(operate, "locations", lambda: {})
    who = {"character_id": 1, "name": "Fictional Pilot", "skills": {"Accounting": 5}, "assets": [
        # a huge stack in a structure ESI refuses, one that didn't answer, and an NPC station that didn't resolve
        {"type_id": 2329, "qty": 10_000_000, "location_id": DENIED, "flag": "Hangar",
         "location": character.unknown_location(DENIED, "denied")},
        {"type_id": 2329, "qty": 5_000_000, "location_id": DOWN, "flag": "Hangar",
         "location": character.unknown_location(DOWN, "unresolved")},
        {"type_id": 2329, "qty": 2_000_000, "location_id": LOST_ST, "flag": "Hangar",
         "location": character.unknown_location(LOST_ST, "unresolved")},
        # the only stock that can actually be sold
        {"type_id": 2329, "qty": 60_000, "location_id": KNOWN_ST, "flag": "Hangar",
         "location": {"name": "Fictional IV - Trade Post", "system": "Konora", "system_id": 30000101}},
    ]}
    return operate.hangar_stock(pi, Settings(), BOOKS, [who])


def test_only_actionable_stock_counts_toward_the_next_up_sale(pi, monkeypatch):
    stock = _stock(pi, monkeypatch)
    by_id = {g["location_id"]: g for g in stock}
    assert by_id[DENIED]["no_access"] and not by_id[DENIED]["actionable"]
    assert by_id[DOWN]["unresolved"] and not by_id[DOWN]["no_access"] and not by_id[DOWN]["actionable"]
    assert by_id[LOST_ST]["unresolved"] and not by_id[LOST_ST]["actionable"]
    assert by_id[KNOWN_ST]["actionable"] and by_id[KNOWN_ST]["plan"]["batches"]
    for lid in (DENIED, DOWN, LOST_ST):
        assert by_id[lid]["plan"]["batches"] == []
    # asset safety is only mentioned where ESI confirmed there's no access, with the rules to check first
    assert "asset safety" in by_id[DENIED]["plan"]["note"] and "wormhole" in by_id[DENIED]["plan"]["note"]
    assert "asset safety" not in by_id[DOWN]["plan"]["note"] and "asset safety" not in by_id[LOST_ST]["plan"]["note"]

    c = operate.consolidate(stock)
    sellable = by_id[KNOWN_ST]["jita_value"]
    assert c["actionable_value"] == sellable < c["total_value"]
    assert {a["channel"] for a in c["advice"]} >= {"no_access", "unresolved"}

    up = {"colonies": [], "shortages": [], "freshness": [], "tracks": {"ship": {"due": True}}}
    ship = [i for i in nextup.next_up(up, stock=stock, consolidated=c) if i["kind"] == "ship"]
    assert len(ship) == 1
    assert ship[0]["isk"] == sellable
    assert ship[0]["where"] == "Fictional IV - Trade Post"                  # not the locked structure, no "+ 3 more"
    assert "asset safety" not in ship[0]["verb"].lower() and "resolved" not in ship[0]["verb"]


def test_nothing_to_sell_when_all_stock_is_locked_or_unresolved(pi, monkeypatch):
    stock = [g for g in _stock(pi, monkeypatch) if g["location_id"] != KNOWN_ST]
    up = {"colonies": [], "shortages": [], "freshness": [], "tracks": {"ship": {"due": True}}}
    items = nextup.next_up(up, stock=stock, consolidated=operate.consolidate(stock))
    assert not [i for i in items if i["kind"] == "ship"]


def test_older_records_are_not_called_locked_without_a_403(pi, monkeypatch):
    legacy = {"name": "Unknown structure (no docking access)", "system_id": None, "system": "", "unknown": True}
    monkeypatch.setattr(operate, "locations", lambda: {})
    who = {"character_id": 1, "name": "Fictional Pilot", "skills": {}, "assets": [
        {"type_id": 2329, "qty": 100, "location_id": DENIED, "flag": "Hangar", "location": legacy}]}
    g = operate.hangar_stock(pi, Settings(), BOOKS, [who])[0]
    assert g["unresolved"] and not g["no_access"] and "no docking access" not in g["location"]
