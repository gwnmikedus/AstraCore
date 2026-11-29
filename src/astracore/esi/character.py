"""Authenticated character data: PI skills, colonies, and everything needed to follow
products from planet to liquid ISK (assets, contracts, market orders, wallet)."""
from __future__ import annotations

import asyncio
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Dict, List, Optional

from astracore import db
from astracore.modules.pi.static_data import buyback, sde_loader, carrier, destinations
from . import public, sso
from .client import ESIClient, ESIError

SKILL_IDS = {
    "Interplanetary Consolidation": 2495,
    "Command Center Upgrades": 2505,
    "Planetology": 2406,
    "Advanced Planetology": 2403,
    "Remote Sensing": 13279,
    "Accounting": 16622,
    "Broker Relations": 3446,
    # A jump freighter's range and isotope use, for self-haul trips in one (#427)
    "Jump Drive Calibration": 21611,
    "Jump Fuel Conservation": 21610,
    "Jump Freighters": 29029,
}
LOCATIONS_KEY = "locations_v1"
PRIVATE_CACHE_CLEANUP = "private_esi_cache_cleanup_v1"
HISTORY_DAYS = 45


def clear_legacy_private_cache() -> None:
    """Remove old shared private responses; refresh customs data once under current permissions."""
    with db.session() as c:
        c.execute("DELETE FROM http_cache WHERE url LIKE '%#auth'")
        row = c.execute("SELECT value FROM kv WHERE key=?", (LOCATIONS_KEY,)).fetchone()
        if row:
            cache = json.loads(row["value"])
            shared = {k: v for k, v in cache.items() if int(k) <= 1_000_000_000_000}
            c.execute("UPDATE kv SET value=? WHERE key=?", (json.dumps(shared), LOCATIONS_KEY))
        done = c.execute("SELECT value FROM kv WHERE key=?", (PRIVATE_CACHE_CLEANUP,)).fetchone()
        if not done:
            c.execute("UPDATE characters SET customs_offices_json='[]'")
            c.execute("INSERT INTO kv(key,value) VALUES(?,?)", (PRIVATE_CACHE_CLEANUP, "true"))


AFFILIATION_BATCH = 1000   # ESI takes up to 1000 character ids per call


async def affiliations(esi: ESIClient, character_ids) -> Dict[int, Dict]:
    """Corporation and alliance of each character, from the public `POST /characters/affiliation/`: no token
    needed, so it also works for characters whose EVE login expired. One call per 1000 ids, cached an hour."""
    ids = sorted({int(i) for i in character_ids})
    rows: List[dict] = []
    for i in range(0, len(ids), AFFILIATION_BATCH):
        rows += await esi.post("/characters/affiliation/", ids[i:i + AFFILIATION_BATCH], ttl=3600)
    names = await public.ids_to_names(esi, {r[k] for r in rows for k in ("corporation_id", "alliance_id")
                                            if r.get(k)}) if rows else {}
    out = {}
    for row in rows:
        out[row["character_id"]] = {
            "corporation_id": row.get("corporation_id"),
            "corporation_name": names.get(row.get("corporation_id"), ""),
            "alliance_id": row.get("alliance_id"),
            "alliance_name": names.get(row.get("alliance_id"), "") if row.get("alliance_id") else "",
        }
    return out


async def affiliation(esi: ESIClient, character_id: int) -> Dict:
    found = await affiliations(esi, [character_id])
    return found.get(int(character_id)) or {"corporation_id": None, "corporation_name": "",
                                            "alliance_id": None, "alliance_name": ""}


async def refresh_affiliations(esi: ESIClient, characters: List[dict]) -> List[dict]:
    """Store each character's current corporation and alliance (one batched public call, also for characters
    without a working login) and update `characters` in place. Returns the characters whose alliance changed:
    [{character_id, name, before, after}] with alliance names."""
    if not characters:
        return []
    found = await affiliations(esi, [c["character_id"] for c in characters])
    changed = []
    for c in characters:
        aff = found.get(int(c["character_id"]))
        # skip what ESI didn't answer, and names it couldn't resolve (never store a blank over a real name)
        if not aff or not aff["corporation_name"] or aff["alliance_id"] and not aff["alliance_name"]:
            continue
        if all(c.get(k) == v for k, v in aff.items()):
            continue
        if (c.get("alliance_id") or None) != (aff["alliance_id"] or None):
            changed.append({"character_id": c["character_id"], "name": c.get("name", ""),
                            "before": c.get("alliance_name") or "", "after": aff["alliance_name"]})
        db.set_character(c["character_id"], **aff)
        c.update(aff)
    return changed


