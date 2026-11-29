"""Every solar system's name, region and security, for the guided Home step's autocomplete (#392).

Read from the Fuzzwork SDE dump (``mapSolarSystems`` + ``mapRegions``) in the background, at most once a day
with HTTP validators, and kept as one compact list in the database. Searching never calls out: a keystroke
only ranks what is stored. Until the list is in, the pilot's own area and the courier pickups still match.
"""
from __future__ import annotations

import asyncio
import csv
import io
import logging
import time
from typing import Dict, Iterable, List, Optional, Tuple

import httpx

from astracore import db
from astracore.core.releases import user_agent
from .sde_loader import FUZZWORK

CACHE_KEY = "universe_systems_v1"
TABLES = ("mapSolarSystems", "mapRegions")
CHECK_EVERY = 24 * 3600
RETRY_EVERY = 3600
MIN_SYSTEMS = 5000              # a k-space list shorter than this is a broken download, not the universe
KSPACE_REGIONS = range(10000000, 11000000)
WORMHOLE_REGIONS = range(11000000, 12000000)   # J-space homes are real PI homes; Abyssal and void are not
MIN_QUERY = 2
LIMIT = 12
log = logging.getLogger("astracore")
_task: Optional[asyncio.Task] = None
_memo: Optional[List[list]] = None     # the stored list, decoded once per process (refresh replaces it)


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=60, headers={"User-Agent": user_agent()})


def display_security(sec: float) -> float:
    """Security as EVE shows it: one decimal, and a system just above 0.0 shows (and counts) as 0.1."""
    if 0.0 < sec < 0.05:
        return 0.1
    return round(sec + (1e-9 if sec >= 0 else -1e-9), 1)


def build(systems_csv: str, regions_csv: str) -> List[list]:
    """``[[name, region, security], ...]`` for k-space and wormhole systems, sorted by name."""
    regions = {int(r["regionID"]): r["regionName"] for r in csv.DictReader(io.StringIO(regions_csv.lstrip("﻿")))}
    out, kspace = [], 0
    for row in csv.DictReader(io.StringIO(systems_csv.lstrip("﻿"))):
        rid = int(row["regionID"])
        if rid not in KSPACE_REGIONS and rid not in WORMHOLE_REGIONS:
            continue
        kspace += rid in KSPACE_REGIONS
        out.append([row["solarSystemName"], regions.get(rid, ""), display_security(float(row["security"]))])
    if kspace < MIN_SYSTEMS:
        raise ValueError("solar-system list is too short")
    return sorted(out, key=lambda s: s[0].casefold())


def cached() -> List[list]:
    global _memo
    if not _memo:
        _memo = (db.kv_get(CACHE_KEY) or {}).get("systems") or []
    return _memo


def _due(source: dict, now: float) -> bool:
    wait = RETRY_EVERY if source.get("error") else CHECK_EVERY
    return now - source.get("attempted_at", 0) >= wait


async def refresh(force: bool = False) -> None:
    """Fetch the list if it is missing or due. Failures keep the last list and retry after an hour."""
    global _memo
    previous = db.kv_get(CACHE_KEY) or {}
    source = previous.get("source") or {}
    now = time.time()
    if previous.get("systems") and not force and not _due(source, now):
        return
    try:
        tables, texts = {}, {}
        conditional = bool(previous.get("systems")) and not force
        async with _client() as client:
            async def fetch(name: str, conditional: bool) -> None:
                old = (source.get("tables") or {}).get(name) or {}
                headers = {}
                if conditional and old.get("etag"):
                    headers["If-None-Match"] = old["etag"]
                if conditional and old.get("last_modified"):
                    headers["If-Modified-Since"] = old["last_modified"]
                response = await client.get(FUZZWORK.format(name), headers=headers)
                if response.status_code == 304 and headers:
                    tables[name] = old
                    return
                response.raise_for_status()
                texts[name] = response.text
                tables[name] = {"etag": response.headers.get("etag"),
                                "last_modified": response.headers.get("last-modified")}

            for name in TABLES:
                await fetch(name, conditional)
            for name in TABLES:            # one table changed: the list is rebuilt from both
                if texts and name not in texts:
                    await fetch(name, False)
        systems = build(texts["mapSolarSystems"], texts["mapRegions"]) if texts else previous["systems"]
        db.kv_set(CACHE_KEY, {"systems": systems, "source": {
            "url": FUZZWORK, "tables": tables, "attempted_at": now, "checked_at": now, "error": None}})
        _memo = systems
    except (httpx.HTTPError, ValueError, KeyError, csv.Error) as exc:
        log.warning("solar-system list refresh failed; autocomplete keeps the last list: %s", exc)
        db.kv_set(CACHE_KEY, {**previous, "source": {**source, "attempted_at": now, "error": str(exc)}})


