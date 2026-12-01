"""AstracorePI: everything a plan needs for one profile, solving through the fair-use gate,
and the dashboard tile."""
from __future__ import annotations

import asyncio
import copy
import hashlib
import json
import logging
import math
import time
from collections import defaultdict
from typing import Dict, List, Optional, Tuple

from astracore import db
from astracore.core import fmt, releases
from astracore.core.solvegate import GATE, Skipped, Superseded, cache_key
from astracore.esi import errors as esi_errors
from astracore.esi.client import ESIClient

from . import store
from .intel import area as area_mod
from .intel import richness as rich
from .intel import space as space_mod
from .module import PI_REQUIRED
from .planner import areas, checklist, compare, demand, dropouts, haul, nextup, notices, operate, optimizer, prices, selling, setups, upkeep
from .planner import courier_reach as courier_reach_mod
from .planner import hub_reach
from .planner import skills as skills_mod
from .settings import Settings, auto_teamwork, hour_value
from .static_data import dalshooth, jump_map, sde_loader, carrier, destinations

log = logging.getLogger("astracore")
REQUIRED_SCOPES = set(PI_REQUIRED.scopes)
REPLAN_MIN_GAIN = 0.001   # a re-plan around thin markets must earn at least 0.1% more to replace the first


def pi_ready(ch: dict) -> bool:
    """The character's token covers AstracorePI's required bundle."""
    return REQUIRED_SCOPES <= set(ch.get("scopes") or []) and ch.get("status") == "ok"


def characters(profile_id: int, enabled_only: bool = False) -> List[dict]:
    return db.list_characters(profile_id, enabled_only=enabled_only)


def planning_characters(profile_id: int) -> List[dict]:
    """Included in AstracorePI and readable (a character still needing a login keeps its last data)."""
    return [c for c in db.list_characters(profile_id, enabled_only=True) if c.get("has_token")]


# --------------------------------------------------------------------------- shared loading
async def load_static():
    async with ESIClient() as esi:
        pi = await sde_loader.load(esi)
        tpl = await dalshooth.load(esi, pi.by_name)
    return pi, tpl


LAST_AREA_KEY = "pi_last_area_query:"


def _area_owner(chars, s: Settings) -> str:
    return LAST_AREA_KEY + ",".join(str(c["character_id"]) for c in sorted(chars, key=lambda c: c["character_id"])) \
        + "|" + (s.extra_area or "").strip().lower() \
        + (f"|home:{s.home_system.strip().lower()}:{s.max_jumps}" if s.home_system else "")


async def load_space(chars, s: Settings, force: bool = False, outage: Optional[esi_errors.Outage] = None):
    """The characters' area. When ESI isn't answering, the area they last resolved (noted in `outage`)."""
    try:
        async with ESIClient() as esi:
            if s.home_system:
                area = await space_mod.load_home(esi, s.home_system, s.max_jumps, force=force)
            else:
                await refresh_affiliations(esi, chars)   # the area follows the current alliances
                area = await space_mod.load(esi, chars, s.extra_area, force=force)
            if outage is not None and esi.stale:
                outage.note(esi_errors.ESIUnavailable("served expired public copies", "unreachable"))
    except Exception as e:  # noqa: BLE001 - falls back below, re-raised when there is nothing to show
        if not esi_errors.is_outage(e):
            raise
        query = db.kv_get(_area_owner(chars, s))
        area = area_mod.cached(query) if query else None
        if area is None:
            raise
        log.warning("area: ESI unavailable, showing the last resolved area (%s)", e)
        if outage is not None:
            outage.note(e)
        return area
    if area and area.get("query"):
        db.kv_set(_area_owner(chars, s), area["query"])
    return area


def cached_area(chars, s: Settings) -> Optional[dict]:
    """The area these characters and settings last resolved, from the database only (no ESI call)."""
    query = db.kv_get(_area_owner(chars, s))
    return area_mod.cached(query) if query else None


SPACE_ALLIANCES_KEY = "pi_space_alliances:"   # alliances the saved area selection was made for, per profile
SPACE_NOTICE_KEY = "pi_space_notice:"         # why the selection was reset, shown on Area and Plan
SPACE_NOTICE_FOR = 7 * 86400


def _alliances(chars) -> List[str]:
    return sorted({c["alliance_name"] for c in chars if c.get("alliance_name")})


async def refresh_affiliations(esi: ESIClient, chars: List[dict]) -> List[dict]:
    """Corporation and alliance of `chars` from ESI's public affiliation call, in place (best effort: on any
    failure the stored ones stay). A pilot whose EVE login expired still gets the area of their new alliance.
    When an alliance changed and the profile has no record yet of what its selection was made for, the
    alliances from before are noted, so `reconcile_space` sees the move."""
    from astracore.esi import character as esi_char
    planning = [c for c in chars if c.get("enabled", True) and c.get("has_token", True)]
    before = _alliances(planning)
    try:
        changed = await esi_char.refresh_affiliations(esi, chars)
    except Exception as e:  # noqa: BLE001 - affiliation is a refinement; the stored one still works
        log.warning("affiliation refresh failed: %r", e)
        return []
    for pid in {c.get("profile_id") for c in chars if c.get("profile_id")} if changed else ():
        if db.kv_get(SPACE_ALLIANCES_KEY + str(pid)) is None:
            db.kv_set(SPACE_ALLIANCES_KEY + str(pid), before)
    return changed


def reconcile_space(profile_id: int, chars: List[dict], area: Optional[dict], s: Settings) -> Optional[str]:
    """Reset the saved area selection when it belongs to space the characters left: their alliances changed
    since it was made, or none of its constellations is in the area any more. The new selection is
    `space_mod.default_selection` (also on `s`). Returns the one-line notice for Area and Plan (None: unchanged)."""
    now = _alliances(chars)
    if s.home_system or not area or (area.get("sources") or {}).get("alliances") != now:
        return None   # no area, or one resolved for other alliances (ESI down: the last area shown)
    key = SPACE_ALLIANCES_KEY + str(profile_id)
    before = db.kv_get(key)
    if before is None:
        db.kv_set(key, now)
        before = now
    in_area = {v.get("constellation_id") for v in area["systems"].values()}
    moved = before != now
    lost = bool(s.selected_constellations) and not in_area & set(s.selected_constellations)
    if not moved and not lost:
        return None
    groups = space_mod.grouped(area, chars, store.planet_overrides(profile_id))
    s.selected_constellations = space_mod.default_selection(groups)
    saved = store.load_settings(profile_id)
    saved.selected_constellations = s.selected_constellations
    store.save_settings(profile_id, saved)
    db.kv_set(key, now)
    if moved:
        text = (f"Your alliance changed ({', '.join(before) or 'none'} → {', '.join(now) or 'none'}), "
                "so AstraCore suggested a new area for your current space. Check it and plan again.")
    else:
        text = ("Your saved constellations are no longer in your area, so AstraCore suggested a new one. "
                "Check it and plan again.")
    db.kv_set(SPACE_NOTICE_KEY + str(profile_id), {"text": text, "at": time.time()})
    return text


def space_notice(profile_id: int, now: Optional[float] = None) -> Optional[str]:
    """The last area reset's explanation, for a week or until the pilot saves their area again."""
    note = db.kv_get(SPACE_NOTICE_KEY + str(profile_id))
    now = time.time() if now is None else now
    return note["text"] if note and now - note.get("at", 0) < SPACE_NOTICE_FOR else None


def clear_space_notice(profile_id: int) -> None:
    with db.session() as c:
        c.execute("DELETE FROM kv WHERE key=?", (SPACE_NOTICE_KEY + str(profile_id),))


def plan_outside_area(plan_result: Optional[dict], area: Optional[dict], systems: Dict[int, dict]) -> List[str]:
    """Names of the saved plan's systems outside the pilot's area: colonies outside the selected systems
    (`systems`, see space_mod.selected_systems), or a drop-off that isn't in the area at all.
    Empty: the plan still fits (or there is no area to compare with)."""
    if not plan_result or not area:
        return []
    inside = {int(k) for k in systems}
    known = {int(k) for k in area["systems"]}
    names = {int(c["system_id"]): str(c["system"]) for c in plan_result.get("colonies") or []
             if c.get("system") and c.get("system_id")}
    hub_id = int(plan_result["hub_id"]) if plan_result.get("hub_id") else None
    if hub_id and plan_result.get("hub"):
        names[hub_id] = str(plan_result["hub"])
    return sorted({names[sid] for sid in plan_systems(plan_result).values()
                   if sid not in inside and not (sid == hub_id and sid in known)})


def home_space_warning(profile_id: int) -> List[str]:
    """`plan_outside_area` for Home: the active plan against the last area Operate used. Never calls ESI."""
    plan = store.active_plan(profile_id)
    chars = planning_characters(profile_id)
    if not plan or not chars:
        return []
    s = store.load_settings(profile_id)
    area = cached_space(chars, s)
    systems = ({int(k): v for k, v in area["systems"].items()} if s.auto_area or s.home_system else
               space_mod.selected_systems(area, s.selected_constellations)) if area else {}
    return plan_outside_area(plan["result"], area, systems)


def cached_space(chars, s: Settings) -> Optional[dict]:
    """The area these characters last resolved (what Operate last used), without ESI: Home reads it."""
    query = db.kv_get(_area_owner(chars, s)) if chars else None
    return area_mod.cached(query) if query else None


def plan_systems(plan_result: Optional[dict]) -> Dict[str, int]:
    """{lower-case system name: system id} for the systems a saved plan uses (its drop-off and colonies),
    so its routes resolve even after the area changed."""
    res = plan_result or {}
    out = {str(c["system"]).lower(): int(c["system_id"]) for c in res.get("colonies") or []
           if c.get("system") and c.get("system_id")}
    if res.get("hub") and res.get("hub_id"):
        out[str(res["hub"]).lower()] = int(res["hub_id"])
    return out


def calibrated_yield(chars, area) -> Optional[float]:
    sec = {}
    if area:
        sys_sec = {v["system_id"]: v["security"] for v in area["systems"].values()}
        for c in chars:
            for col in c.get("colonies", []):
                if col.get("solar_system_id") in sys_sec:
                    sec[col["planet_id"]] = sys_sec[col["solar_system_id"]]
    return rich.calibrate_head_yield({c["character_id"]: c["colonies"] for c in chars}, sec, 1.0)


_history_task: Optional[asyncio.Task] = None


def refresh_history_soon(pi) -> None:
    """Regional trade history changes once a day and takes a few hundred ESI calls, so it refreshes
    in the background; plans use the last copy (or the order books alone) meanwhile."""
    global _history_task
    if _history_task and not _history_task.done():
        return

    async def run():
        try:
            async with ESIClient() as esi:
                await prices.refresh_history(esi, pi)
        except Exception:  # noqa: BLE001 - plans still work on order books alone
            log.exception("market history")

    _history_task = asyncio.get_running_loop().create_task(run())


async def warm_history() -> None:
    """At startup: fetch trade history in the background if it's missing or a day old, so the first
    plan on a fresh install already has evidence of demand. Never blocks startup or fails it."""
    if not prices.history_stale():
        return
    try:
        pi = sde_loader.cached()
        if pi is None:
            async with ESIClient() as esi:
                pi = await sde_loader.load(esi)
        refresh_history_soon(pi)
        if _history_task:
            await _history_task
    except asyncio.CancelledError:
        raise
    except Exception:  # noqa: BLE001 - the first plan fetches it again on demand
        log.exception("market history warm-up")


async def refresh_prices(pi) -> bool:
    """Fetch the order books now. False when ESI returned none (the last books stay in use)."""
    async with ESIClient() as esi:
        await prices.refresh(esi, pi)
    return not prices.stale()


_market_task: Optional[asyncio.Task] = None
_routes_task: Optional[asyncio.Task] = None


def _soon(task: Optional[asyncio.Task], job, what: str) -> asyncio.Task:
    """Start `job()` in the background unless the same refresh is already running."""
    if task and not task.done():
        return task

    async def run():
        try:
            await job()
        except Exception:  # noqa: BLE001 - the stored copy stays in use; the next page tries again
            log.exception(what)

    return asyncio.get_running_loop().create_task(run())


def refresh_market_soon(pi) -> None:
    """The order books are shared by every pilot and take a few hundred public ESI calls (seconds), so old ones
    are refreshed in the background while pages keep using the last copy; its age is on the plan."""
    global _market_task
    _market_task = _soon(_market_task, lambda: refresh_prices(pi), "market order books")


def refresh_routes_soon() -> None:
    """Courier tariffs come from the providers' sites (not ESI): read once a day, in the background."""
    global _routes_task
    _routes_task = _soon(_routes_task, carrier.refresh_routes, "courier tariffs")


def market_refreshing() -> bool:
    return bool(_market_task and not _market_task.done())