def _recent(ts: Optional[str]) -> bool:
    if not ts:
        return True
    try:
        when = datetime.strptime(ts, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)
    except ValueError:
        return True
    return when > datetime.now(timezone.utc) - timedelta(days=HISTORY_DAYS)


async def _safe(coro, default):
    try:
        return await coro
    except ESIError:
        return default


async def _name_colonies(esi: ESIClient, colonies: List[dict]) -> None:
    """Keep each colony's planet and system name, so Operate can name planets outside the selected
    area too (public, long-cached lookups; a failure only leaves the name out)."""
    if not colonies:
        return
    planets = await asyncio.gather(*[public.planet(esi, c["planet_id"]) for c in colonies], return_exceptions=True)
    systems = {c["solar_system_id"] for c in colonies if c.get("solar_system_id")}
    names = await _safe(public.ids_to_names(esi, systems), {}) if systems else {}
    for col, p in zip(colonies, planets):
        if isinstance(p, dict) and p.get("name"):
            col["planet_name"] = p["name"]
        if names.get(col.get("solar_system_id")):
            col["system_name"] = names[col["solar_system_id"]]


async def resolve_locations(esi: ESIClient, token: str, ids: List[int], owner: int,
                            previous: Optional[Dict[int, dict]] = None) -> Dict[int, dict]:
    """Share public station names; resolve private structures using this character's token.

    A lookup that fails is only "no docking access" when ESI says so (403). Anything else (5xx, a timeout,
    an error limit, 404) leaves the location *unresolved*: then `previous` (this character's last resolved
    locations) is kept, or it is marked unresolved, never as locked."""
    known = locations()
    previous = previous or {}
    resolved = {}
    # Public failures retry after a day; private structures always check the current character's access.
    todo = [i for i in set(ids) if i > 1_000_000_000_000 or i not in known
            or (known[i].get("unknown") and time.time() - known[i].get("at", 0) > 86400)]
    for lid in todo:
        info, reason = None, "unresolved"
        try:
            if 60_000_000 <= lid < 64_000_000:
                st = await esi.get(f"/universe/stations/{lid}/", ttl=30 * 86400)
                info = {"name": st["name"], "system_id": st["system_id"]}
            elif lid > 1_000_000_000_000:
                st = await esi.get(f"/universe/structures/{lid}/", token=token, owner=owner, ttl=7 * 86400)
                info = {"name": st["name"], "system_id": st["solar_system_id"]}
            elif 30_000_000 <= lid < 33_000_000:
                info = {"name": "In space", "system_id": lid}
        except ESIError as e:
            reason = "denied" if lid > 1_000_000_000_000 and _forbidden(e) else "unresolved"
        if info:
            sysn = await _safe(public.ids_to_names(esi, [info["system_id"]]), {})
            info["system"] = sysn.get(info["system_id"], "")
        if not info and reason != "denied":
            if known.get(lid) and not known[lid].get("unknown"):
                continue   # keep what we resolved earlier
            old = previous.get(lid)
            if old and not old.get("unknown"):
                resolved[lid] = old   # EVE didn't answer this time: this character's last answer still holds
                continue
        resolved[lid] = info or unknown_location(lid, reason)
        if lid <= 1_000_000_000_000:
            known[lid] = resolved[lid]
    db.kv_set(LOCATIONS_KEY, {str(k): v for k, v in known.items()})
    return {i: resolved.get(i, known.get(i)) for i in ids if i in resolved or i in known}


def _forbidden(e: ESIError) -> bool:
    status = getattr(e, "status", None)
    return status == 403 or (status is None and str(e).startswith("403"))