def refresh_soon() -> None:  # called from a request, inside the running loop
    """Start a background refresh when one is due and none is running. Never waits for it."""
    global _task
    source = (db.kv_get(CACHE_KEY) or {}).get("source") or {}
    if (_task and not _task.done()) or (cached() and not _due(source, time.time())):
        return
    try:
        _task = asyncio.get_running_loop().create_task(_refresh_logged())
    except RuntimeError:   # no loop (a sync caller): the next request starts it
        _task = None


async def _refresh_logged() -> None:
    try:
        await refresh()
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - autocomplete is optional; typing a full name still works
        log.exception("solar-system list refresh")


def _match(name: str, q: str) -> Optional[int]:
    """0 = exact, 1 = starts with, 2 = a word starts with (after a space or dash), 3 = contains; None = no match."""
    n = name.casefold()
    if n == q:
        return 0
    if n.startswith(q):
        return 1
    at = n.find(q)
    if at < 0:
        return None
    while at >= 0:
        if n[at - 1] in " -":
            return 2
        at = n.find(q, at + 1)
    return 3


def search(query: str, own: Iterable[dict], universe: Iterable[list], limit: int = LIMIT) -> List[dict]:
    """Systems matching `query` (case-insensitive, at least two characters).

    An exact name comes first; then the pilot's own space (``own``: their area and courier pickups, each
    ``{name, region, security, kind}``) before any other system; within each, prefix before word-start before
    contains, then shorter and alphabetical names."""
    q = query.strip().casefold()
    if len(q) < MIN_QUERY:
        return []
    found: Dict[str, Tuple[tuple, dict]] = {}
    for row in own:
        m = _match(row["name"], q)
        key = row["name"].casefold()
        if m is not None and key not in found:
            found[key] = ((m != 0, 0, m, len(key), key), {**row, "own": True})
    for name, region, security in universe:
        key = name.casefold()
        if key in found:
            if not found[key][1].get("region"):    # an own system the area didn't name a region for
                found[key][1].update(region=region, security=security)
            continue
        m = _match(name, q)
        if m is not None:
            found[key] = ((m != 0, 1, m, len(key), key),
                          {"name": name, "region": region, "security": security, "kind": None, "own": False})
    return [row for _, row in sorted(found.values(), key=lambda kv: kv[0])[:limit]]


def own_systems(area: Optional[dict], pickups: Iterable[str]) -> List[dict]:
    """The pilot's own space for `search`: courier pickups (``kind: courier``) and the loaded area (``area``)."""
    by_name = {s["name"].casefold(): s for s in ((area or {}).get("systems") or {}).values()}
    rows, seen = [], set()
    for name in pickups:
        s = by_name.get(name.casefold())
        rows.append({"name": name, "region": (s or {}).get("region", ""),
                     "security": display_security(s["security"]) if s else None, "kind": "courier"})
        seen.add(name.casefold())
    for key, s in sorted(by_name.items()):
        if key not in seen:
            rows.append({"name": s["name"], "region": s.get("region", ""),
                         "security": display_security(s.get("security", 0.0)), "kind": "area"})
    return rows