async def market_data(pi, outage: Optional[esi_errors.Outage] = None):
    """The order books for a plan, without waiting on ESI when there are usable ones: old books (over
    `prices.MAX_AGE`) are served and refreshed in the background. Only a page with no usable books at all (first
    run, or the home regions changed) waits for the fetch."""
    if prices.missing():
        if not await refresh_prices(pi) and outage is not None:
            # no order book loaded: plans use the last ones (refresh keeps them)
            outage.note(None, prices.cached().get("at"))
    elif prices.stale():
        refresh_market_soon(pi)
    if prices.history_stale():
        refresh_history_soon(pi)
    info = carrier.routes_info()
    if not info["at"] or time.time() - info["at"] > 86400:
        refresh_routes_soon()   # plans use the cached or fallback tariffs meanwhile
    return prices.cached()["books"]


async def courier_reach(dropoff: str, area: Optional[dict]) -> None:
    """Find the nearest courier pickup by gate distance for a drop-off whose area doesn't hold one
    (courier_reach.ensure; selling.courier_origin then reads it). Never fails a page: without ESI the
    drop-off simply has no courier until the next try."""
    # Looked up also when a courier that quotes any route picks up at the drop-off (#429): a fixed pickup a few
    # jumps away may ship for a fraction of a jump freighter's price per contract (selling.courier_origin).
    if (not dropoff or dropoff in carrier.courier_origins() or dropoff in selling.HUB_SYSTEMS.values()
            or selling.fixed_pickup(dropoff, area)[0]):
        return
    try:
        async with ESIClient() as esi:
            await courier_reach_mod.ensure(esi, dropoff, area)
    except esi_errors.ESIError:
        pass   # ESI not answering only means no courier yet: the next plan asks again


async def courier_quotes(dropoff: str) -> None:
    """Ask the public couriers that quote any route (Red Frog, Black Frog, PushX, #429) for their price from the
    drop-off to Jita and Amarr, at most once a day per route. Never fails a page: without an answer the recorded
    routes stand."""
    if not dropoff:
        return
    try:
        await carrier.refresh_quotes([dropoff])
    except Exception:  # noqa: BLE001 - a courier's calculator must never break a plan
        log.exception("courier quotes for %s", dropoff)


def _hub_system(name: str) -> str:
    """The solar system of a market hub station (Jita 4-4 -> Jita); other names unchanged."""
    return carrier.MARKET_HUBS[name]["label"] if name in carrier.MARKET_HUBS else name


async def _own_courier_lookups(entry: dict, previous: Optional[dict], spell: bool = False) -> List[str]:
    """Fill in what an own courier needs from EVE (in place): the systems' exact spelling when the universe
    list isn't loaded (`spell`), the gate jumps when it charges per jump and no jump count was typed, and the
    corporation's id for contract recognition. Returns notes for the pilot; raises ValueError when a system
    doesn't exist or the jumps can't be found (the pilot can type them)."""
    from astracore.esi import public
    notes: List[str] = []
    same_corp = previous and (previous.get("corp_name") or "").casefold() == entry["corp_name"].casefold()
    if entry["corp_name"] and same_corp and previous.get("corp_id"):
        entry["corp_id"] = int(previous["corp_id"])
    for k in ("pickup", "dest"):          # spelled when it was saved before
        if previous and entry[k].casefold() == str(previous.get(k) or "").casefold():
            entry[k] = previous[k]
    unspelled = [k for k in ("pickup", "dest") if spell and entry[k] not in carrier.MARKET_HUBS
                 and not (previous and entry[k] == previous.get(k))]
    spelled = False
    need_jumps = entry["per_jump"] > 0 and entry["jumps"] is None
    need_corp = bool(entry["corp_name"]) and not entry["corp_id"]
    if not unspelled and not need_jumps and not need_corp:
        return notes
    try:
        async with ESIClient() as esi:
            if unspelled:
                found = await public.resolve_names(esi, [entry[k] for k in unspelled])
                names = {s["name"].casefold(): s["name"] for s in found.get("systems", [])}
                for k in unspelled:
                    if entry[k].casefold() not in names:
                        raise ValueError(f"No solar system called {entry[k]}. Check the spelling.")
                    entry[k] = names[entry[k].casefold()]
                spelled = True
            if need_jumps:
                ends = [_hub_system(entry["pickup"]), _hub_system(entry["dest"])]
                ids = await courier_reach_mod._system_ids(esi, ends)
                a, b = (ids.get(n.casefold()) for n in ends)
                path = await public.route(esi, a, b) if a and b else None
                if not path:
                    raise ValueError(f"Couldn’t find a gate route from {ends[0]} to {ends[1]}. Enter the number of jumps.")
                entry["jumps"] = len(path) - 1
            if need_corp:
                found = await public.resolve_names(esi, [entry["corp_name"]])
                corp = next((c for c in found.get("corporations", [])
                             if c.get("name", "").casefold() == entry["corp_name"].casefold()), None)
                if corp:
                    entry["corp_name"], entry["corp_id"] = corp["name"], int(corp["id"])
                else:
                    notes.append(f"EVE knows no corporation called {entry['corp_name']}: its contracts aren’t recognised.")
    except esi_errors.ESIError:
        if need_jumps and entry["jumps"] is None:
            raise ValueError("EVE didn’t answer, so the jumps couldn’t be looked up. Enter the number of jumps.") from None
        if need_corp and not entry["corp_id"]:
            notes.append(f"EVE didn’t answer, so contracts to {entry['corp_name']} aren’t recognised yet. Save it again later.")
        if unspelled and not spelled:
            notes.append("EVE didn’t answer, so the system names are saved as you typed them.")
    return notes


async def save_own_courier(profile_id: int, data: dict) -> List[str]:
    """Add or change one of the pilot's own couriers (#428). Returns notes for the pilot; raises ValueError
    with a sentence when the entry can't be saved."""
    from .static_data import universe
    systems = universe.cached()
    entry = carrier.clean_own(data, systems)
    s = store.load_settings(profile_id)
    previous = next((c for c in s.own_couriers if c.get("id") == entry["id"]), None)
    if previous is None and len(s.own_couriers) >= carrier.OWN_MAX:
        raise ValueError(f"You can keep up to {carrier.OWN_MAX} own couriers. Remove one first.")
    notes = await _own_courier_lookups(entry, previous, spell=not systems)
    s = store.load_settings(profile_id)     # what is saved now (the lookups can take a moment)
    if any(c.get("id") == entry["id"] for c in s.own_couriers):
        s.own_couriers = [entry if c.get("id") == entry["id"] else c for c in s.own_couriers]
    else:
        s.own_couriers = s.own_couriers + [entry]
    store.save_settings(profile_id, s)
    carrier.use_own(s.own_couriers)
    return notes


def remove_own_courier(profile_id: int, courier_id: str) -> bool:
    s = store.load_settings(profile_id)
    kept = [c for c in s.own_couriers if c.get("id") != courier_id]
    if len(kept) == len(s.own_couriers):
        return False
    s.own_couriers = kept
    store.save_settings(profile_id, s)
    carrier.use_own(kept)
    return True


async def hub_distance(dropoff: str, area: Optional[dict]) -> None:
    """Look up the gate distance from the drop-off to Jita and Amarr once (hub_reach.ensure), so a self-haul
    trip is timed and charged by the real route (#389, #386). Never fails a page: without ESI the trip stays
    a labelled estimate until the next try."""
    if not dropoff or all(v is not None for v in hub_reach.cached(dropoff).values()):
        return
    try:
        async with ESIClient() as esi:
            await hub_reach.ensure(esi, dropoff, area)
    except esi_errors.ESIError:
        pass


async def jump_data() -> None:
    """Load the star map, jump freighter stats and isotope prices a jump freighter trip needs, when missing or due
    (static_data/jump_map.py, #427). Never fails a page: without them the trip stays a labelled estimate."""
    try:
        async with ESIClient() as esi:
            await jump_map.ensure(esi)
    except esi_errors.ESIError:
        pass


async def planning_context(profile_id: int, s: Optional[Settings] = None, persist_default: bool = True) -> dict:
    """Everything a plan needs. `s` = settings to plan with (default: the profile's saved ones)."""
    s = s or store.load_settings(profile_id)
    carrier.use_own(s.own_couriers)    # the couriers these settings price with (#428)
    chars = planning_characters(profile_id)
    outage = esi_errors.Outage()     # what couldn't be refreshed: pages show a banner, not an error
    pi, tpl = await load_static()
    area = await load_space(chars, s, outage=outage) if chars else None
    reconcile_space(profile_id, chars, area, s)
    if area and not s.selected_constellations:
        s.selected_constellations = space_mod.default_selection(space_mod.grouped(area, chars))
        if persist_default:
            saved = store.load_settings(profile_id)
            saved.selected_constellations = s.selected_constellations
            store.save_settings(profile_id, saved)
    systems = ({int(k): v for k, v in area["systems"].items()} if s.auto_area or s.home_system else
               space_mod.selected_systems(area, s.selected_constellations)) if area else {}
    market_access = destinations.access(chars)   # coalition markets: docking access per character (#272)
    books = destinations.without_denied(await market_data(pi, outage), market_access)
    books_at = prices.cached().get("at")   # read with the books (no await in between): the snapshot they belong to
    routes_at = carrier.routes_info().get("at")
    cal = calibrated_yield(chars, area) if s.auto_calibrate else None
    head_yield = cal or s.head_yield_per_hour
    # planet richness: your manual overrides win, then what your own extractors measured
    measured = rich.measured_richness({c["character_id"]: c["colonies"] for c in chars}, head_yield) \
        if s.auto_calibrate else {}
    manual = store.planet_overrides(profile_id)
    overrides = {**measured, **manual}
    hub = optimizer.resolve_hub(area, s, systems, overrides) if area and systems else None
    dropoff = hub["name"] if hub else ""
    local = selling.in_home(dropoff, area)
    await courier_quotes(dropoff)
    await courier_reach(dropoff, area)
    await hub_distance(dropoff, area)
    origin, origin_jumps = selling.courier_origin(dropoff, area, s)
    seller = skills_mod.best_seller(chars)
    sell_s = skills_mod.with_jump_pilot(skills_mod.apply(s, seller), chars)   # taxes of the seller, jump skills
    if sell_s.use_self_haul or origin != dropoff:
        await jump_data()   # also tells a low- or null-sec drop-off (a jump freighter's trip, #534) from high-sec
    solve_s = copy.deepcopy(sell_s)
    solve_s.hub_system = dropoff  # values below are computed for this drop-off
    solve_s.stage_jumps = stage_jumps(dropoff, origin, origin_jumps)   # the solve charges trips to the pickup
    solve_s.contract_legs = selling.contract_legs(sell_s, dropoff, origin)   # and per-contract couriers (#474)
    teamwork_auto = auto_teamwork(s, sum(1 for c in chars if setups.can_plan(c)))
    if teamwork_auto:
        solve_s.cross_character = True
    hist = prices.history_cached()
    # sell orders are only valued where recent trades show they sell (no history yet: instant-sale prices)
    sell_channels = selling.sell_channels(pi, sell_s, books, dropoff, local, origin, hist["markets"])
    values = selling.best_values(pi, sell_s, books, dropoff, channels=sell_channels)
    buy = selling.buy_costs(pi, sell_s, books, dropoff, local, origin)
    solve_s.keep = selling.keep_values(pi, sell_s, books, dropoff, local, origin, values)   # #509
    buy_cap = demand.buy_limits(pi, sell_s, books, hist["markets"], local, optimizer.capital_days(s)) if buy else {}
    return dict(profile_id=profile_id, s=sell_s, solve_s=solve_s, chars=chars, pi=pi, tpl=tpl, area=area,
                systems=systems, books=books, books_at=books_at, routes_at=routes_at,
                books_refreshing=market_refreshing(), history=hist["markets"],
                history_at=hist["at"], values=values, sell_channels=sell_channels, buy=buy, buy_cap=buy_cap, dropoff=dropoff, local=local, overrides=overrides,
                manual_overrides=manual, origin=origin, origin_jumps=origin_jumps, seller=seller,
                measured=measured, head_yield=head_yield, calibrated=cal, outage=outage, teamwork_auto=teamwork_auto,
                market_access=market_access)


def outage_banner(ctx: dict) -> Optional[dict]:
    """The ESI banner for a page built from `planning_context` (None: everything was fresh)."""
    outage = ctx.get("outage")
    if not outage:
        return None
    return outage.banner(c.get("synced_at") for c in ctx.get("chars") or [])