def unknown_location(lid: int, reason: str = "unresolved") -> dict:
    """Never show a raw id: locations we can't read are named for what they are. `reason` is "denied"
    (ESI refused this character: no docking access) or "unresolved" (no answer yet, or an older record)."""
    if lid > 1_000_000_000_000:
        name = "Unknown structure (no docking access)" if reason == "denied" else "Unresolved structure"
    elif 60_000_000 <= lid < 64_000_000:
        name = "Unresolved station"
    else:
        name = "Unknown location"
    return {"name": name, "system_id": None, "system": "", "unknown": True, "reason": reason, "at": time.time()}


def location_access(loc: Optional[dict]) -> str:
    """"ok", "denied" (ESI confirmed no docking access) or "unresolved" (we don't know where or whether)."""
    if loc and not loc.get("unknown"):
        return "ok"
    return "denied" if (loc or {}).get("reason") == "denied" else "unresolved"


def _previous_locations(me: dict) -> Dict[int, dict]:
    """This character's last resolved locations, to keep when ESI doesn't answer a lookup this time."""
    out: Dict[int, dict] = {}
    for a in me.get("assets") or []:
        if a.get("location") and not a["location"].get("unknown"):
            out[a["location_id"]] = a["location"]
    for o in me.get("orders") or []:
        if o.get("location") and not o["location"].get("unknown"):
            out[o["location_id"]] = o["location"]
    for c in me.get("contracts") or []:
        for k in ("start", "end"):
            loc = c.get(f"{k}_location")
            if loc and not loc.get("unknown") and c.get(f"{k}_location_id"):
                out[c[f"{k}_location_id"]] = loc
    return out


def locations() -> Dict[int, dict]:
    out = {}
    for k, v in (db.kv_get(LOCATIONS_KEY) or {}).items():
        if int(k) > 1_000_000_000_000:
            continue
        if str(v.get("name", "")).startswith("Location ") and not v.get("system_id"):   # MVP cache entries
            v = {**unknown_location(int(k)), "at": 0}
        out[int(k)] = v
    return out


def _layout_network(det: dict) -> Dict[str, List[dict]]:
    """A colony layout's links and routes, kept compactly for the upkeep route check.

    Colonies stored before this existed have no `routes` key: that means "unknown until the
    next ESI refresh", not "nothing routed"."""
    return {
        "links": [{"source_pin_id": ln.get("source_pin_id"), "destination_pin_id": ln.get("destination_pin_id"),
                   "link_level": ln.get("link_level", 0)} for ln in det.get("links", []) or []],
        "routes": [{"source_pin_id": r.get("source_pin_id"), "destination_pin_id": r.get("destination_pin_id"),
                    "content_type_id": r.get("content_type_id"), "quantity": r.get("quantity", 0)}
                   for r in det.get("routes", []) or []],
    }


# Per-endpoint sync status (#405). A refresh can read the skills and colony list but not a colony's details
# or the assets: `synced_at` then says when AstraCore last asked, and `sync` says what it actually got.
# (Contracts, orders and the wallet keep their last copy on a failure too; they're optional scopes, so not listed.)
SYNC_LABELS = (("skills", "skills"), ("colonies", "colony list"), ("colony_details", "colony details"),
               ("assets", "assets"))


def _start_sync(me: dict, now: float, *read: str) -> Dict[str, dict]:
    sync = {k: dict(v) for k, v in (me.get("sync") or {}).items() if isinstance(v, dict)}
    for key in read:
        _mark(sync, key, True, now)
    return sync


def _mark(sync: Dict[str, dict], key: str, ok: bool, now: float, **extra) -> None:
    """Record one endpoint's outcome: a success moves `at`; a failure keeps the last success and adds `failed_at`."""
    entry = dict(sync.get(key) or {})
    if ok:
        entry = {"at": now}
    else:
        entry["failed_at"] = now
    entry.update(extra)
    sync[key] = entry


