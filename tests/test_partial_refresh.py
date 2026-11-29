"""#405: a refresh that reads skills and the colony list but not a colony's details or the assets.

Fictional characters, planets and stock only; ESI is a stub and nothing reaches the network.
"""
from __future__ import annotations

import asyncio
import time

from astracore import db
from astracore.core import freshness
from astracore.esi import character
from astracore.esi.client import ESIUnavailable
from astracore.modules.pi.planner import nextup, operate, upkeep
from astracore.modules.pi.settings import Settings

from test_core import PI_SCOPES, new_id
from test_planner import pi  # noqa: F401 (fixture)

PLANET, OTHER = 40_500_001, 40_500_002
OLD = time.time() - 3 * 86400
OLD_PINS = [{"pin_id": 1, "type_id": 2256, "contents": [{"type_id": 2396, "amount": 400}]}]


def _iso(ts):
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(ts))


def _stub(monkeypatch, pi, *, details_ok=(), assets_ok=False):
    async def token(character_id):
        return "fictional-access"

    async def affiliation(esi, character_id):
        return {}

    async def names(*a, **k):
        return None

    monkeypatch.setattr(character.sso, "access_token", token)
    monkeypatch.setattr(character, "affiliation", affiliation)
    monkeypatch.setattr(character, "_name_colonies", names)
    monkeypatch.setattr(character.sde_loader, "cached", lambda: pi)

    class ESI:
        cache_waits = {}

        async def get(self, path, **options):
            if path.endswith("/skills/"):
                return {"skills": [{"skill_id": sid, "active_skill_level": 5} for sid in character.SKILL_IDS.values()]}
            if path.endswith("/planets/"):
                return [{"planet_id": PLANET, "last_update": _iso(time.time() - 600)},
                        {"planet_id": OTHER, "last_update": _iso(time.time() - 600)}]
            for pid in details_ok:
                if path.endswith(f"/planets/{pid}/"):
                    return {"pins": [{"pin_id": 9, "type_id": 2256, "contents": []}], "links": [], "routes": []}
            if path.endswith("/assets/") and assets_ok:
                return []
            raise ESIUnavailable("simulated outage", "server", 503)
    return ESI()


def _character(name):
    pid, cid = db.create_profile(name), new_id()
    db.link_character(cid, pid, name)
    db.save_token(cid, "fictional-refresh", "fictional-access", 1199, PI_SCOPES)
    db.set_character(cid, status="ok", synced_at=OLD,
                     colonies=[{"planet_id": PLANET, "last_update": _iso(OLD), "pins": OLD_PINS,
                                "links": [], "routes": []}],
                     assets=[{"type_id": 2396, "qty": 4, "location_id": 60_000_101}])
    return pid, cid


def test_failed_colony_details_and_assets_keep_dated_last_known_data_and_are_not_fresh(monkeypatch, pi):
    pid, cid = _character("Fictional Partial Pilot")
    try:
        asyncio.run(character.sync_character(_stub(monkeypatch, pi), cid))
        ch = db.get_character(cid)
        known, new = {c["planet_id"]: c for c in ch["colonies"]}[PLANET], {c["planet_id"]: c for c in ch["colonies"]}[OTHER]
        # the colony we knew keeps its pins, dated to the snapshot they came from
        assert known["pins"] == OLD_PINS and known["details_stale"]
        assert known["last_update"] == _iso(OLD) and known["details_at"] == OLD
        # a colony never read has no invented empty layout
        assert new["details_missing"] and "pins" not in new
        # old assets stay, but the sync record says they weren't read now
        assert ch["assets"] and ch["sync"]["assets"]["failed_at"] >= ch["sync"]["assets"].get("at", 0)
        assert ch["sync"]["skills"]["at"] > OLD and "failed_at" not in ch["sync"]["skills"]
        assert ch["sync"]["colony_details"]["failed"] == 2

        gaps = {g["key"] for g in character.sync_gaps(ch)}
        assert {"colony_details", "assets"} <= gaps and "skills" not in gaps and "colonies" not in gaps
        state = freshness.state(pid)
        assert not state["fresh"]
        assert state["partial"] and state["partial"][0]["name"] == "Fictional Partial Pilot"
    finally:
        db.delete_profile(pid)


def test_a_full_refresh_clears_the_gaps(monkeypatch, pi):
    pid, cid = _character("Fictional Recovered Pilot")
    try:
        asyncio.run(character.sync_character(_stub(monkeypatch, pi), cid))
        asyncio.run(character.sync_character(_stub(monkeypatch, pi, details_ok=(PLANET, OTHER), assets_ok=True), cid))
        ch = db.get_character(cid)
        assert character.sync_gaps(ch) == []
        assert not any(c.get("details_missing") or c.get("details_stale") for c in ch["colonies"])
        assert freshness.state(pid)["fresh"] and not freshness.state(pid)["partial"]
    finally:
        db.delete_profile(pid)


def test_missing_details_give_no_build_or_pickup_conclusion(pi):
    ch = {"character_id": 7, "name": "Fictional Pilot", "ccu_level": 5, "synced_at": time.time(),
          "colonies": [{"planet_id": OTHER, "last_update": _iso(time.time()), "details_missing": True}]}
    plan = {"characters": [{"character_id": 7, "name": "Fictional Pilot"}],
            "colonies": [{"character_id": 7, "planet_id": OTHER, "product": "Biofuels", "action": "keep"}]}
    live = operate.progress_against(pi, plan, [ch])
    assert live["colonies"][0]["action"] == "unknown"          # not "new" or "rebuild"
    assert live["removals"] == []
    progress = operate.build_progress(live)
    assert progress["new"] == progress["rebuild"] == 0 and progress["unknown"] == 1
    assert operate.colonies_status(pi, [ch], None)["pickups"] == []

    up = upkeep.schedule(pi, Settings(), [ch], plan)
    row = up["colonies"][0]
    assert row["details_missing"] and row["output"] is None and row["next"] is None and row["collect_hours"] is None
    items = nextup.next_up(up, progress=progress)
    assert [i["kind"] for i in items][:1] == ["refresh"] and "details" in items[0]["when"]
    assert not [i for i in items if i["kind"] in ("build", "rebuild", "remove", "collect")]