def _sell_side(ctx, res: dict) -> None:
    """Selling plan, channel table and market-demand check for a solved plan (in place)."""
    units = {x["type_id"]: x["units_per_day"] for x in res["sold"]}
    history = ctx.get("history")
    inbound = {src["channel"].split("_", 1)[0] for row in res.get("bought") or [] for src in row.get("sources") or []
               if (src.get("channel") or "").endswith("_self") and src.get("units_per_day")}
    res["selling"] = selling.sell_plan(ctx["pi"], ctx["s"], ctx["books"], ctx["dropoff"], units,
                                       local=ctx["local"], origin=ctx["origin"],
                                       origin_jumps=ctx["origin_jumps"], history=history,
                                       market_access=ctx.get("market_access"), inbound_hubs=inbound)
    res["channels"] = selling.compare_table(ctx["pi"], ctx["s"], ctx["books"], ctx["dropoff"],
                                            list(units), ctx["local"], ctx["origin"], history, units,
                                            selling.contract_paid_legs(res["selling"]))
    available = {k for row in res["channels"] for k in row["channels"]}
    res["channel_labels"] = {k: selling.label(k, ctx["dropoff"]) for k in selling.PLANNER_CHANNELS if k in available}
    res["channel_labels"].update({k: selling.label(k, ctx["dropoff"])
                                  for k in sorted(available - set(selling.PLANNER_CHANNELS))})
    res["selling_coverage"] = selling.coverage(ctx["dropoff"], ctx["area"], ctx["s"], res)
    res["home_sale_unverified"] = selling.home_sale_unverified(res)
    res["self_haul"] = any(b["channel"].endswith("_self") for b in res["selling"]["batches"])
    res["demand"] = demand.assess(ctx["pi"], ctx["s"], ctx["books"], history or {},
                                  res["selling"], res["channels"], units,
                                  ctx.get("books_at"), ctx.get("history_at"))
    res["demand"]["books_refreshing"] = bool(ctx.get("books_refreshing"))   # newer prices on their way
    demand.sell_order_days(res["selling"], res["demand"])
    unpaid = {(item, b["channel"]) for b in res["selling"]["batches"] if b.get("unpaid") for item in b["items"]}
    for row in res["demand"].get("rows") or []:   # #473: the demand table says "no courier pays", not "held"
        if (row.get("item"), row.get("channel")) in unpaid:
            row["unpaid"] = True


def _buy_side(ctx, res: dict) -> None:
    """Where each bought input comes from and how much to buy per restock round (in place)."""
    s = ctx["s"]
    rnd = selling.restock_round(res, s.cycle_days)
    cycle = rnd["days"]
    for r in res.get("bought") or []:
        for src in r.get("sources") or []:
            src["label"] = selling.BUY_LABELS.get(src["channel"], src["channel"])
            channel = src["channel"]
            if selling.at_hub(channel, ctx.get("dropoff")):   # bought where you are: no courier (#512)
                src["label"] = src["label"].split(",")[0]
            elif (ctx.get("origin") and ctx["origin"] != ctx.get("dropoff") and channel.startswith(("jita", "amarr"))
                    and not channel.endswith("_self")):
                # the courier delivers to the pickup: you collect it there on your staging trip
                src["label"] = src["label"].replace(
                    "courier to your drop-off", f"courier to {ctx['origin']}, carry it "
                    f"{notices.plural(ctx['origin_jumps'], 'jump')} home")
            market = "home" if channel.startswith("local") else channel.split("_", 1)[0]
            side = "buy" if "_order" in channel else "sell"
            goods = (ctx["books"].get(r["type_id"]) or {}).get(f"{market}_{side}")
            if goods:
                broker = 1 + selling.broker_pct(s, market) / 100 if "_order" in channel else 1
                src["goods_isk_per_unit"] = min(src["isk_per_unit"], round(goods * broker, 2))
        r["where"] = "; ".join(src["label"] for src in r.get("sources") or [])
        r["per_restock"] = round(r["units_per_day"] * cycle)
    res["buying"] = {"enabled": bool(s.buy_inputs), "budget_isk": float(s.input_budget_isk or 0),
                     "capital_days": optimizer.capital_days(s), "restock_days": cycle, "round": rnd,
                     "share": demand.BUY_INPUT_SHARE}


REPLAN_PASSES = 2   # extra solves at most around thin markets; each one checks the mix the previous one chose
# Another solve only when counting the mix's products at what they really fetch costs at least this share of its
# ISK/day. A smaller cut is just counted: no other mix can earn more than the cut over this one (each product is
# only ever valued lower), so another 10-25 s solve could win back less than this share of the plan.
REPLAN_MATERIAL = 0.05


def _overcounted(res: dict, used: Dict[int, float]) -> Dict[int, float]:
    """Products this plan counts above what the demand check says its batches really fetch in the shipping cycle:
    net ISK per unit, for those whose batch fetches noticeably less than `used` (the values it was solved with)."""
    return demand.realistic_values(res["demand"], used)


def _counted_cut(x: dict, real: float) -> float:
    """ISK/day a sold row (`res["sold"]`) counts above `real` net per unit: what the row itself counts per unit,
    not the value it was solved with, so a row counted lower than that (a split value) is never cut twice."""
    units = float(x.get("units_per_day") or 0)
    return max(0.0, float(x.get("isk_per_day") or 0) - units * real) if units > 0 else 0.0


def colonies_cut(colonies: List[dict], item: str, cut: float) -> None:
    """Take `cut` ISK/day off the colonies that make `item`, pro rata to their output (in place), so the colony rows
    (`net_per_day`, `value_per_day`) still add up to the headline once a product counts lower (#407)."""
    makers = [(c, float((c.get("out_per_day") or {}).get(item) or 0)) for c in colonies]
    makers = [(c, q) for c, q in makers if q > 0]
    total = sum(q for _, q in makers)
    if cut <= 0 or total <= 0:
        return
    for c, q in makers:
        share = cut * q / total
        for key in ("net_per_day", "value_per_day"):
            if key in c:
                c[key] = round(c[key] - share)


def character_values(res: dict) -> None:
    """Each character's `value_per_day` again from its colonies (in place), as the optimiser sums it: after
    `colonies_cut`, a character card shows what its colony rows add up to."""
    by_char: Dict[int, float] = {}
    for c in res.get("colonies") or []:
        by_char[c.get("character_id")] = by_char.get(c.get("character_id"), 0) + (c.get("value_per_day") or 0)
    for ch in res.get("characters") or []:
        if "value_per_day" in ch:
            ch["value_per_day"] = round(by_char.get(ch.get("character_id"), 0))


def _honest_isk(res: dict, used: Dict[int, float]) -> float:
    """The plan's ISK/day with every product counted at no more than its batches really fetch (`_overcounted`)."""
    over = _overcounted(res, used)
    return float(res["totals"]["isk_per_day"]) - sum(
        _counted_cut(x, over[x["type_id"]]) for x in res["sold"] if x["type_id"] in over)


def capped_channels(channels: Optional[Dict[int, Dict[str, float]]], values: Dict[int, float],
                    base: Dict[int, float]) -> Optional[Dict[int, Dict[str, float]]]:
    """selling.sell_channels for a re-plan (#485): the solve weighs a product sold on your own trip by its channel
    values, not by `values`, so a product the demand check valued down gets no channel above that value either.
    `base` = the quoted values (each product's best channel); unchanged when `values` is `base`."""
    if not channels or values is base:
        return channels
    return {t: {c: min(v, values[t]) for c, v in ch.items()} if values.get(t, math.inf) < base.get(t, math.inf)
            else ch for t, ch in channels.items()}


def demand_replan(pi, solve_with, res: dict, base: Dict[int, float]) -> dict:
    """Plan around thin markets: while the chosen mix sells a product above what the demand check says its batch
    fetches by a material amount (REPLAN_MATERIAL), solve again with every product flagged so far valued at that (at
    most REPLAN_PASSES more solves, so a product a re-plan adds is checked too). Keeps the plan that earns most counted that way, and counts it that way:
    its headline (`totals`, `sold`) and batches never count a product above what sells in the cycle, also when the
    passes run out. Says which products were priced lower or left out in `demand` and a "replan" note.
    `solve_with(values, caps)` = a full solve with its sell side, `caps` = demand.volume_caps; `res` = the solve at `base`."""
    tried, used, marks, caps = [(res, base)], base, {}, {}
    for _ in range(REPLAN_PASSES):
        over = _overcounted(tried[-1][0], used)
        isk = float(tried[-1][0]["totals"]["isk_per_day"])
        if not over or isk - _honest_isk(tried[-1][0], used) < REPLAN_MATERIAL * max(1.0, abs(isk)):
            break
        # #515: more than buyers take a day is a cap on the product (`demand.volume_caps`), not a lower value for
        # every unit: the next solve keeps what sells within it at its price
        checked = tried[-1][0]["demand"]
        new_caps = demand.volume_caps(checked)
        caps = {**caps, **{t: c for t, c in new_caps.items() if t not in caps or c[0] < caps[t][0]}}
        lower = demand.realistic_values(checked, used, capped=True)
        marks = {**marks, **{t: min(v, marks.get(t, v)) for t, v in lower.items()}}
        used = {**base, **marks}
        again = solve_with(used, caps)
        if "error" in again:
            break
        tried.append((again, used))
    first = _honest_isk(res, base)
    best = max(range(len(tried)), key=lambda i: _honest_isk(*tried[i]))
    if _honest_isk(*tried[best]) - first <= max(1.0, REPLAN_MIN_GAIN * abs(first)):   # not just rounding
        best = 0
    kept, used = tried[best]
    # a batch no courier pays for (#476) comes off the headline in its own step, with its own note
    unpaid = {r["type_id"] for r in kept["demand"]["rows"] if r.get("unpaid")}
    over = _overcounted(kept, used)
    # a product valued down on an earlier, different batch counts at what this plan's own batch fetches, even
    # a little less (under REPLAN_MIN_DROP): its value comes from the batch the pilot ships
    over.update({t: v for t, v in demand.realistic_values(kept["demand"], used, min_drop=0.0).items() if t in marks})
    over = {t: v for t, v in over.items() if t not in unpaid}
    if not over and best == 0:
        return kept
    # what each product counts at: the values it was solved with, lowered where its batch fetches less still
    counted = {**{t: v for t, v in used.items() if v < base.get(t, v)}, **over}
    sold = {x["type_id"] for x in kept["sold"]}
    earlier = {x["type_id"] for plan, _ in tried[:best] for x in plan["sold"]}
    shown = {t: v for t, v in counted.items()
             if t not in unpaid and (t in sold or (t in marks and t in earlier))}   # unpaid: the batch says why
    if over:
        totals = kept["totals"]
        for x in kept["sold"]:
            if x["type_id"] in over:
                cut = _counted_cut(x, over[x["type_id"]])
                x["isk_per_day"] = round(x["isk_per_day"] - cut)
                totals["isk_per_day"] = round(totals["isk_per_day"] - cut)
                colonies_cut(kept.get("colonies") or [], x["item"], cut)
        totals["isk_per_week"] = round(totals["isk_per_day"] * 7)
        character_values(kept)
    kept["solve_seconds"] = round(sum(plan["solve_seconds"] for plan, _ in tried), 2)
    rows = [r for plan, _ in tried for r in plan["demand"]["rows"]]   # each product's latest reason wins
    _describe_replan(pi, {"demand": {"rows": rows}}, kept, base, shown)
    count_realistic(kept["selling"], kept["channels"], counted)
    if kept["demand"]["replanned"] or kept["demand"]["dropped"]:
        kept["warnings"].append(notices.note("replan", replan_summary(kept["demand"]), level="info"))
    return kept


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


# A product the re-solve leaves out while buyers still pay at least this share of its quote: the plan dropped it
# because it no longer pays at that price (mining or buying its inputs earns more), not because nobody buys it.
REPRICED_OUT_SHARE = 0.5
REPRICED_OUT_REASON = "no longer pays at what buyers really pay"


def _describe_replan(pi, first: dict, again: dict, base: Dict[int, float], real: Dict[int, float]) -> None:
    """What the re-plan around thin markets changed, in `again["demand"]`: products it still sells at
    a lower value (`replanned`) and products it no longer sells (`dropped`), each with a plain reason
    from the first plan's demand check. A product left out although its buyers still pay most of its quote
    (REPRICED_OUT_SHARE) says it no longer pays at that price instead (REPRICED_OUT_REASON)."""
    kept = {x["type_id"] for x in again["sold"]}
    why = {r["type_id"]: r.get("reason") or "" for r in first["demand"]["rows"] if r.get("reason")}
    order = sorted(real, key=pi.name)
    again["demand"]["replanned"] = [
        {"type_id": t, "item": pi.name(t), "quoted": round(base.get(t, 0.0), 2), "realistic": round(real[t], 2),
         "reason": why.get(t, "")} for t in order if t in kept]
    again["demand"]["dropped"] = [
        {"type_id": t, "item": pi.name(t),
         "reason": REPRICED_OUT_REASON if real[t] >= REPRICED_OUT_SHARE * base.get(t, 0.0) > 0 else why.get(t, "")}
        for t in order if t not in kept]


def count_realistic(sp: dict, channels: List[dict], real: Dict[int, float]) -> None:
    """Value the sell plan's batches like the re-plan did: products the demand check re-valued count at
    what their batch really fetches, not the quoted price (in place). `channels` = compare_table rows,
    `real` = net ISK per unit."""
    if not sp or not real:
        return
    by_name = {r["item"]: r for r in channels}
    total = 0.0
    for b in sp.get("batches", []):
        cut = 0.0
        for item, qty in b["items"].items():
            r = by_name.get(item)
            if r and r["type_id"] in real:
                cut += qty * max(0.0, (r["channels"].get(b["channel"]) or 0.0) - real[r["type_id"]])
        if cut > 0:
            b["quoted_net"] = b["net"]
            b["net"] = round(b["net"] - cut)
        if not b.get("hold"):
            total += b["net"]
    sp["net_per_cycle"] = round(total)
    sp["net_per_day"] = round(total / max(1.0, float(sp.get("every_days") or 1.0)))