def sync_gaps(ch: dict) -> List[dict]:
    """Endpoints whose latest read failed: [{key, label, at (last success or None)}], in SYNC_LABELS order."""
    sync = ch.get("sync") or {}
    out = []
    for key, label in SYNC_LABELS:
        e = sync.get(key) or {}
        if e.get("failed_at") and e["failed_at"] >= (e.get("at") or 0):
            if key == "colony_details" and e.get("of") and e.get("failed") and e["failed"] < e["of"]:
                label = f"details of {e['failed']} of {e['of']} colonies"
            out.append({"key": key, "label": label, "at": e.get("at")})
    return out


def _merge_colony_details(colonies_raw: List[dict], details: list, previous: List[dict],
                          previous_synced: Optional[float], now: float) -> List[dict]:
    """The colony list with each colony's pins. When ESI didn't return a colony's details this time, keep the
    last-known pins with the snapshot date they came from (never an empty colony that looks real); with nothing
    known yet the colony is marked `details_missing` so Operate draws no conclusion from it."""
    before = {c.get("planet_id"): c for c in previous}
    out = []
    for col, det in zip(colonies_raw, details):
        col = dict(col)
        if not isinstance(det, Exception):
            col["pins"] = det.get("pins", [])
            col.update(_layout_network(det))
            col["details_at"] = now
        else:
            old = before.get(col.get("planet_id")) or {}
            if "pins" in old and not old.get("details_missing"):
                col["listed_update"] = col.get("last_update")
                for k in ("pins", "links", "routes", "last_update"):
                    if k in old:
                        col[k] = old[k]
                col["details_at"] = old.get("details_at") or previous_synced
                col["details_stale"] = True
            else:
                col["details_missing"] = True
        out.append(col)
    return out


# What a pilot recognises in each live character route, for "EVE hasn't updated this yet".
LIVE_ROUTES = (("skills/", "skills"), ("planets/", "colonies"), ("assets/", "assets"),
               ("contracts/", "contracts"), ("orders/", "market orders"), ("wallet/", "wallet"))


def esi_waits(esi: ESIClient, character_id: int) -> Dict[str, int]:
    """{label: seconds} for this character's live data that came from cache because ESI had nothing
    newer yet (its `Expires` hasn't passed), with the time until ESI publishes the next copy."""
    prefix = f"/characters/{int(character_id)}/"
    waits: Dict[str, int] = {}
    now = time.time()
    for path, until in esi.cache_waits.items():
        if not path.startswith(prefix) or until <= now:
            continue
        rest = path[len(prefix):]
        for route, label in LIVE_ROUTES:
            # the route itself, colony details and the wallet's sub-routes; not contract items (kept a day)
            if rest == route or (route in ("planets/", "wallet/") and rest.startswith(route)):
                waits[label] = max(waits.get(label, 0), int(until - now) + 1)
    return waits