REPLAN_SLIGHT_CUT = 0.10   # a product re-valued less than 10% below its quoted price is priced "a bit lower"
SLOW_SELL_REASON = "sell orders would take longer than your shipping cycle"   # demand.assess's reason


def _replan_why(reason: str, cycle_days: float, n: int) -> str:
    """A demand-check reason as the clause after the colon; the slow sell-order one in the pilot's terms."""
    if reason == SLOW_SELL_REASON:
        days = f"{cycle_days:g}-day " if cycle_days else ""
        return f"at full price {'it' if n == 1 else 'they'} wouldn't sell within your {days}shipping cycle"
    if reason == REPRICED_OUT_REASON:
        return f"{'it no longer pays' if n == 1 else 'they no longer pay'} at what buyers really pay"
    return reason


def replan_summary(d: dict) -> str:
    """One plain line about the re-plan around thin markets: which products changed and why, with no figures.
    The mix the solver tried first is never shown, so the line doesn't compare against it (#467): the headline
    is the kept plan's own figure, and the per-product values are under Market demand."""
    adjusted, dropped = d.get("replanned") or [], d.get("dropped") or []
    changes = []
    if dropped:
        changes.append(f"left out {notices.names([r['item'] for r in dropped])}")
    if adjusted:
        slight = all(r["realistic"] >= r["quoted"] * (1 - REPLAN_SLIGHT_CUT) for r in adjusted)
        changes.append(f"priced {notices.names([r['item'] for r in adjusted])} {'a bit lower' if slight else 'lower'}")
    rows = dropped + adjusted
    cycle = float(d.get("cycle_days") or 0)
    reasons = {r.get("reason") or "" for r in rows}
    line = f"We {' and '.join(changes)}"
    if len(reasons) == 1 and "" not in reasons:
        line += f": {_replan_why(next(iter(reasons)), cycle, len(rows))}"
    elif reasons - {""}:   # different reasons: each product with its own
        line += " (" + "; ".join(f"{r['item']}: {_replan_why(r['reason'], cycle, 1)}"
                                 for r in rows if r.get("reason")) + ")"
    return f"{line}. Details under Market demand."


def richness_sources(colonies: List[dict], manual: dict, measured: dict) -> None:
    """Where each planned planet's richness comes from, for the plan rows' "Scanned in game" control:
    "scan" (the pilot's own override wins), "extractors" (measured) or "estimate" (from security)."""
    for c in colonies:
        pid = c.get("planet_id")
        c["richness_source"] = "scan" if pid in manual else "extractors" if pid in measured else "estimate"


def sell_order_fallback_note(rows: List[dict]) -> dict:
    """Products a sell order would pay best for, valued at the instant-sale price instead because nothing
    shows that the listing sells (selling.sell_order_gap)."""
    reasons = sorted({r["reason"] for r in rows})
    names = notices.names([r["item"] for r in rows])
    return notices.note(
        "sell_order_fallback", f"{names} {'is' if len(rows) == 1 else 'are'} valued at the instant-sale price, "
        f"not a sell order: {'; '.join(reasons)}, so there's no basis yet to say a listing sells. "
        "Refresh prices, or check back once the trade history has loaded.", steps=("sell",), level="info")


def isotopes_off(res: dict, trip: dict) -> None:
    """A jump freighter's isotopes are cash, like a courier fee (#448): they come off the plan's ISK/day
    (`totals.fuel_isk_per_day`). The trips that sell products already paid theirs in their batches
    (`selling.batches[].fuel_isk`, so `selling.net_per_day` is after them); a trip only for bought inputs, or the
    extra loads inputs need, pay the rest (`selling.fuel_apart_per_day`). Trip time stays out of the ISK."""
    fuel_day = float(trip.get("fuel_isk_per_day") or 0) if trip.get("fuel_charged") and trip.get("fuel_priced") else 0.0
    if fuel_day <= 0:
        return
    totals, sp = res["totals"], res.get("selling") or {}
    totals["fuel_isk_per_day"] = round(fuel_day)
    totals["isk_per_day"] = round(totals["isk_per_day"] - fuel_day)
    totals["isk_per_week"] = round(totals["isk_per_day"] * 7)
    in_batches = sum(b.get("fuel_isk") or 0 for b in sp.get("batches") or [] if not b.get("hold"))
    days = max(1.0, float(sp.get("every_days") or trip.get("every_days") or 7))
    sp["fuel_apart_per_day"] = max(0, round(fuel_day - in_batches / days))


def held_contracts_off(res: dict) -> None:
    """A held batch ships with later ones (`selling.batches[].ships_every`, #546), so its per-contract courier is paid
    once per shipment, not every batch: the headline's courier contracts (`totals.contract_out_isk_per_day`, one a
    batch from the solve) come down to what it really pays per batch (`contract_per_batch`). Only on a leg where no
    batch ships every time, and at most one held batch's saving per leg."""
    sp, totals = res.get("selling") or {}, res.get("totals") or {}
    batches = [b for b in sp.get("batches") or [] if (b.get("contract") or {}).get("type") == "Courier"]
    shipping = {b["contract"].get("to") for b in batches if not b.get("hold")}
    by_leg: Dict[str, float] = {}
    for b in batches:
        to = b["contract"].get("to")
        if b.get("hold") and not b.get("unpaid") and "contract_per_batch" in b and to not in shipping:
            by_leg[to] = max(by_leg.get(to, 0.0), float(b["contract"].get("reward") or 0) - b["contract_per_batch"])
    days = max(1.0, float(sp.get("every_days") or 1.0))
    saving = min(sum(by_leg.values()) / days, float(totals.get("contract_out_isk_per_day") or 0))
    if saving <= 0:
        return
    totals["contract_out_isk_per_day"] = round(totals["contract_out_isk_per_day"] - saving)
    totals["isk_per_day"] = round(totals["isk_per_day"] + saving)
    totals["isk_per_week"] = round(totals["isk_per_day"] * 7)


def unpaid_off(res: dict) -> None:
    """Products in a batch no courier pays to ship (`selling.batches[].unpaid`) earn nothing: their value comes off
    the plan's ISK/day (`totals.unpaid_isk_per_day`), so the headline only counts income a shipment pays out."""
    sp = res.get("selling") or {}
    items = {item for b in sp.get("batches") or [] if b.get("unpaid") for item in b.get("items") or {}}
    unpaid = sum(x.get("isk_per_day") or 0 for x in res.get("sold") or [] if x.get("item") in items)
    if unpaid <= 0:
        return
    totals = res["totals"]
    totals["unpaid_isk_per_day"] = round(unpaid)
    totals["isk_per_day"] = round(totals["isk_per_day"] - unpaid)
    totals["isk_per_week"] = round(totals["isk_per_day"] * 7)
    res["warnings"].append(notices.note(
        "courier_unpaid", f"No courier pays to ship {notices.names(sorted(items))} from "
        f"{sp.get('origin') or sp.get('dropoff')}, so the plan's ISK/day leaves its {fmt.isk(unpaid)} ISK/day out. "
        f"Why: under How you get paid.", steps=("sell", "batch")))


def income_check(res: dict) -> Optional[dict]:
    """How the plan's ISK/day (`totals.isk_per_day`, the headline) and what its batches pay out per day
    (`selling.net_per_day`, the Selling and Batches cards) add up, so the result can show both:
    paid = plan + customs + inputs + fuel - held - kept + other. The plan figure is after customs, bought inputs and
    the isotopes of trips that only bring inputs (#448),
    which you pay apart from the batches; batches held back count in the plan but pay out with a later
    batch; `other` is courier minimum fees, the channel each batch really uses and rounding.
    None without a selling plan."""
    sp, totals = res.get("selling") or {}, res.get("totals") or {}
    if sp.get("net_per_day") is None or totals.get("isk_per_day") is None:
        return None
    held_items = {item for b in sp.get("batches") or [] if b.get("hold") and not b.get("unpaid")
                  for item in b.get("items") or {}}
    held = sum(x.get("isk_per_day") or 0 for x in res.get("sold") or [] if x.get("item") in held_items)
    out = {"paid": round(sp["net_per_day"]), "plan": round(totals["isk_per_day"]),
           "customs": round(sum(c.get("tax_per_day") or 0 for c in res.get("colonies") or [])),
           "inputs": round(totals.get("buy_isk_per_day") or 0), "held": round(held),
           "fuel": round(sp.get("fuel_apart_per_day") or 0),   # isotopes for input-only trips (#448)
           "unpaid": round(totals.get("unpaid_isk_per_day") or 0),   # no courier pays: already off the plan
           "contracts_in": round(totals.get("contract_in_isk_per_day") or 0)}   # #474: input couriers per contract
    if totals.get("kept_isk_per_day"):   # #509: products you use yourself count in the plan, never paid by a batch
        out["kept"] = round(totals["kept_isk_per_day"])
    out["other"] = out["paid"] - (out["plan"] + out["customs"] + out["inputs"] + out["fuel"] + out["contracts_in"]
                                  - out["held"] - out.get("kept", 0))
    return out


def _area_context(ctx, candidate):
    """Reuse loaded data, pricing the inputs and outputs at this candidate's own drop-off."""
    out = dict(ctx)
    s = copy.deepcopy(ctx["s"])
    s.auto_area = False
    s.hub_system = candidate["hub"]["name"]
    s.selected_constellations = sorted({row["constellation_id"] for row in candidate["systems"].values()})
    out.update(s=s, systems=candidate["systems"], dropoff=s.hub_system)
    out["solve_s"] = copy.deepcopy(ctx["solve_s"])
    out["solve_s"].auto_area = False
    out["solve_s"].hub_system = s.hub_system
    out["solve_s"].solver_time_limit = min(optimizer.SOLVER_SAFETY_SECONDS, s.solver_time_limit)
    out["local"] = selling.in_home(s.hub_system, ctx["area"])
    out["origin"], out["origin_jumps"] = selling.courier_origin(s.hub_system, ctx["area"], s)
    _price_from(out, out["origin"], out["origin_jumps"])
    out["buy_cap"] = demand.buy_limits(ctx["pi"], s, ctx["books"], ctx["history"], out["local"],
                                       optimizer.capital_days(s)) if out["buy"] else {}
    return out


def courier_batch(res: dict) -> Tuple[float, float]:
    """(m³, collateral at the Jita buy price) of the batch a plan ships by courier: its courier batches that ship
    (not held, not unpaid). (0, 0) when nothing goes by courier."""
    batches = [b for b in (res.get("selling") or {}).get("batches") or []
               if selling.courier_channel(b.get("channel") or "") and not b.get("hold") and not b.get("unpaid")]
    return (sum(float(b.get("m3") or 0) for b in batches), sum(float(b.get("jita_value") or 0) for b in batches))


def stage_jumps(dropoff: str, origin: Optional[str], jumps: int) -> int:
    """Gate jumps to the courier pickup the solve charges round trips for (#475): 0 when couriers start here."""
    return int(jumps or 0) if origin and origin != dropoff else 0


def _price_from(ctx: dict, origin: Optional[str], jumps: int) -> None:
    """Value products and bought inputs with couriers starting at `origin` (`jumps` from the drop-off), in place."""
    s = ctx["s"]
    ctx["origin"], ctx["origin_jumps"] = origin, jumps
    ctx["sell_channels"] = selling.sell_channels(ctx["pi"], s, ctx["books"], ctx["dropoff"], ctx["local"],
                                                 origin, ctx["history"])
    ctx["values"] = selling.best_values(ctx["pi"], s, ctx["books"], ctx["dropoff"], channels=ctx["sell_channels"])
    ctx["buy"] = selling.buy_costs(ctx["pi"], s, ctx["books"], ctx["dropoff"], ctx["local"], origin)
    ctx["solve_s"] = copy.deepcopy(ctx["solve_s"])
    ctx["solve_s"].stage_jumps = stage_jumps(ctx["dropoff"], origin, jumps)
    ctx["solve_s"].contract_legs = selling.contract_legs(s, ctx["dropoff"], origin)
    ctx["solve_s"].keep = selling.keep_values(ctx["pi"], s, ctx["books"], ctx["dropoff"], ctx["local"], origin,
                                              ctx["values"])   # #509


def _courier_costs(ctx: dict, res: dict, origin: str, jumps: int) -> float:
    """ISK per batch to ship this plan's courier cargo with couriers starting at `origin`: its batches out and its
    couriered inputs back, plus the round trips to `origin` when it isn't the drop-off (#475). inf when a leg has
    no courier from there."""
    s, sp = ctx["s"], res.get("selling") or {}
    days = max(1.0, float(s.ship_every_days))
    total = 0.0
    for b in sp.get("batches") or []:
        c = b.get("contract") or {}
        if b.get("hold") or c.get("type") != "Courier":
            continue
        m3, coll = float(b.get("m3") or 0), float(c.get("collateral") or 0)
        r = carrier.route(origin, c["to"], None, m3, coll)     # the courier cheapest for this batch (#546)
        if not r:
            return math.inf
        total += carrier.shipment_fee(r, m3, coll)
    legs = defaultdict(lambda: [0.0, 0.0])
    for row in res.get("bought") or []:
        per_unit = float(row.get("m3_per_week") or 0) / 7 / max(1e-9, float(row.get("units_per_day") or 0))
        for src in row.get("sources") or []:
            ch = src.get("channel") or ""
            if ch.split("_", 1)[0] in ("jita", "amarr") and not ch.endswith("_self"):
                units = float(src.get("units_per_day") or 0) * days
                legs[ch.split("_", 1)[0]][0] += units * per_unit
                legs[ch.split("_", 1)[0]][1] += units * float(src.get("goods_isk_per_unit") or src.get("isk_per_unit") or 0)
    for hub, (m3, value) in legs.items():
        r = carrier.route(carrier.JITA if hub == "jita" else carrier.AMARR, origin, None, m3, value)
        if not r:
            return math.inf
        total += carrier.shipment_fee(r, m3, value)
    if origin != ctx["dropoff"]:
        trips = haul.stage({**res, "selling": {**sp, "origin": origin, "origin_jumps": jumps}}, s)
        total += (trips["trips"] if trips else 0) * haul.stage_trip_isk(s, jumps)
    return total