def wait_note(waits: Dict[str, int]) -> str:
    """One short sentence for the refresh message, or "" when everything was read fresh."""
    if not waits:
        return ""
    labels = [label for _, label in LIVE_ROUTES if label in waits]
    names = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " and " + labels[-1]
    minutes = max(1, -(-max(waits.values()) // 60))
    one = names == "wallet"     # every other label is plural
    return (f"{names[:1].upper()}{names[1:]} {'is' if one else 'are'} unchanged until EVE "
            f"updates {'it' if one else 'them'} (in up to {minutes} min).")


async def sync_character(esi: ESIClient, character_id: int) -> Dict:
    """Read the character's data. Each route comes from cache until ESI's `Expires` passes (ESI only
    has a new copy then; asking earlier counts as circumventing its cache), then it is revalidated."""
    from astracore.core.auth import bundle_active

    me = db.get_character(character_id)
    if not me:
        raise RuntimeError("Unknown character.")
    db.purge_expired_private_cache()
    token = await sso.access_token(character_id)
    if not token:
        raise RuntimeError("No EVE login for this character; log in again.")
    me = db.get_character(character_id) or me     # scopes may have changed with the refresh
    cid = character_id
    pi = sde_loader.cached()
    pi_types = {t for t in pi.items} if pi else set()

    skills_raw = await esi.get(f"/characters/{cid}/skills/", token=token, owner=cid)
    levels = {s["skill_id"]: s.get("active_skill_level", s.get("trained_skill_level", 0))
              for s in skills_raw.get("skills", [])}
    skills = {name: int(levels.get(sid, 0)) for name, sid in SKILL_IDS.items()}

    colonies_raw: List[dict] = await esi.get(f"/characters/{cid}/planets/", token=token, owner=cid)
    now = time.time()
    sync = _start_sync(me, now, "skills", "colonies")
    details = await asyncio.gather(*[
        esi.get(f"/characters/{cid}/planets/{c['planet_id']}/", token=token, owner=cid)
        for c in colonies_raw
    ], return_exceptions=True)
    colonies = _merge_colony_details(colonies_raw, details, me.get("colonies") or [], me.get("synced_at"), now)
    failed = sum(isinstance(d, Exception) for d in details)
    _mark(sync, "colony_details", not failed, now, failed=failed, of=len(colonies_raw))
    await _name_colonies(esi, colonies)

    extra: Dict = {}
    before = _previous_locations(me)
    # --- assets: PI products wherever they are (top-level location resolved) ------
    assets_raw = await _safe(esi.get(f"/characters/{cid}/assets/", token=token, owner=cid), None)
    if assets_raw is not None:
        by_item = {a["item_id"]: a for a in assets_raw}

        def top(a):
            seen = 0
            while a.get("location_type") == "item" and a["location_id"] in by_item and seen < 10:
                a = by_item[a["location_id"]]
                seen += 1
            return a["location_id"]
        assets = [{"type_id": a["type_id"], "qty": a["quantity"], "location_id": top(a),
                   "flag": a.get("location_flag")} for a in assets_raw if a["type_id"] in pi_types]
        resolved = await resolve_locations(esi, token, [a["location_id"] for a in assets], cid, before)
        for a in assets:
            a["location"] = resolved[a["location_id"]]
        extra["assets"] = assets
    _mark(sync, "assets", assets_raw is not None, now)

    # --- contracts (keep recent ones; items for courier providers / PI-relevant ones) ------------------
    contracts_raw = await _safe(esi.get(f"/characters/{cid}/contracts/", token=token, owner=cid), None)
    if contracts_raw is not None:
        previous = {c.get("contract_id"): c for c in (me.get("contracts") or [])}
        contracts = []
        for c in contracts_raw:
            if c.get("type") not in ("courier", "item_exchange") or not _recent(c.get("date_issued")):
                continue
            row = {k: c.get(k) for k in ("contract_id", "type", "status", "assignee_id", "acceptor_id",
                                         "issuer_id", "price", "reward", "collateral", "volume",
                                         "start_location_id", "end_location_id", "date_issued",
                                         "date_accepted", "date_completed", "date_expired", "title")}
            prov = carrier.by_corp(c.get("assignee_id")) or carrier.by_corp(c.get("acceptor_id"))
            row["carrier"] = bool(prov)
            row["carrier_name"] = prov.name if prov else ""
            bb = buyback.by_corp(c.get("assignee_id")) or buyback.by_corp(c.get("acceptor_id"))
            row["buyback"] = bool(bb)
            row["buyback_name"] = bb.name if bb else ""
            if row["carrier"] or c.get("type") == "item_exchange":
                items = await _safe(esi.get(f"/characters/{cid}/contracts/{c['contract_id']}/items/",
                                            token=token, owner=cid, ttl=86400), None)
                if items is None:
                    # ESI didn't return the items: keep what an earlier refresh saw rather than calling a
                    # PI courier non-PI (it would vanish from In transit and the courier costs)
                    old = previous.get(c["contract_id"]) or {}
                    row["items"] = old.get("items", [])
                    row["pi"] = old.get("pi", bool(row["carrier"] and c.get("type") == "courier"))
                else:
                    row["items"] = [{"type_id": i["type_id"], "qty": i["quantity"]} for i in items
                                    if i.get("is_included", True)]
                    row["pi"] = any(i["type_id"] in pi_types for i in row["items"])
            contracts.append(row)
        resolved = await resolve_locations(esi, token, [x for c in contracts for x in
                                                      (c["start_location_id"], c["end_location_id"]) if x], cid,
                                     before)
        for c in contracts:
            c["start_location"] = resolved.get(c["start_location_id"])
            c["end_location"] = resolved.get(c["end_location_id"])
        extra["contracts"] = contracts

    # --- market orders -------------------------------------------------------------------------
    orders_raw = await _safe(esi.get(f"/characters/{cid}/orders/", token=token, owner=cid), None)
    if orders_raw is not None:
        extra["orders"] = [{k: o.get(k) for k in ("order_id", "type_id", "price", "volume_remain",
                                                   "volume_total", "location_id", "region_id", "issued",
                                                   "is_buy_order", "duration")}
                           for o in orders_raw if o["type_id"] in pi_types]
        resolved = await resolve_locations(esi, token, [o["location_id"] for o in extra["orders"]], cid, before)
        for o in extra["orders"]:
            o["location"] = resolved[o["location_id"]]

    # --- docking access at the coalition markets a courier delivers to (#272) ------------------------
    # The structures scope answers 403 without docking access; anything else stays unknown.
    market_ids = destinations.structure_ids()
    if market_ids:
        resolved = await _safe(resolve_locations(esi, token, market_ids, cid, before), None)
        if resolved is not None:
            destinations.record_access(cid, {sid: location_access(resolved.get(sid)) for sid in market_ids})

    # --- wallet: balance + ISK that came in from PI sales / buybacks -------------------------
    balance = await _safe(esi.get(f"/characters/{cid}/wallet/", token=token, owner=cid), None)
    if balance is not None:
        tx = await _safe(esi.get(f"/characters/{cid}/wallet/transactions/", token=token, owner=cid), None)
        journal = await _safe(esi.get(f"/characters/{cid}/wallet/journal/", token=token, owner=cid), None)
        # Operate says when a figure is incomplete: a failed request is not "no trades" (#407)
        complete = {"transactions": tx is not None, "journal": journal is not None}
        tx, journal = tx or [], journal or []

        def trades(bought: bool) -> List[dict]:
            return [{"date": t["date"], "type_id": t["type_id"], "qty": t["quantity"],
                     "unit_price": t["unit_price"], "location_id": t["location_id"],
                     "transaction_id": t.get("transaction_id")}
                    for t in tx if bool(t.get("is_buy")) == bought and t["type_id"] in pi_types and _recent(t["date"])]
        extra["wallet"] = {
            "balance": balance,
            "complete": complete,
            "sales": trades(False),
            "purchases": trades(True),   # PI goods bought (factory inputs): Operate charges them to the sales
            "journal": [{"date": j["date"], "ref_type": j["ref_type"], "amount": j.get("amount", 0.0),
                         "context_id": j.get("context_id"), "description": j.get("description", "")}
                        for j in journal if _recent(j["date"]) and j["ref_type"] in (
                            "contract_price", "contract_reward", "contract_collateral",
                            "contract_brokers_fee", "contract_price_payment_corp",
                            "market_transaction", "transaction_tax", "brokers_fee",
                            "planetary_export_tax", "planetary_import_tax")],
        }

    # --- standings (broker fee) and customs offices the corporation owns (needs Director) ------
    standings = await _safe(esi.get(f"/characters/{cid}/standings/", token=token, owner=cid, ttl=86400), None)
    if standings is not None:
        extra["standings"] = standings

    aff = await affiliation(esi, cid)
    # Real POCO tax only when the user opted in to the customs bundle (and didn't switch it off).
    if aff.get("corporation_id") and bundle_active(me, "pi.optional.customs"):
        offices = await _safe(esi.get(f"/corporations/{aff['corporation_id']}/customs_offices/",
                                      token=token, owner=cid, ttl=86400), [])
        extra["customs_offices"] = [{**o, "owner_corporation_id": aff["corporation_id"]} for o in offices]
    else:
        extra["customs_offices"] = []
    db.set_character(
        cid,
        skills=skills, colonies=colonies, synced_at=now, sync=sync,
        slots=1 + skills["Interplanetary Consolidation"],
        ccu_level=skills["Command Center Upgrades"],
        **aff, **extra,
    )
    return {"skills": skills, "colonies": colonies, **extra, "esi_waits": esi_waits(esi, cid)}