def _run_plan(ctx) -> dict:
    """`_plan_at` with couriers from where the planning context starts them, never a plan that loses ISK
    (`_never_negative`). When couriers start at a pickup a few jumps away and a courier also picks up at the drop-off
    itself (#429), the pickup path has to pay for its round trips (#475): if this plan's own cargo would cost less
    shipped from the drop-off, the plan is solved again from there and the one that earns more after the trips' time
    is kept.

    When nothing pays (#545), it tries what the answers allow before saying so: each courier market alone
    (`_paying_plan`), then the guided Batches step's biggest batch when a smaller one can't pay for a courier contract
    (`_mark_bigger_batch`). Both only run for a plan that doesn't pay, so a plan that works costs no extra solve."""
    res = _paying_plan(ctx)
    tried_big = False
    if _no_pay(res) and _bigger_batch_may_pay(ctx):
        tried_big = True
        big = _paying_plan(_variant(ctx, ship_every_days=BIG_BATCH_DAYS))
        if not _no_pay(big):
            res = _mark_bigger_batch(ctx, big)
    return _zero_values_cause(ctx, _never_negative(ctx, res, tried_big=tried_big))


def _no_pay(res: dict) -> bool:
    """A result the answers may still have a paying plan for: no colonies, a losing headline, or a search that ended
    without a whole plan. Other errors (no characters, no area, a home that can't be found) don't change with markets
    or batches."""
    if "error" in res:
        return res["error"] == optimizer.NO_WHOLE_PLAN or str(res["error"]).startswith("Solver:")
    return not res.get("colonies") or float((res.get("totals") or {}).get("isk_per_day") or 0) <= 0


def _variant(ctx: dict, **answers) -> dict:
    """The planning context with these answers changed, in the pilot's settings and the solve's, priced again."""
    out = dict(ctx)
    out["s"], out["solve_s"] = copy.deepcopy(ctx["s"]), copy.deepcopy(ctx["solve_s"])
    for k, v in answers.items():
        setattr(out["s"], k, v)
        setattr(out["solve_s"], k, v)
    _price_from(out, ctx.get("origin"), ctx.get("origin_jumps") or 0)
    out["buy_cap"] = demand.buy_limits(ctx["pi"], out["s"], ctx["books"], ctx["history"], ctx["local"],
                                       optimizer.capital_days(out["s"])) if out["buy"] else {}
    return out


def _courier_markets(s: Settings) -> List[str]:
    """The trade hubs a plan may courier to on its own (each with coalition markets off), when the answers courier
    to more than one market: Jita and Amarr, or one of them and coalition markets. Empty otherwise."""
    if s.use_self_haul:
        return []
    hubs = [k for k in selling.HUB_SYSTEMS if getattr(s, f"use_{k}")]
    return hubs if len(hubs) + int(_coalition_used(s)) > 1 else []


def _coalition_used(s: Settings) -> bool:
    return selling.coalition_on(s) and len(selling.courier_dests()) > len(selling.HUB_SYSTEMS)


def _paying_plan(ctx) -> dict:
    """`_plan_from_best_origin`, and when that doesn't pay with several courier markets on, the plan with each market
    alone (#545): a superset of markets never plans worse than one of them. Each courier market priced per contract
    adds a whole number of contracts to the search, and with two the search can stop on an empty plan although one
    market alone pays (Perimeter, a jump from Jita: Jita alone 44M a week, Jita and Amarr nothing). A market-alone
    plan is one the answers allow; it says which market it ships to (`market_alone`)."""
    res = _plan_from_best_origin(ctx)
    markets = _courier_markets(ctx["s"]) if _no_pay(res) else []
    for key in markets:
        alone = {f"use_{k}": k == key for k in selling.HUB_SYSTEMS}
        other = _plan_from_best_origin(_variant(ctx, use_coalition=False, **alone))
        if _no_pay(other) or (not _no_pay(res) and areas.utility(other, ctx["s"]) <= areas.utility(res, ctx["s"])):
            continue
        res = _mark_market_alone(other, key, markets, _coalition_used(ctx["s"]))
    return res


def _mark_market_alone(res: dict, key: str, markets: List[str], coalition: bool) -> dict:
    hub = selling.HUB_SYSTEMS[key]
    others = notices.names([selling.HUB_SYSTEMS[k] for k in markets if k != key] +
                           (["coalition markets"] if coalition else []))
    res.setdefault("warnings", []).append(notices.note(
        "market_alone", f"This plan ships only to {hub}: with {others} on as well, the planner found no plan that "
        f"pays, and {hub} alone does. Your answers are unchanged.", steps=("sell",), level="info"))
    return res


def _bigger_batch_may_pay(ctx) -> bool:
    """Whether a bigger batch could make a courier pay: the pilot couriers, a courier picks up within reach and the
    batch is smaller than the Batches step's biggest. A flat price per contract or a minimum fee is spread over the
    batch, so one character's weekly batch often can't pay what a 4-weekly one does."""
    s = ctx["s"]
    origin = ctx.get("origin") or ctx.get("dropoff")
    return (not s.use_self_haul and bool(origin) and int(s.ship_every_days) < BIG_BATCH_DAYS
            and any(carrier.route(origin, hub) for hub in (carrier.JITA, carrier.AMARR)))


def _mark_bigger_batch(ctx, res: dict) -> dict:
    """A plan made with a batch every BIG_BATCH_DAYS for answers that ship more often (#545): it says so, and the
    pilot's Batches answer is unchanged until they change it."""
    asked = int(ctx["s"].ship_every_days)
    origin = (res.get("selling") or {}).get("origin") or ctx.get("origin") or ctx["dropoff"]
    text = (f"This plan ships a batch every {BIG_BATCH_DAYS} days: a batch every {notices.plural(asked, 'day')} doesn't "
            f"pay for a courier contract from {origin}, so nothing would pay. Your Batches answer is still every "
            f"{notices.plural(asked, 'day')}: change it to follow this plan.")
    res["batch_assumed"] = {"asked_days": asked, "planned_days": BIG_BATCH_DAYS}
    res.setdefault("warnings", []).insert(0, notices.note("batch_assumed", text, steps=("batch",), level="warn"))
    return res


def _zero_values_cause(ctx, res: dict) -> dict:
    """The solve notes "no prices" when every product is worth 0 ISK. With order books loaded that means none of
    the pilot's ways to sell reaches a market from the drop-off (#495), so say that instead."""
    if not ctx.get("books") or "error" in res:
        return res
    ws = res.get("warnings") or []
    if not any(isinstance(w, dict) and w.get("code") == "no_prices" for w in ws):
        return res
    text = (f"None of your ways to sell reaches a market from {ctx['dropoff']}, so every product counts at 0 ISK. "
            "Pick another way to sell, or a home nearer a courier pickup.")
    res["warnings"] = [notices.note("no_channel", text, steps=["sell"]) if isinstance(w, dict)
                       and w.get("code") == "no_prices" else w for w in ws]
    return res


def _plan_from_best_origin(ctx) -> dict:
    res = _plan_at(ctx)
    dropoff, origin = ctx["dropoff"], ctx.get("origin")
    if ("error" in res or not origin or origin == dropoff or ctx["s"].use_self_haul
            or not carrier.quoted_from(dropoff)):
        return res
    if _courier_costs(ctx, res, dropoff, 0) >= _courier_costs(ctx, res, origin, ctx["origin_jumps"]):
        return res
    home = dict(ctx)
    _price_from(home, dropoff, 0)
    again = _plan_at(home)
    if "error" in again:
        return res

    def after_trips(r: dict) -> float:
        return float(r["totals"]["isk_per_day"]) - float((r.get("stage_trip") or {}).get("isk_per_day") or 0)
    return again if after_trips(again) > after_trips(res) else res


BIG_BATCH_DAYS = 28   # the guided Batches step's biggest answer (every 4 weeks)


def _never_negative(ctx, res: dict, tried_big: bool = False) -> dict:
    """A plan whose headline loses ISK is never the result (#474): it says plainly that nothing pays with the
    couriers available from the drop-off, and what would help. So does an empty plan when the only couriers are
    priced per contract (a jump freighter's flat price no batch of this plan pays for). `tried_big`: a batch every
    BIG_BATCH_DAYS didn't pay either (`_run_plan`), so it isn't suggested."""
    if "error" in res:
        return res
    dropoff = ctx["dropoff"]
    origin = (res.get("selling") or {}).get("origin") or ctx.get("origin") or dropoff   # the kept plan's origin
    here = [r for r in (carrier.route(origin, hub) for hub in (carrier.JITA, carrier.AMARR)) if r]
    cheapest = min(here, key=lambda r: carrier.shipment_fee(r, carrier.REFERENCE_M3, carrier.REFERENCE_COLLATERAL),
                   default=None)
    losing = bool(res.get("colonies")) and float((res.get("totals") or {}).get("isk_per_day") or 0) < 0
    empty_by_contract = (not res.get("colonies") and not ctx["s"].use_self_haul and cheapest is not None
                         and carrier.per_contract(cheapest))
    if not (losing or empty_by_contract):
        return res
    if cheapest and carrier.per_contract(cheapest):
        who = carrier.route_provider(cheapest).name if carrier.route_provider(cheapest) else "The courier"
        fee = carrier.shipment_fee(cheapest, carrier.REFERENCE_M3, carrier.REFERENCE_COLLATERAL)
        batch = f"a batch every {BIG_BATCH_DAYS} days" if tried_big else "a batch of this plan"
        why = (f"{who} charges about {fmt.isk(fee)} a contract from {origin}, more than {batch} earns, "
               "and no cheaper courier picks up within reach")
    else:
        why = f"no courier from {origin} pays for what this plan would ship"
    lead = f"Nothing pays from {dropoff} with the couriers available: {why}."
    help_ = [{"text": "a home or drop-off nearer a courier pickup", "step": "home"},
             {"text": "your own courier rates", "link": "own_couriers"},
             {"text": "hauling it yourself", "step": "sell"}]
    if cheapest and carrier.per_contract(cheapest) and int(ctx["s"].ship_every_days) < BIG_BATCH_DAYS and not tried_big:
        # a flat price per contract is spread over a bigger batch: one character's weekly batch often can't pay it
        help_.insert(0, {"text": "a bigger batch less often", "step": "batch"})
    listed = [h["text"] for h in help_]
    # Only this message and what would help: the solve's notes (unused slots, a re-plan around thin markets) give
    # the wrong reason here and point at sections a result without a plan doesn't show.
    return {"error": f"{lead} What would help: {', '.join(listed[:-1])}, or {listed[-1]}.",
            "error_lead": lead, "error_help": help_, "error_steps": ["sell", "home", "area"], "warnings": [],
            "selling_coverage": res.get("selling_coverage")}


async def comparison_context(profile_id, settings):
    """Optional sensitivity/goal comparisons stay inside the area the main plan chose."""
    ctx = await planning_context(profile_id, settings, persist_default=False)
    if settings.home_system or not settings.auto_area:
        return ctx
    result = await solve(profile_id, settings)
    choice = result.get("area_choice")
    if not choice:
        return ctx
    systems = {int(k): v for k, v in ctx["area"]["systems"].items() if int(k) in choice["system_ids"]}
    hub = area_mod.system_by_name(ctx["area"], choice["hub"])
    return _area_context(ctx, {"hub": hub, "systems": systems})


def run_plan(ctx, progress=None) -> dict:
    """Compare a bounded shortlist with real plans, or solve the pilot's manual area."""
    settings = ctx["solve_s"]
    if (ctx.get("area") or {}).get("home_error"):
        return {"error": ctx["area"]["home_error"], "error_steps": ["home", "area"]}
    if settings.home_system:
        result = _run_plan(ctx)
        if "error" not in result:
            result["home_anchor"] = {"system": settings.home_system, "max_jumps": settings.max_jumps,
                                     "max_systems": settings.max_systems}
        return result
    if not settings.auto_area or not ctx.get("systems"):
        return _run_plan(ctx)
    shortlist = areas.candidates(ctx["area"], settings, ctx["overrides"])
    started = time.monotonic()
    best, best_value, tried = None, -math.inf, 0
    error = {"error": "No usable area found. Add a region or choose an area manually.", "error_steps": ["area"]}
    for candidate in shortlist:
        if tried and time.monotonic() - started >= areas.COMPARE_SECONDS:
            break
        candidate_ctx = _area_context(ctx, candidate)
        result = _run_plan(candidate_ctx)
        tried += 1
        if progress:
            progress({"completed": tried, "total": len(shortlist)})
        if "error" in result:
            error = result
            continue
        if not result["totals"].get("colonies"):
            error = {"error": "No productive PI plan fits the areas compared with these answers. Try a wider "
                              "travel range, another selling option or a goal that takes on more work.",
                     "error_steps": ["area", "sell", "goal"]}
            continue
        score = areas.utility(result, settings)
        if score > best_value:
            best, best_value = result, score
            best["area_choice"] = {
                "hub": candidate["hub"]["name"],
                "constellations": candidate_ctx["s"].selected_constellations,
                "system_ids": sorted(candidate["systems"]),
            }
    if best is None:
        return error
    best["area_choice"].update(compared=tried, shortlisted=len(shortlist),
                               minutes_per_week=compare.plan_facts(best, settings)["minutes_per_week"])
    return best


def _plan_at(ctx) -> dict:
    """The optimiser solve (blocking; call through GATE). If the market-demand check finds products
    whose batch the visible buyers can't absorb at the quoted price, it plans around them (`demand_replan`:
    up to REPLAN_PASSES more solves, each mix checked again) and keeps whichever plan earns more that way."""
    s = ctx["solve_s"]
    base = ctx["values"]
    fallback = {"tier": None}   # #524: the tier the first solve fell back to; the re-plan's solves start there

    def solve_with(values, caps=None):
        solve_s = s
        if fallback["tier"] or caps:
            solve_s = copy.copy(s)
            if fallback["tier"]:
                solve_s.max_tier = fallback["tier"]
            if caps:   # #515: what buyers take a day of each product (demand.volume_caps)
                solve_s.sell_caps = caps
        r = optimizer.plan(ctx["pi"], solve_s, ctx["area"], ctx["systems"], ctx["chars"], values,
                           ctx["tpl"], ctx["overrides"], ctx["head_yield"], ctx.get("buy"), ctx.get("buy_cap"),
                           capped_channels(ctx.get("sell_channels"), values, base))
        if fallback["tier"] and "error" not in r:
            optimizer.mark_lower_tier(r, int(s.max_tier), (r.get("tier_need") or {}).get("fallback") or fallback["tier"])
        if "error" not in r:
            _sell_side(ctx, r)
            _buy_side(ctx, r)
        return r

    res = solve_with(base)
    if "error" in res:
        return {**res, "selling_coverage": selling.coverage(ctx["dropoff"], ctx["area"], ctx["s"])}
    fallback["tier"] = (res.get("tier_need") or {}).get("fallback")
    res = demand_replan(ctx["pi"], solve_with, res, base)   # the GATE slot is held for every pass
    if ctx.get("teamwork_auto"):
        res["teamwork_auto"] = True
        n = len(res.get("transfers") or [])
        if n:
            res["warnings"].append(notices.note(
                "teamwork_auto", f"Characters supply each other in this plan ({notices.plural(n, 'transfer')}): one "
                "character's miners rarely make every input its factories need, so AstraCore turns this on whenever "
                "factories are allowed. You move the goods with 0 ISK contracts between your own characters. Choose "
                "Teamwork yourself to turn it off.",
                guided=f"Your characters supply each other in this plan ({notices.plural(n, 'transfer')}): one "
                       "character's miners rarely make every input its factories need, so we turn this on whenever "
                       "factories are allowed. You move the goods with 0 ISK contracts between your own characters. "
                       "Change Teamwork to turn it off.",
                steps=("chain", "tier"), level="info"))
    if res.get("home_sale_unverified"):
        res["warnings"].append(notices.note("home_sale_unverified", selling.HOME_SALE_NOTE,
                                             steps=("sell",), level="warn"))
    trip = haul.trip(res, ctx["s"])
    if trip:
        res["self_haul_trip"] = trip
        isotopes_off(res, trip)
        if trip["over_capacity"]:
            res["warnings"].append(notices.note("self_haul_volume", haul.volume_text(trip),
                                                 steps=("sell", "buy", "batch"), level="warn"))
        if trip["inputs_dominate"]:
            res["warnings"].append(notices.note("self_haul_inputs", haul.inputs_text(trip),
                                                 steps=("buy", "sell"), level="warn"))
    stage = haul.stage(res, ctx["s"])
    if stage:   # #475: round trips to the courier pickup, in the self-haul ship's loads
        res["stage_trip"] = stage
    sent = haul.courier(res, ctx["s"])
    if sent:   # #390: the same checks for couriers, each leg against its route's max m³ per contract
        res["courier_haul"] = sent
        if sent["over_capacity"]:
            res["warnings"].append(notices.note("courier_volume", haul.courier_volume_text(sent),
                                                 steps=("sell", "buy", "batch"), level="warn"))
        if sent["inputs_dominate"] and not (trip and trip["inputs_dominate"]):
            res["warnings"].append(notices.note("courier_inputs", haul.inputs_text(sent),
                                                 steps=("buy", "sell"), level="warn"))
    if res.get("self_haul"):
        res["warnings"].append(notices.note(
            "self_haul", "You haul to the trade hub yourself. Income includes sales tax. " + (
                f"{trip['priced']} ({notices.plural(trip['trips'], 'round trip')} per batch.)" if trip else
                "The fuel and loss risk of that journey are yours."),
            steps=("sell",), level="info"))
    n_risky = len(res["demand"]["warnings"])
    if n_risky:
        res["warnings"].append(notices.note(
            "demand", f"{_plural(n_risky, 'product', 'products')} may not sell as planned at the chosen market: "
            f"see Market demand under How you get paid.", steps=("sell", "batch")))
    fallback = res["selling"].get("sell_order_fallback") or []
    if fallback:
        res["warnings"].append(sell_order_fallback_note(fallback))
    missing = res["demand"].get("books_missing") or []
    if missing:
        res["warnings"].append(notices.note(
            "books_missing", f"The order books for {notices.names(missing)} didn't load, so their buyers weren't "
            f"checked. Refresh prices before you ship."))
    res["dropoff"] = ctx["dropoff"]
    res["seller"] = ctx["seller"] if ctx["s"].taxes_from_skills else None
    res["taxes"] = {"sales_tax_pct": ctx["s"].sales_tax_pct, "broker_fee_pct": ctx["s"].broker_fee_pct,
                    "from_skills": bool(ctx["s"].taxes_from_skills and ctx["seller"])}
    res["yield"] = {"head_yield": round(ctx["head_yield"]), "calibrated": bool(ctx["calibrated"])}
    if not ctx["s"].use_self_haul and ctx["origin"] is None and ctx["dropoff"]:
        res["warnings"].append(notices.note(
            "voc_unreachable", f"No courier picks up in {ctx['dropoff']} and no courier pickup is reachable in your "
            f"area, so products that need a courier are valued at 0. Pick a drop-off from "
            f"{', '.join(carrier.courier_origins())}.", steps=("area", "sell")))
    elif not ctx["s"].use_self_haul and ctx["origin"] != ctx["dropoff"]:
        # #534: priced for this plan's own batch (its courier m³ and collateral), not a reference shipment
        m3, coll = courier_batch(res)
        if m3 <= 0:
            m3, coll = carrier.REFERENCE_M3, carrier.REFERENCE_COLLATERAL
        here = [r for r in (carrier.route(ctx["dropoff"], hub) for hub in (carrier.JITA, carrier.AMARR)) if r]
        here = min(here, key=lambda r: carrier.shipment_fee(r, m3, coll), default=None)
        why = (f"{carrier.route_provider(here).name if carrier.route_provider(here) else 'A courier'} picks up in "
               f"{ctx['dropoff']} too, but would charge about {fmt.isk(carrier.shipment_fee(here, m3, coll))} for this "
               f"plan's batch ({fmt.m3(m3)}, {fmt.isk(coll)} ISK collateral)"
               if here else f"No courier picks up in {ctx['dropoff']}")
        res["warnings"].append(notices.note(
            "voc_origin", f"{why}: courier values assume you take the goods to {ctx['origin']} "
            f"({notices.plural(ctx['origin_jumps'], 'jump')}) and ship them with {carrier.pickup_name(ctx['origin'])} "
            f"from there.", steps=("area",), level="info"))
    unpaid_off(res)
    held_contracts_off(res)   # #546: a held batch pays its contract once per shipment
    res["income_check"] = income_check(res)
    if (res.get("tier_need") or {}).get("dropouts"):   # #410: a higher tier whose buyers can't take a shipment
        dropouts.thin_bids(ctx["pi"], ctx["s"], ctx["books"], ctx.get("sell_channels"), res["tier_need"]["dropouts"])
    richness_sources(res["colonies"], ctx["manual_overrides"], ctx["measured"])
    n_measured = len([p for p in ctx["measured"] if p not in ctx["manual_overrides"]])
    if n_measured:
        res["warnings"].append(notices.note(
            "measured_richness", f"Richness of {notices.plural(n_measured, 'planet')} comes from your own "
            f"extractors.", level="info"))
    return res


# When cached plans are thrown away (#452). Two kinds of data feed a plan:
# * the pilot's and the admin's (characters, overrides, plan generation, admin defaults, SDE, market access):
#   `profile_stamp`, part of every plan's cache key, so a change invalidates its plans at once;
# * shared market data that refreshes on a clock (order books every 3 h, trade history daily, courier tariffs):
#   `market_stamp`, NOT in the key. Each plan carries the snapshot it was priced with in "comparison_stamp"
#   (the full data stamp, hashed) and is current only while that is today's (`is_current`).
# The plan result, saving, exports and the advanced controls only ever use a current plan (`solve`). Answer cards
# may show a plan priced with the previous snapshot at once (`solve(allow_stale=True)`), labelled with its price
# time and only while those prices are at most STALE_MAX_AGE old, and are planned again in the background
# (`refresh_plan`, low priority) and replaced as soon as that is done.
STALE_MAX_AGE = 2 * prices.MAX_AGE                  # order books a card may still be shown with while it re-plans
STALE_HISTORY_MAX_AGE = 2 * prices.HISTORY_MAX_AGE  # trade history likewise
REFRESH_POLL = 0.5                                  # seconds between checks for a free planner slot


def profile_stamp(profile_id: int) -> tuple:
    """Changes whenever the pilot's or admin's planning data changes (characters, overrides, admin values, SDE,
    coalition-market access), or the planner itself does: the running build's commit, so a deploy never serves a plan
    or answer card the previous build worked out. Starts with the profile id (SolveGate.clear relies on that)."""
    rows = db.list_characters(profile_id)
    chars = tuple((c["character_id"], c.get("synced_at"), c["enabled"], c["status"]) for c in rows)
    return (profile_id, chars, store.plan_generation(profile_id), tuple(sorted(store.planet_overrides(profile_id).items())),
            tuple(sorted(store.admin_defaults().items())), sde_loader.stamp(),
            tuple(sorted(destinations.access(rows).items())),   # coalition-market docking access (#272)
            releases.build().get("commit") or "")


def market_stamp() -> tuple:
    """The shared market snapshot now: order books, trade history and courier tariffs, by refresh time."""
    return prices.cached().get("at"), prices.history_cached().get("at"), carrier.routes_info().get("at")


def _ctx_market(ctx: dict) -> tuple:
    """The market snapshot a planning context was built with (same shape as `market_stamp`)."""
    return ctx.get("books_at"), ctx.get("history_at"), ctx.get("routes_at")


def data_stamp(profile_id: int) -> tuple:
    """Changes whenever anything a plan depends on changes (characters, overrides, prices, admin values)."""
    return profile_stamp(profile_id) + market_stamp()


def plan_key(profile_id: int, s: Settings) -> str:
    """Cache key of a full plan: the pilot's planning data and the settings it is solved with, not the market
    snapshot (see #452 above: a plan carries that itself). The guided setup's comparison cards and the plan
    result share it, so picking an answer reuses its plan."""
    return cache_key(profile_stamp(profile_id), s.solve_json(), "plan")


def _stamp_for_data(stamp) -> str:
    raw = cache_key(stamp, "{}", "comparison_fallback")
    return hashlib.sha256(raw.encode()).hexdigest()


def fallback_stamp(profile_id: int) -> str:
    return _stamp_for_data(data_stamp(profile_id))


def _ctx_stamp(profile_id: int, ctx: dict) -> str:
    """The data stamp of a plan built from `ctx`: today's, unless the market data refreshed while the context was
    being built (it then names the snapshot the context really holds, so the plan is never labelled current)."""
    market = _ctx_market(ctx)
    if all(k in ctx for k in ("books_at", "history_at", "routes_at")) and market != market_stamp():
        return _stamp_for_data(profile_stamp(profile_id) + market)
    return fallback_stamp(profile_id)


def is_current(profile_id: int, result: Optional[dict]) -> bool:
    """Whether `result` was planned with today's data (pilot, admin and market)."""
    return bool(result) and result.get("comparison_stamp") == fallback_stamp(profile_id)


def _servable_stale(result: dict, now: Optional[float] = None) -> bool:
    """A card may show this outdated plan while it re-plans: its prices are recent enough to be worth showing."""
    now = time.time() if now is None else now
    priced = result.get("priced") or {}
    books_at, history_at = priced.get("books_at"), priced.get("history_at")
    if not books_at or now - books_at > STALE_MAX_AGE:
        return False
    return not history_at or now - history_at <= STALE_HISTORY_MAX_AGE


def _priced_job(ctx: dict, stamp: str):
    """The blocking solve for the GATE, whose result names the data it was planned with. Stamped inside the
    job, so every caller sharing the solve sees the same stamp."""
    books_at, history_at, routes_at = _ctx_market(ctx)

    def job(**kwargs):
        result = run_plan(ctx, **kwargs)
        result["comparison_stamp"] = stamp
        result["priced"] = {"books_at": books_at, "history_at": history_at, "routes_at": routes_at}
        return result
    return job


class PlanningDataChanged(Exception):
    """The current comparison lost its data snapshot; it needs a visible retry, not silent supersession."""


def cached_plan(gate, key):
    result = gate.get_cached(key)
    if result is not None and (result.get("comparison_fallback") or {}).get("expires", math.inf) <= time.time():
        gate.discard(key)
        return None
    return result


def _stored_fallback(profile_id: int, s: Settings, gate, key: str) -> Optional[dict]:
    """A qualified fallback saved for these settings and exactly today's data, into the GATE cache."""
    stamp = fallback_stamp(profile_id)
    result = store.plan_fallback(profile_id, s, stamp)
    if result is not None:
        result.setdefault("comparison_stamp", stamp)
        gate.remember(key, result)
    return result


async def solve(profile_id: int, s: Optional[Settings] = None, *, progress=None, gate=None,
                allow_stale: bool = False) -> dict:
    """Full plan, including a qualified fallback for these exact requested settings and data.

    Always a plan on today's data, unless `allow_stale` (answer cards only): then a cached plan whose only
    difference is an older market snapshot (`_servable_stale`) comes back at once; `is_current` tells the
    caller, which re-plans it with `refresh_plan`. A pilot's or admin's data change is never served stale."""
    gate = gate or GATE
    s = s or store.load_settings(profile_id)
    generation = store.plan_generation(profile_id)
    key = plan_key(profile_id, s)
    result = cached_plan(gate, key)
    if result is not None and is_current(profile_id, result):
        return result
    stale = result if result is not None and allow_stale and _servable_stale(result) else None
    result = _stored_fallback(profile_id, s, gate, key)
    if result is not None:
        return result
    if stale is not None:
        return stale
    ctx = await planning_context(profile_id, copy.deepcopy(s), persist_default=False)
    if store.plan_generation(profile_id) != generation:
        raise Superseded()
    # A refresh may have changed the data stamp while building the context.
    key = plan_key(profile_id, s)
    result = _stored_fallback(profile_id, s, gate, key)
    if result is not None:
        return result
    profile = profile_stamp(profile_id)
    stamp = _ctx_stamp(profile_id, ctx)
    result = await gate.cached(key, _priced_job(ctx, stamp), accept=lambda r: r.get("comparison_stamp") == stamp,
                               **({"progress": progress} if progress else {}))
    if not is_current(profile_id, result):
        if profile_stamp(profile_id) != profile:
            gate.discard(key)        # the pilot's own data changed meanwhile: never reuse this plan
            if store.plan_generation(profile_id) != generation:
                raise Superseded()
            raise PlanningDataChanged()
        # Only the market snapshot moved on while planning: the plan stays cached as an outdated one.
        if allow_stale and _servable_stale(result):
            return result
        raise PlanningDataChanged()
    return result


async def refresh_plan(profile_id: int, s: Settings, wanted, deadline: float, gate=None) -> Optional[dict]:
    """Low priority: make sure the GATE holds a current plan for `s`, solving it only in a slot nobody is waiting
    for (GATE.warm), so it never delays a pilot's own request by more than the solve already running. Returns
    the current plan, or None once `wanted()` turns false or the planner stayed busy until `deadline`
    (time.monotonic()). Never raises for a busy planner."""
    gate = gate or GATE
    s = copy.deepcopy(s)
    while wanted():
        key = plan_key(profile_id, s)
        result = cached_plan(gate, key)
        if result is not None and is_current(profile_id, result):
            return result
        result = _stored_fallback(profile_id, s, gate, key)
        if result is not None:
            return result
        if time.monotonic() > deadline:
            return None
        if gate.idle():
            ctx = await planning_context(profile_id, copy.deepcopy(s), persist_default=False)
            if not wanted():
                return None
            key = plan_key(profile_id, s)
            profile = profile_stamp(profile_id)
            stamp = _ctx_stamp(profile_id, ctx)
            try:
                solved = await gate.warm(key, _priced_job(ctx, stamp), accept=lambda r: r.get("comparison_stamp") == stamp)
            except Skipped:
                solved = False       # a pilot's request took the slot meanwhile: wait for the next one
            if solved and profile_stamp(profile_id) != profile:
                gate.discard(key)    # the pilot's data changed (a reset, say) while planning: never keep this plan
                continue
            if solved:
                continue             # the loop checks it is still current
        await asyncio.sleep(REFRESH_POLL)
    return None


async def goal_cards(profile_id: int, s: Settings) -> List[dict]:
    """The Advanced page's "Compare the three goals": `s` planned for each goal (optimizer.ALTERNATIVES) with `solve`,
    the plan result's own pipeline (demand re-plan, couriers, isotopes) and cache, so a card shows exactly the plan
    that clicking it loads."""
    out = []
    for code, name, effort in optimizer.ALTERNATIVES:
        ss = copy.deepcopy(s)
        ss.effort, ss.hour_isk = effort, -1.0
        res = await solve(profile_id, ss)
        out.append({"code": code, "name": name, "effort": effort, "error": res.get("error"),
                    "totals": res.get("totals", {}), "mix": optimizer._mix(res.get("colonies", []))})
    return optimizer.mark_dominated(out)


def whatif_summary(res: dict, s: Optional[Settings] = None) -> dict:
    """One comparison row: totals plus effort (`minutes_per_week` for settings `s`) and uncertainty."""
    if "error" in res:
        return {"error": res["error"], "error_steps": res.get("error_steps", []),
                "selling_coverage": res.get("selling_coverage")}
    sp = res.get("selling") or {}
    return {"self_haul": bool(res.get("self_haul")),
            "home_sale_unverified": selling.home_sale_unverified(res),
            "totals": res["totals"], "selling_coverage": res.get("selling_coverage"), "mix": optimizer._mix(res["colonies"]), "hub": res["hub"],
            "sell_net_per_day": sp.get("net_per_day"), "sell_net_per_cycle": sp.get("net_per_cycle"),
            "holds": sum(1 for b in sp.get("batches", []) if b.get("hold") and not b.get("unpaid")),
            "unpaid_batches": sum(1 for b in sp.get("batches", []) if b.get("unpaid")),
            "channels": sorted({b["label"] for b in sp.get("batches", []) if not b.get("hold")}),
            "warnings": len(res.get("warnings", [])), "facts": compare.plan_facts(res, s),
            "self_haul_trip": res.get("self_haul_trip"),
            "courier_haul": res.get("courier_haul"), "stage_trip": res.get("stage_trip"),
            "area_choice": res.get("area_choice"),
            "tier_need": res.get("tier_need"), "teamwork_auto": bool(res.get("teamwork_auto")),
            "doubts": compare.doubts(res)}


def _no_limit_ge(wide, narrow) -> bool:
    """`wide` allows at least as much as `narrow`, where 0 means no limit (systems, input budget)."""
    wide, narrow = float(wide or 0), float(narrow or 0)
    return wide == 0 or (narrow != 0 and wide >= narrow)


# Answer fields that only widen what a plan may use: a plan for the narrower value also fits the wider one.
NESTED_FIELDS = {
    # A goal that asks less of each trip allows every plan a stricter goal makes (Maximum ISK weighs no trip).
    "effort": lambda w, n, wp, np: float(w) >= float(n),
    "max_tier": lambda w, n, wp, np: float(w) >= float(n),
    "max_jumps": lambda w, n, wp, np: float(w) >= float(n),
    "max_systems": lambda w, n, wp, np: _no_limit_ge(w, n),
    "buy_inputs": lambda w, n, wp, np: bool(w) or not bool(n),
    "input_budget_isk": lambda w, n, wp, np: not np.get("buy_inputs", True) or _no_limit_ge(w, n),
}


def answer_contains(wide: dict, narrow: dict) -> bool:
    """Whether answer patch `wide` allows everything `narrow` does (Up to P4 contains Up to P3, a wider area
    a smaller one, a bigger input budget a smaller one). Patches that touch anything else never nest."""
    if wide == narrow or not wide or set(wide) != set(narrow) or not set(wide) <= set(NESTED_FIELDS):
        return False
    return all(NESTED_FIELDS[k](wide[k], narrow[k], wide, narrow) for k in wide)


def same_plan_cards(options: List[dict], cards: List[dict]) -> List[dict]:
    """A wider answer never shows less ISK than an answer it contains (like `optimizer.alternatives` for
    goals): each solve has a node limit and a small optimality gap, and it weighs ISK against effort, so
    the wider one can come out lower. Such a card shows the best contained answer's plan instead, with
    `same_as` = that answer's id. The requested answer stays unchanged; the server retains the
    qualified full result separately. Returns only the cards that changed. `cards` = whatif cards with their option's id.
    A plan whose buyers are flagged (compare.doubts "demand": short, thin or slow) is never shown on another answer's
    card: its headline is weaker evidence than the wider answer's own plan. A resale-heavy plan is (#522): buying most
    inputs is a normal way to run factories and its "inputs dominate" warning goes with it, while a wider card that
    shows less ISK than an answer it contains reads as if the wider choice were worse."""
    by_id = {c.get("id"): c for c in cards if "error" not in c and (c.get("totals") or {}).get("isk_per_day") is not None}
    patches = [(o.get("id"), o.get("patch") or {}) for o in options if o.get("id") in by_id]
    out = []
    for oid, patch in patches:
        isk = by_id[oid]["totals"]["isk_per_day"]
        best, contained = None, False
        for cid, cpatch in patches:
            inside = answer_contains(patch, cpatch)
            if cid == oid or not (inside or plan_fits(patch, cpatch, by_id[cid])):
                continue
            if "demand" not in (by_id[cid].get("doubts") or []) and \
                    (best is None or by_id[cid]["totals"]["isk_per_day"] > by_id[best]["totals"]["isk_per_day"]):
                best, contained = cid, inside
        if best is not None and by_id[best]["totals"]["isk_per_day"] > isk:
            card = {**copy.deepcopy(by_id[best]), "id": oid}
            if by_id[oid].get("tier_need"):   # #555: why this answer's own solve stopped below its tier, for the card
                card["own_tier_need"] = by_id[oid]["tier_need"]
            if contained:
                card["same_as"] = best
            else:
                # #553: a wider answer's plan that fits this one (Up to P4 building only P2) is simply this answer's
                # plan: shown as its own, so the wider cards then say "Same plan as Up to P2", not the other way round
                card["_found_by"] = best
                if card.get("tier_need") and "max_tier" in patch:
                    card["tier_need"] = {**card["tier_need"], "allowed": int(patch["max_tier"])}
            out.append(card)
    return out


# Answer fields a plan made for another answer can still satisfy, judged by what that plan actually uses (#553):
# an Up to P4 plan that builds only P2 is an Up to P2 plan; one that buys nothing fits "own production only".
def plan_fits(patch: dict, other_patch: dict, card: dict) -> bool:
    """Whether the plan on `card` (made for `other_patch`) is allowed by `patch`: every field either allows at least
    as much (NESTED_FIELDS) or the plan's own usage stays within it (tier used, inputs bought, ISK tied up)."""
    if not patch or set(patch) != set(other_patch) or not set(patch) <= set(NESTED_FIELDS):
        return False
    totals = card.get("totals") or {}
    for k in patch:
        if NESTED_FIELDS[k](patch[k], other_patch[k], patch, other_patch):
            continue
        if k == "max_tier":
            used = totals.get("max_tier_used")
            if used is None or int(used) > int(patch[k]):
                return False
        elif k == "buy_inputs":   # a card without the figure proves nothing
            if not patch[k] and (totals.get("buy_isk_per_day") is None or float(totals["buy_isk_per_day"]) > 0):
                return False
        elif k == "input_budget_isk":
            if patch.get("buy_inputs", True) and float(patch[k] or 0) > 0 and \
                    (totals.get("capital_isk") is None or float(totals["capital_isk"]) > float(patch[k]) * (1 + 1e-9)):
                return False
        else:
            return False   # travel range, goal: the plan's own usage isn't on the card
    return True


# --------------------------------------------------------------------------- module entry + dashboard
def entry_state(profile_id: int) -> str:
    """Where /pi lands: connect | excluded | plan | operate.

    Area, Plan and Operate work with `planning_characters`, so /pi only sends a pilot there when that set
    isn't empty: with every connected character excluded from the plan it lands on `excluded` instead."""
    chars = characters(profile_id)
    if not any(pi_ready(c) or c.get("has_token") and REQUIRED_SCOPES <= set(c["scopes"]) for c in chars):
        return "connect"
    if not planning_characters(profile_id):
        return "excluded"
    if not store.active_plan(profile_id):
        return "plan"
    return "operate"


def operate_settings(s: Settings, chars: List[dict], active: Optional[dict]) -> Settings:
    """The settings Operate advises with: the active plan's wizard answers (see settings.LIVE_FIELDS) and the
    seller's taxes. `s` = the profile's saved settings; without an active plan Operate follows those."""
    s = s.for_plan((active or {}).get("settings"))
    return skills_mod.with_jump_pilot(skills_mod.apply(s, skills_mod.best_seller(chars)), chars)


def operate_overview(pi, s: Settings, books: Dict[int, dict], chars: List[dict], area: Optional[dict],
                     active: Optional[dict]) -> dict:
    """What Operate works out from synced data and the active plan (`active`: store.active_plan), and the
    Next up list from it. Operate and Home both use this with the same area, so Home's top three are
    Operate's top three. `s` = the profile's saved settings (see operate_settings)."""
    s = operate_settings(s, chars, active)
    books = destinations.without_denied(books, destinations.access(chars))   # coalition markets nobody can dock at
    plan_result = active["result"] if active else None
    stock = operate.hangar_stock(pi, s, books, chars, area, active=plan_result)
    consolidated = operate.consolidate(stock, area, s, plan_result)
    pipe = operate.pipeline(pi, books, chars)
    up = upkeep.schedule(pi, s, chars, plan_result, area)
    prog = progress(plan_result, chars, pi)
    drift = plan_drift(plan_result, chars, pi)
    items = nextup.next_up(up, stock=stock, consolidated=consolidated, pipe=pipe, plan=plan_result,
                           progress=prog, drift=drift)
    return {"stock": stock, "consolidated": consolidated, "pipe": pipe, "upkeep": up, "progress": prog,
            "drift": drift, "next_up": items, "all_clear": None if items else nextup.all_clear(up),
            "has_colonies": any(ch.get("colonies") for ch in chars)}


async def dashboard_tile(profile: dict) -> dict:
    """Home's launcher: Operate's top Next up items and one plan line. Never solves and never calls
    ESI: it reads the active plan, synced character data and cached prices."""
    pid = profile["id"]
    state = entry_state(pid)
    tile = {"state": state, "href": {"connect": "/pi", "excluded": "/pi", "plan": "/pi/plan",
                                     "operate": "/pi/operate"}[state],
            "cta": {"connect": "Connect characters", "excluded": "Include a character",
                    "plan": "Make a plan", "operate": "Open Operate"}[state]}
    plan = store.active_plan(pid)
    chars = planning_characters(pid)
    pi = sde_loader.cached()   # read once: progress and the colony status both need it
    if plan:
        res = plan["result"]
        tile["plan_isk_per_day"] = (res.get("totals") or {}).get("isk_per_day")
        tile["plan_label"] = plan["label"]
        prog = operate.build_progress(_progress_against(res, chars, pi))
        if prog:
            tile["built"], tile["planned"] = prog["done"], prog["total"]
    if chars:
        tile["has_colonies"] = any(ch.get("colonies") for ch in chars)
    if pi is None and chars:
        tile["static_missing"] = True     # game data isn't cached yet: Operate loads it on first visit
    if pi and chars and state == "operate":
        try:
            s = store.load_settings(pid)
            ov = operate_overview(pi, s, prices.cached()["books"], chars, cached_space(chars, s), plan)
            tile["next_up"] = ov["next_up"][:nextup.HOME_SHOWN]
            tile["next_up_more"] = max(0, len(ov["next_up"]) - nextup.HOME_SHOWN)
            tile["all_clear"] = ov["all_clear"]
            tile["in_hangars"] = sum(g["jita_value"] for g in ov["stock"])
            tile["earned_7d"] = operate.earnings(pi, chars, 7)["net"]
        except Exception:  # noqa: BLE001 - a tile must never break the dashboard
            log.exception("PI tile")
    tile["synced_at"] = min((c.get("synced_at") or 0) for c in chars) if chars else None
    return tile


def _progress_against(plan_result: dict, chars: List[dict], pi=None, names: Optional[dict] = None) -> dict:
    """Compare a saved plan with the colonies the characters have right now: planet and product
    must match to count as built; rebuilds and removals follow the current colonies."""
    return operate.progress_against(pi or sde_loader.cached(), copy.deepcopy(plan_result), chars, names)


def progress(plan_result: Optional[dict], chars: List[dict], pi=None) -> Optional[dict]:
    return operate.build_progress(_progress_against(plan_result, chars, pi)) if plan_result else None


def plan_drift(plan_result: Optional[dict], chars: List[dict], pi=None) -> Optional[dict]:
    """What changed since the plan was saved that the plan didn't foresee (None: still current)."""
    return operate.plan_drift(pi or sde_loader.cached(), plan_result, chars) if plan_result else None


def restock_purchases(ctx: dict, active: Optional[dict]) -> Optional[dict]:
    """One restock round using the active plan's recorded input sources and unit allowances.
    Missing legacy sources use a labelled current quote under the saved delivery settings."""
    res = (active or {}).get("result") or {}
    bought = [r for r in res.get("bought") or [] if r.get("units_per_day", 0) > 0]
    if not bought:
        return None
    settings = active.get("settings") or {}
    rnd = selling.restock_round(res, float(settings.get("cycle_days") or checklist.DEFAULT_SUPPLY_DAYS))
    cycle = rnd["days"]
    need = {r["item"]: math.ceil(r["units_per_day"] * cycle) for r in bought}
    dropoff = res.get("hub") or ""
    rows, unresolved = checklist.plan_input_rows(ctx["pi"], need, bought, dropoff, res)
    freight = checklist.courier_round_fees(rows, res, dropoff)
    fallback = None
    if unresolved:
        fallback = checklist.purchases(ctx["pi"], {}, {item: need[item] for item in unresolved}, ctx["books"],
                                       selling.in_home(dropoff, ctx["area"]), dropoff, ctx["area"],
                                       hour_isk=hour_value(settings), settings=settings, plan=res)
        rows += fallback["stock"]
    for r in rows:
        r["item"] = r["key"]
    return {"rows": rows, "cycle_days": cycle, "round": rnd, "freight": freight, "dropoff": dropoff,
            "stage": res.get("stage_trip") if (res.get("stage_trip") or {}).get("in_m3") else None,   # #475
            "isk": round(sum(r["isk"] for r in rows)), "hauling": round(sum(r["haul_isk"] for r in rows)),
            "landed": round(sum(r["landed_isk"] for r in rows)),
            "combined_quotes": any(r.get("combined_quote") for r in rows),
            "legacy_fallback": bool(unresolved), "transport_unknown": bool(unresolved) and "use_self_haul" not in settings,
            "customs_per_day": sum(c.get("tax_per_day", 0) for c in res.get("colonies") or []),
            "unpriced": [r["key"] for r in rows if not r["where"]],
            "multibuy": carrier.paste_list(need), "contracts": fallback["contracts"] if fallback else [],
            "capital_isk": (res.get("totals") or {}).get("capital_isk"),
            "budget_isk": float(settings.get("input_budget_isk") or 0)}


def first_build(ctx: dict, active: Optional[dict]) -> Optional[dict]:
    """Shopping and construction checklist for what the active plan still needs built."""
    if not active or "colonies" not in (active.get("result") or {}):
        return None
    res = active["result"]
    names = operate.planet_names(ctx["area"])
    out = checklist.build(ctx["pi"], _progress_against(res, ctx["chars"], ctx["pi"], names), ctx["chars"],
                          ctx["books"], ctx["tpl"], active.get("settings"),
                          selling.in_home(res.get("hub") or "", ctx["area"]), names, area=ctx["area"])
    if out:
        out["prices_at"] = prices.cached().get("at")
    return out


async def first_build_for(profile_id: int, result: dict, settings: Optional[dict]) -> Optional[dict]:
    """The same checklist for any plan, saved or not (the exports and the plan result use it)."""
    if "colonies" not in (result or {}):
        return None
    ctx = await planning_context(profile_id, persist_default=False)
    return first_build(ctx, {"result": result, "settings": settings})


async def refresh_profile(profile_id: int, only: Optional[int] = None,
                          waits: Optional[Dict[str, int]] = None, ids: Optional[set] = None) -> Dict[str, str]:
    """Read every (or one) character of the profile from ESI. Returns {name: problem} for failures.
    `ids` limits it to those characters (the stale ones, when refreshing on a visit).
    `waits` collects {label: seconds} for data ESI hadn't updated yet (see esi_char.esi_waits)."""
    from astracore.esi import character as esi_char
    from astracore.esi import sso
    problems: Dict[str, str] = {}
    store.load_settings(profile_id)     # contracts to the pilot's own couriers count too (#428)
    async with ESIClient() as esi:
        for c in characters(profile_id):
            if only and c["character_id"] != only or ids is not None and c["character_id"] not in ids:
                continue
            if not c.get("has_token"):
                continue
            try:
                synced = await esi_char.sync_character(esi, c["character_id"])
                if waits is not None:
                    for label, seconds in synced.get("esi_waits", {}).items():
                        waits[label] = max(waits.get(label, 0), seconds)
            except Exception as e:  # noqa: BLE001 - report per character, in plain words
                if not isinstance(e, (sso.NeedsLogin, sso.Transferred)):
                    log.warning("ESI refresh of character %s failed: %r", c["character_id"], e)
                problems[c["name"]] = esi_errors.explain(e)
            await asyncio.sleep(0)
        # every character, also one whose EVE login expired: its alliance decides the area (one public call)
        await refresh_affiliations(esi, characters(profile_id))
    return problems


def reconcile_plan_cards(profile_id: int, base: Settings, options: List[dict], cards: List[dict], gate=None) -> List[dict]:
    """Reuse a proven contained result without turning its usage into the pilot's allowed limit. The pilot's current
    answers too (#532): a plan their answers allow that earns more is never hidden behind a worse one. A plan whose
    buyers are flagged is never borrowed (same_plan_cards), which is what #478 guarded against."""
    gate = gate or GATE
    settings = {}
    for option in options:
        ss = copy.deepcopy(base)
        ss.update(option.get("patch") or {})
        settings[option.get("id")] = ss
    stamp = fallback_stamp(profile_id)
    if any(row.get("_comparison_stamp") != stamp for row in cards):
        return []   # do not bind an earlier card's economics to newly refreshed data
    book = prices.cached()
    max_age = prices.INCOMPLETE_MAX_AGE if book.get("failed") else prices.MAX_AGE
    expires = min(time.time() + store.RESULT_MAX_AGE, (book.get("at") or 0) + max_age)
    history_at = prices.history_cached().get("at")
    if history_at:
        expires = min(expires, history_at + prices.HISTORY_MAX_AGE)
    if expires <= time.time():
        return []   # no unexpired quote to retain: keep the actual wide result instead
    out = []
    for corrected in same_plan_cards(options, cards):
        source_id = corrected.get("same_as", corrected.get("_found_by"))
        requested, source = settings[corrected["id"]], settings[source_id]
        source_result = cached_plan(gate, plan_key(profile_id, source))
        target_result = cached_plan(gate, plan_key(profile_id, requested))
        if (source_result is None or target_result is None or "error" in source_result
                or source_result.get("comparison_stamp") != stamp or target_result.get("comparison_stamp") != stamp):
            continue   # a refresh/eviction means these summaries no longer prove an owned snapshot
        if source_result.get("totals") != corrected.get("totals"):
            continue
        result = copy.deepcopy(source_result)
        source_expiry = (result.get("comparison_fallback") or {}).get("expires", expires)
        valid_until = min(expires, source_expiry)
        result["comparison_fallback"] = {"expires": valid_until}
        if result.get("tier_need"):
            result["tier_need"]["allowed"] = requested.max_tier
        if result.get("buying"):
            # the pilot's own Buying answer, not the contained card's ("your budget: 5.00B" under no limit, #543)
            result["buying"].update(enabled=bool(requested.buy_inputs),
                                    budget_isk=float(requested.input_budget_isk or 0))
        changed_area = requested.max_systems != source.max_systems or requested.max_jumps != source.max_jumps
        if result.get("home_anchor"):
            result["home_anchor"].update(max_jumps=requested.max_jumps, max_systems=requested.max_systems)
        if changed_area:
            result["warnings"] = [w for w in result.get("warnings", [])
                                  if not isinstance(w, dict) or w.get("code") not in ("out_of_reach", "unused_slots")]
            free = result["totals"].get("slots_total", 0) - result["totals"].get("colonies", 0)
            if free > 0:
                result["warnings"].append(notices.unused_slots(free, requested.max_systems,
                                                              requested.max_jumps, requested.per_planet))
        store.remember_plan_fallback(profile_id, requested, stamp, result, valid_until)
        gate.remember(plan_key(profile_id, requested), result)
        row = {"id": corrected["id"], **whatif_summary(result, requested)}
        if corrected.get("own_tier_need"):
            row["own_tier_need"] = corrected["own_tier_need"]
        if "same_as" in corrected:
            row["same_as"] = corrected["same_as"]
        out.append(row)
    return out
