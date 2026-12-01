"""Upkeep schedule: when each colony really needs a visit, and why.

Four separate rhythms, never one general cadence:
  * extractor restarts  - when an extractor program ends (ESI expiry time)
  * factory restocks    - when imported inputs run out, and how much one launchpad load covers
  * collection visits   - when launchpad/storage space fills with products
  * market shipments    - the selling plan's shipment cycle (`ship_every_days`)

Colony contents in ESI are a snapshot from the last time the colony was viewed in game
(`last_update`), so stock and storage levels are projected forward from that moment at the
measured rates. Planned colonies are checked the same way from their template layout.

Synced colonies are also checked for routes: a factory without a route for one of its inputs, or
without a route taking its product away, and an extractor whose product goes nowhere, are flagged
and left out of the measured output. Colonies stored before routes were synced are "routes unknown"
until the next ESI refresh, never an error.
"""
from __future__ import annotations

import time
from collections import defaultdict
from typing import Dict, List, Optional

from ..settings import Settings
from ..static_data import extraction
from ..static_data import pi_rules as R
from ..static_data.sde_loader import PIData
from astracore.esi.character import locations

from .operate import _ts, colony_name, pi_buyback, pi_shipment, planet_names

SYNC_STALE_H = 24        # an ESI refresh older than this is flagged
COLONY_STALE_H = 72      # colony not viewed in game for this long: contents are a projection
SOON_H = 24
ON_PLAN = 0.9            # actual output at or above 90% of the plan counts as on plan


def _m3(pi: PIData, per_type: Dict[int, float]) -> float:
    return sum(q * pi.volume(t) for t, q in per_type.items())


def _by_name(pi: PIData, per_name: Dict[str, float]) -> Dict[int, float]:
    return {pi.by_name[n.lower()]: q for n, q in (per_name or {}).items() if n.lower() in pi.by_name}


def _due(hours: Optional[float]) -> str:
    if hours is None:
        return "ok"
    return "expired" if hours <= 0 else ("soon" if hours < SOON_H else "ok")


def plan_capacity(layout: Optional[dict]) -> float:
    """Launchpad + storage space of a planned colony's template.

    DalShooth templates route their factories through their launchpads and storage facilities; the
    command center isn't on those routes, so its 500 m³ only counts when the template has no other
    storage at all (#406)."""
    layout = layout or {}
    routed = (layout.get("launchpads", 0) * R.STORAGE_M3["launchpad"]
              + layout.get("storage", 0) * R.STORAGE_M3["storage"])
    return routed or R.STORAGE_M3["cc"]


def fill_days(cap: float, in_m3: float, out_m3: float) -> Optional[float]:
    """Days until a colony's space must be visited: a factory's inputs run out (restock), a miner's products fill
    it (collect). Both need the character at the customs office; extractor restarts work from anywhere."""
    flow = max(in_m3, out_m3)
    return cap / flow if flow > 0 else None


def setup_fill_days(pi: PIData, st, util: float = 1.0) -> Optional[float]:
    """`fill_days` of a planned setup running at `util` of full speed."""
    return fill_days(plan_capacity(st.layout), _m3(pi, st.inputs) * util, _m3(pi, st.out) * util)


def load_m3(in_m3: float, out_m3: float, days: float) -> float:
    """Peak space one load of `days` needs when its inputs and products share the same storage.

    The plants consume inputs while they make products, so the space used moves in a straight line
    from the full load of inputs (just after the restock) to the full load of products (just before
    the next pickup): the peak is the larger end, whatever speed the plants run at. This assumes the
    previous load's products leave on the restock visit."""
    return max(in_m3, out_m3) * days


def plan_buffer(pi: PIData, col: dict, cycle_days: float) -> dict:
    """Check a planned colony's imports and exports against its launchpad/storage space.

    A restock visit drops off N days of inputs and takes the products made since the last
    visit, so space must hold max(inputs, outputs) for the whole interval (see `load_m3`).

    A factory the planner slowed down to fit its storage gets a `pace` note: in game the plants
    run at full speed while they have inputs, so they finish the planned load early and then wait
    for the next restock. The plan's daily figure is that average, not the plants' speed."""
    cap = plan_capacity(col.get("layout"))
    in_m3 = _m3(pi, _by_name(pi, col.get("in_per_day")))
    out_m3 = _m3(pi, _by_name(pi, col.get("out_per_day")))
    flow = max(in_m3, out_m3)
    fill = fill_days(cap, in_m3, out_m3)
    has_space = bool((col.get("layout") or {}).get("launchpads") or (col.get("layout") or {}).get("storage"))
    issues = []
    restart = None
    if col.get("kind") == "miner":
        # restarts work from anywhere (no visit); collecting the products needs one before the space fills
        visit, restart, reason = fill, cycle_days, "collection"
        if fill is not None and fill < cycle_days:
            issues.append(f"Products fill its {cap:,.0f} m³ in {fill:.1f} days, before the {cycle_days:g}-day "
                          f"extractor program ends: collect in between or add storage.")
    else:
        visit = fill
        reason = "factory restock"
        if fill is not None and fill < cycle_days:
            issues.append(f"Holds {fill:.1f} days of inputs ({in_m3:,.0f} m³/day) in {cap:,.0f} m³: a restock "
                          f"visit every {fill:.1f} days, more often than your {cycle_days:g}-day extractor rhythm.")
    if not has_space and flow > 0:
        issues.insert(0, "No launchpad or storage facility in the template: only the command center's 500 m³ buffers it.")
    pace = None
    util = col.get("utilisation")
    if col.get("kind") != "miner" and util and 0 < util < 0.995 and flow > 0:
        # within 3% of the space for one extractor cycle: the storage is what slows the plan down
        storage_bound = cycle_days > 0 and load_m3(in_m3, out_m3, cycle_days) >= cap * 0.97
        busy = cycle_days * util
        pace = {"pct": round(util * 100), "storage_bound": storage_bound,
                "busy_days": round(busy, 1), "cycle_days": cycle_days,
                "text": (f"runs at {util * 100:.0f}% of full speed"
                         + (f": one {cycle_days:g}-day load fills its {cap:,.0f} m³" if storage_bound else "")
                         + f". Stocked, the plants finish it in about {busy:.1f} days, then wait.")}
    return {"capacity_m3": round(cap), "in_m3_day": round(in_m3, 1), "out_m3_day": round(out_m3, 1),
            "fill_days": None if fill is None else round(fill, 1),
            "visit_every_days": None if visit is None else round(visit, 1), "reason": reason,
            "restart_every_days": restart,
            "restock": {n: round(q * visit) for n, q in (col.get("in_per_day") or {}).items()} if visit else {},
            "pace": pace, "issues": issues}


def feeds_text(character: str, product: str) -> str:
    return f"feeds {character}’s {product} factory"


def _set_visit(u: dict, every: float, why: str, in_per_day: Optional[dict] = None) -> None:
    """A colony's visit brought forward to `every` days because of the factory it feeds (`why`)."""
    u["visit_every_days"] = round(every, 1)
    u["why"] = why
    if in_per_day is not None:
        u["restock"] = {n: round(q * every) for n, q in in_per_day.items()} if every else {}


def align_feeders(colonies: List[dict], links: List[tuple]) -> None:
    """A colony that supplies a factory (feeder links: producer idx, consumer idx, type, units/day) is visited at
    least as often as that factory is restocked, in place: the factory only gets these inputs when the feeder is
    emptied, so a miner left for its own 60-day storage fill would idle a factory restocked every 3 days. Feeding
    several factories, the shortest restock wins; a feeder of a feeder follows down the chain. The plan's card says
    why (`why`: "feeds X's Y factory")."""
    by_idx = {c.get("idx"): c for c in colonies if c.get("upkeep")}
    fed: Dict[int, set] = defaultdict(set)
    for p, c, _t, q in links:
        if p in by_idx and c in by_idx and p != c and q > 0:
            fed[p].add(c)
    for _ in range(len(by_idx)):
        changed = False
        for p, factories in fed.items():
            u = by_idx[p]["upkeep"]
            cands = [(by_idx[c]["upkeep"].get("visit_every_days"), by_idx[c]) for c in factories]
            cands = [(d, f) for d, f in cands if d]
            if not cands:
                continue
            every, fac = min(cands, key=lambda x: (x[0], x[1].get("idx")))
            if u.get("visit_every_days") and u["visit_every_days"] <= every:
                continue
            _set_visit(u, every, feeds_text(fac.get("character", ""), fac.get("product", "")),
                       by_idx[p].get("in_per_day") if by_idx[p].get("kind") != "miner" else None)
            changed = True
        if not changed:
            break


def _extractors(pins: List[dict], now: float, idle: frozenset = frozenset()) -> List[dict]:
    """Extractor programs; `idle` pins (output not routed) still need restarts but deliver nothing."""
    out = []
    for p in pins:
        ex = p.get("extractor_details")
        if not ex:
            continue
        start, end = _ts(p.get("install_time")), _ts(p.get("expiry_time"))
        cycle = extraction.normalise_cycle_time(ex.get("cycle_time") or 0)
        per_day = 0.0
        if start and end and end > now and cycle and ex.get("qty_per_cycle") and p.get("pin_id") not in idle:
            per_day = extraction.avg_per_hour(ex["qty_per_cycle"], cycle, end - start) * 24
        out.append({"product": ex.get("product_type_id"), "per_day": per_day,
                    "hours_left": None if end is None else (end - now) / 3600,
                    "program_days": (end - start) / 86400 if start and end and end > start else None})
    return out


def _factory_name(pi: PIData, sch, n: int = 1) -> str:
    tier = pi.tier(sch.output)
    key = "basic" if tier <= 1 else ("hightech" if tier >= 4 else "advanced")
    name = R.STRUCTURE_NAMES[key]
    if n == 1:
        return name
    return name[:-1] + "ies" if name.endswith("y") else name + "s"


def route_check(pi: PIData, col: dict) -> Optional[dict]:
    """Are the colony's factories and extractors actually routed? None when the stored colony has
    no routes yet (synced before routes were kept): unknown until the next ESI refresh.

    Returns the issues plus which factory and extractor pins really run, so the measured output
    leaves out structures that can't receive their inputs or send their products anywhere."""
    routes = col.get("routes")
    if routes is None:
        return None
    pins = col.get("pins", []) or []
    ids = {p["pin_id"] for p in pins if p.get("pin_id") is not None}
    into, out_of = set(), set()     # (pin, content type) with a route arriving / leaving
    for r in routes:
        src, dst, t = r.get("source_pin_id"), r.get("destination_pin_id"), r.get("content_type_id")
        if src in ids and dst in ids and (r.get("quantity") or 0) > 0:
            into.add((dst, t))
            out_of.add((src, t))

    idle_pins, issues = set(), []
    # group identical factories so 12 unrouted ones make one issue, not twelve
    groups: Dict[int, List[dict]] = defaultdict(list)
    for p in pins:
        if p.get("schematic_id") in pi.schematics and p.get("pin_id") is not None:
            groups[p["schematic_id"]].append(p)
    for sid, group in groups.items():
        sch = pi.schematics[sid]
        product = pi.name(sch.output)
        missing_in, missing_out = defaultdict(int), 0
        for p in group:
            pid, ok = p["pin_id"], True
            for t in sch.inputs:
                if (pid, t) not in into:
                    missing_in[t] += 1
                    ok = False
            if (pid, sch.output) not in out_of:
                missing_out += 1
                ok = False
            if not ok:
                idle_pins.add(pid)
        n = len(group)

        def which(k):
            return (f"the {_factory_name(pi, sch)}" if n == 1 else
                    f"{'all ' if k == n else f'{k} of '}{n} {_factory_name(pi, sch, n)}") + f" making {product}"
        for t, k in missing_in.items():
            issues.append(f"{pi.name(t)} isn't routed into {which(k)}.")
        if missing_out:
            issues.append(f"{product} isn't routed out of {which(missing_out)} to storage, a launchpad or "
                          "another factory.")

    unrouted = defaultdict(int)
    for p in pins:
        ex = p.get("extractor_details")
        if ex and p.get("pin_id") is not None and ex.get("product_type_id") \
                and (p["pin_id"], ex["product_type_id"]) not in out_of:
            unrouted[ex["product_type_id"]] += 1
            idle_pins.add(p["pin_id"])
    for t, k in unrouted.items():
        what = "an extractor" if k == 1 else f"{k} extractors"
        issues.append(f"{pi.name(t)} from {what} isn't routed anywhere: the extracted product is lost.")
    return {"issues": issues, "idle_pins": idle_pins}


def _buffers(pins: List[dict], routes: Optional[List[dict]]) -> List[dict]:
    """The launchpads, storage facilities and command centers that buffer the colony's flows.

    With routes known, only storage that a route actually starts or ends at counts: a command
    center or a spare launchpad nobody routed to can't take inputs in or products out (#406).
    Without routes (stored before routes were synced), every launchpad and storage facility counts,
    and the command center only when there is nothing else."""
    store = [p for p in pins if R.storage_kind(p.get("type_id"))]
    if routes is not None:
        on_route = {r.get(k) for r in routes if (r.get("quantity") or 0) > 0
                    for k in ("source_pin_id", "destination_pin_id")}
        return [p for p in store if p.get("pin_id") in on_route]
    return [p for p in store if R.storage_kind(p.get("type_id")) != "cc"] or store


def _run_chain(pi: PIData, schems: Dict[int, int], need: Dict[int, float], base: Dict[int, float],
               imports: Dict[int, float], stocked) -> tuple:
    """Run the colony's factories from low to high tier: local inputs are shared, imported ones
    only flow when `stocked(type)` says so. Returns (produced, consumed) per day."""
    produced, consumed = defaultdict(float, base), defaultdict(float)
    for sid in sorted(schems, key=lambda s: pi.tier(pi.schematics[s].output)):
        sch, n = pi.schematics[sid], schems[sid]
        f = 1.0
        for t in sch.inputs:
            if t in imports:
                f = min(f, 1.0 if stocked(t) else 0.0)
            elif need[t]:
                f = min(f, produced[t] / need[t])
        f = max(0.0, min(1.0, f))
        for t, q in sch.per_hour_in().items():
            consumed[t] += q * 24 * n * f
        produced[sch.output] += sch.per_hour_out() * 24 * n * f
    return produced, consumed


def _exports(produced, consumed) -> Dict[int, float]:
    return {t: produced[t] - consumed[t] for t in produced if produced[t] - consumed[t] > 0.01}


def _run_down(pi: PIData, schems: Dict[int, int], need: Dict[int, float], base: Dict[int, float],
              imports: Dict[int, float], stock: Dict[int, float], days: float) -> tuple:
    """Run the colony forward `days` from its snapshot: (imported stock left, exports made, imports used), per type.

    A factory only starts a cycle with every input of its batch there, so once one imported input runs out the
    factories that need it stop taking the others too: 12,000 Industrial Fibers and 6,000 Silicon at 11,520/day
    each leave 6,000 Industrial Fibers, not 2,400. Other factories keep running on what they still have."""
    left = {t: max(0.0, float(stock.get(t, 0.0))) for t in imports}
    made, used = defaultdict(float), defaultdict(float)
    rest = max(0.0, days)
    for _ in range(len(imports) + 1):
        if rest <= 0:
            break
        produced, consumed = _run_chain(pi, schems, need, base, imports, lambda t: left[t] > 0)
        rates = {t: consumed[t] for t in imports if consumed[t] > 0}
        step = min([left[t] / q for t, q in rates.items()] + [rest])
        for t, q in rates.items():
            used[t] += min(left[t], q * step)
            left[t] = 0.0 if q * step >= left[t] * (1 - 1e-9) else left[t] - q * step
        for t, q in _exports(produced, consumed).items():
            made[t] += q * step
        rest -= step
    return left, made, used


def colony_upkeep(pi: PIData, col: dict, plan_col: Optional[dict], now: float) -> dict:
    """Measured flows, projected stock and the next visit for one synced colony.

    Space is the storage on the colony's routes. The restock to bring is sized so one load fits it
    at full speed: it tops each input up (stock already there counts), assumes the products on the
    storage leave on the same visit, and leaves room for what the plants make while they use the
    load (`load_m3`)."""
    pins = col.get("pins", [])
    updated = _ts(col.get("last_update"))
    age_days = max(0.0, (now - updated) / 86400) if updated else 0.0

    # what the routed structures consume and make at full speed
    routing = route_check(pi, col)
    idle = frozenset(routing["idle_pins"]) if routing else frozenset()
    extractors = _extractors(pins, now, idle)
    schems = defaultdict(int)
    for p in pins:
        if p.get("schematic_id") in pi.schematics and p.get("pin_id") not in idle:
            schems[p["schematic_id"]] += 1
    need = defaultdict(float)
    for sid, n in schems.items():
        for t, q in pi.schematics[sid].per_hour_in().items():
            need[t] += q * 24 * n
    mined = defaultdict(float)
    for e in extractors:
        if e["product"]:
            mined[e["product"]] += e["per_day"]
    local = set(mined) | {pi.schematics[sid].output for sid in schems}
    imports = {t: q for t, q in need.items() if t not in local}

    # storage space on the routes and what's in it
    stock = defaultdict(float)
    for p in pins:
        for c in p.get("contents", []) or []:
            stock[c["type_id"]] += c["amount"]
    buffers = _buffers(pins, col.get("routes"))
    recognised = any(R.storage_kind(p.get("type_id")) for p in pins)
    cap = sum(R.STORAGE_M3[R.storage_kind(p.get("type_id"))] for p in buffers)
    held = defaultdict(float)     # what sits in that storage, per type
    for p in buffers if recognised else [p for p in pins if not p.get("type_id") and not p.get("schematic_id")
                                         and not p.get("extractor_details")]:
        for c in p.get("contents", []) or []:
            held[c["type_id"]] += c["amount"]
    used = _m3(pi, held)
    # since the snapshot, products kept arriving and inputs kept leaving, until the first input a factory needs ran out
    stock_now, made, spent = _run_down(pi, schems, need, mined, imports, stock, age_days if updated else 0.0)

    produced, consumed = _run_chain(pi, schems, need, mined, imports, lambda t: stock_now[t] > 0)
    exports = _exports(produced, consumed)
    full = _exports(*_run_chain(pi, schems, need, mined, imports, lambda t: True))   # fully stocked

    in_m3, out_m3, full_out_m3 = _m3(pi, imports), _m3(pi, exports), _m3(pi, full)
    used += _m3(pi, made) - _m3(pi, spent)
    used = max(0.0, min(cap, used) if recognised else used)

    # what a visit takes away (products) and what stays (inputs, anything else)
    products = set(full) | set(exports)
    pickup = min(used, _m3(pi, {t: q for t, q in held.items() if t in products}) + _m3(pi, made))
    inputs_now = sum(min(stock_now[t], held.get(t, 0.0)) * pi.volume(t) for t in imports)
    other = max(0.0, used - pickup - inputs_now)
    free = max(0.0, cap - other)
    flow = max(in_m3, full_out_m3)
    fill = free / flow if recognised and cap > 0 and flow > 0 else None
    if fill is not None and imports:
        # an input already stocked beyond one load still takes its space
        excess = sum(max(0.0, min(stock_now[t], held.get(t, 0.0)) - q * fill) * pi.volume(t)
                     for t, q in imports.items())
        fill = max(0.0, free - excess) / flow
    programs = [e["program_days"] for e in extractors if e["program_days"]]

    events = []
    hours_left = [e["hours_left"] for e in extractors if e["hours_left"] is not None]
    if hours_left:
        events.append(("restart", min(hours_left)))
    days_left = {t: stock_now[t] / q for t, q in imports.items() if q}
    if days_left:
        events.append(("restock", min(days_left.values()) * 24))
    collect_h = max(0.0, cap - used) / out_m3 * 24 if recognised and cap > 0 and out_m3 > 0 else None
    if collect_h is not None:
        events.append(("collect", collect_h))
    reason, next_h = min(events, key=lambda e: e[1]) if events else (None, None)

    issues = []
    if not recognised and (in_m3 or out_m3):
        issues.append("Launchpad or storage not recognised in the synced structures: capacity can't be checked.")
    elif recognised and cap == 0 and (in_m3 or full_out_m3):
        issues.append("No launchpad or storage facility is on a route: nothing can be loaded into the factories "
                      "or collected from them.")
    elif recognised and cap <= R.STORAGE_M3["cc"] and (in_m3 or full_out_m3):
        issues.append("No launchpad or storage facility: only the command center's 500 m³ buffers this colony.")
    if fill is not None and fill < 1:
        issues.append(f"Space holds only {fill * 24:.0f} h of {'inputs' if in_m3 >= full_out_m3 else 'products'}: "
                      "add a launchpad or storage facility.")
    elif fill is not None and programs and not imports and fill < min(programs):
        issues.append(f"Fills in {fill:.1f} days, before the {min(programs):.1f}-day extractor program ends: "
                      "collect in between or add storage.")

    if routing:
        issues += routing["issues"]

    shortages = [{"item": pi.name(t), "type_id": t, "have": int(stock_now[t]), "need_per_day": round(q),
                  "days_left": round(days_left[t], 1)} for t, q in imports.items() if days_left.get(t, 0) < 2]

    # actual versus planned: the plan's product, or the colony's highest-tier export. A colony set up
    # for another product than the plan expects says so, rather than "0% of planned X".
    product = pi.by_name.get(plan_col["product"].lower()) if plan_col and plan_col.get("product") else None
    makes = colony_product(pi, col)
    expects = None
    if product is not None and makes is not None and makes != product and exports.get(product, 0.0) <= 0:
        expects, product = product, makes
    if product is None and exports:
        product = max(exports, key=lambda t: (pi.tier(t), exports[t]))
    planned = None
    if plan_col and product is not None and expects is None:
        planned = (plan_col.get("out_per_day") or {}).get(pi.name(product))
    actual = exports.get(product, 0.0) if product is not None else None
    pct = round(actual / planned * 100) if planned and actual is not None else None
    full_speed = full.get(product, 0.0) if product is not None else 0.0
    output = None if product is None else {
        "product": pi.name(product), "actual": round(actual or 0, 1), "planned": planned, "pct": pct,
        "full_speed": round(full_speed, 1),
        "expects": pi.name(expects) if expects is not None else None,
        "state": "soon" if expects is not None else (
            "ok" if pct is None or pct >= ON_PLAN * 100 else ("soon" if pct >= 50 else "expired"))}

    # extractors restart from anywhere: only collecting products and restocking inputs need a visit. A factory the
    # plan paces below full speed (`plan_buffer`) is restocked at the plan's rhythm: one load that fits the storage
    # lasts the plan's average days, the plants finish it early at full speed and then wait. The load is the same.
    busy = fill or None
    paced = planned / full_speed if planned and imports and full_speed > planned * 1.005 else 1.0
    every = busy / paced if busy else None
    pace = None
    if planned and full_speed > planned * 1.05 and imports and busy:
        def n(x):
            return f"{x:,.1f}".removesuffix(".0")
        pace = (f"The plan averages {n(planned)} {pi.name(product)}/day. Fully stocked, these plants make "
                f"{n(full_speed)}/day: one load that fits the storage keeps them busy {busy:.1f} days, "
                "then they wait for the next restock.")

    restock, room, capped = {}, None, False
    if busy and imports:
        restock = {t: max(0.0, q * busy - stock_now[t]) for t, q in imports.items()}
        # never more than the free space holds next to the inputs still there (products leave on the same visit)
        room = max(0.0, free - inputs_now)
        want = _m3(pi, restock)
        if want > room + 1:
            capped = True
            restock = {t: q * room / want for t, q in restock.items()}
        restock = {pi.name(t): int(q) for t, q in restock.items() if int(q) > 0}

    return {"capacity_m3": round(cap) if recognised else None, "used_m3": round(used, 1),
            "fill_pct": round(used / cap * 100) if recognised and cap else None,
            "in_m3_day": round(in_m3, 1), "out_m3_day": round(out_m3, 1),
            "full_out_m3_day": round(full_out_m3, 1),
            "fill_days": None if fill is None else round(fill, 1),
            "visit_every_days": None if every is None else round(every, 1),
            "restock": restock, "restock_m3": round(_m3(pi, {pi.by_name[k.lower()]: v for k, v in restock.items()}), 1),
            "restock_capped": capped, "restock_room_m3": None if room is None else round(room, 1), "why": None,
            "pickup_m3": round(pickup, 1) if imports and pickup >= 1 else 0,
            "pace": pace,
            "next": reason, "next_hours": None if next_h is None else round(next_h, 1), "state": _due(next_h),
            "restart_hours": round(min(hours_left), 1) if hours_left else None,
            "restock_hours": round(min(days_left.values()) * 24, 1) if days_left else None,
            "runs_out_hours": {pi.name(t): round(d * 24, 1) for t, d in days_left.items()},
            "collect_hours": None if collect_h is None else round(collect_h, 1),
            "program_days": round(min(programs), 1) if programs else None,
            "has_extractors": bool(extractors), "has_imports": bool(imports),
            "idle": bool(imports) and not exports,
            "routes_known": routing is not None,
            "route_issues": len(routing["issues"]) if routing else 0,
            "output": output, "shortages": shortages, "issues": issues,
            "last_update": updated, "stale": bool(updated and age_days * 24 > COLONY_STALE_H)}


def colony_product(pi: PIData, col: dict) -> Optional[int]:
    """What a synced colony is set up to make: its highest-tier factory output, else what its
    extractors pull (the same rule the planner uses to decide keep or rebuild)."""
    from .optimizer import existing_product   # optimizer imports this module
    return existing_product(pi, col)


def _last_shipment(characters: List[dict]) -> Optional[float]:
    """When PI products last left for the market: a courier or buyback with PI products, a PI
    sell order or a PI sale. Non-PI contracts (command centers, other goods) and starter stock
    coming in don't count."""
    locs = locations()
    seen = []
    for ch in characters:
        for c in ch.get("contracts", []):
            if pi_shipment(c, locs) or pi_buyback(c):
                seen.append(_ts(c.get("date_issued")))
        seen += [_ts(o.get("issued")) for o in ch.get("orders", []) if not o.get("is_buy_order")]
        seen += [_ts(t.get("date")) for t in (ch.get("wallet") or {}).get("sales", [])]
    seen = [t for t in seen if t]
    return max(seen) if seen else None


def _has_stock_to_ship(pi: PIData, characters: List[dict], plan: Optional[dict] = None) -> bool:
    """PI products sitting in station hangars that a market shipment would take: not the inputs the
    plan's factories still need (bought or hauled P1 waiting to go up to a factory planet)."""
    inputs = {name for c in (plan or {}).get("colonies", []) for name in (c.get("in_per_day") or {})}
    return any(pi.tier(a["type_id"]) >= 1 and a.get("flag") != "Deliveries" and (a.get("qty") or 0) > 0
               and pi.name(a["type_id"]) not in inputs
               for ch in characters for a in ch.get("assets", []))


def _feeder_visits(planned: Dict[tuple, dict], synced: Dict[tuple, dict]) -> None:
    """Operate's side of `align_feeders`, in place: a synced colony the plan says feeds a factory (`feeds`) is visited
    at least as often as that factory is restocked, and is due to be emptied when the factory is due a restock. The
    factory's rhythm is its synced row's, or the plan's while it isn't built yet."""
    factories = defaultdict(list)    # (character name, product) -> planned factories
    for key, pc in planned.items():
        if pc.get("kind") != "miner":
            factories[(pc.get("character"), pc.get("product"))].append((key, pc))
    for _ in range(len(synced)):
        changed = False
        for key, u in synced.items():
            for f in (planned.get(key) or {}).get("feeds") or []:
                for fkey, pc in factories.get((f.get("character"), f.get("product")), []):
                    if fkey == key:
                        continue
                    row = synced.get(fkey)
                    every = (row or {}).get("visit_every_days") or (pc.get("upkeep") or {}).get("visit_every_days")
                    why = feeds_text(f.get("character", ""), f.get("product", ""))
                    if every and (not u.get("visit_every_days") or every < u["visit_every_days"]):
                        u["visit_every_days"], u["why"], changed = round(every, 1), why, True
                    # due when the factory runs out of what this colony brings it (any input, for older rows)
                    due = ((row or {}).get("runs_out_hours") or {}).get(f.get("item"), (row or {}).get("restock_hours"))
                    if due is not None and (u.get("next_hours") is None or due < u["next_hours"]):
                        u.update(next="collect", next_hours=round(due, 1), state=_due(due), why=u.get("why") or why)
                        changed = True
        if not changed:
            break


def schedule(pi: PIData, s: Settings, characters: List[dict], plan: Optional[dict],
             area: Optional[dict] = None, now: Optional[float] = None) -> dict:
    """The Operate page's upkeep schedule across every character's colonies."""
    now = time.time() if now is None else now
    names = planet_names(area)
    planned = {(c.get("character_id"), c.get("planet_id")): c for c in (plan or {}).get("colonies", [])}
    rows, shortages, freshness = [], [], []
    seen: Dict[tuple, dict] = {}     # (character id, planet id) -> row, for the feeders below
    for ch in characters:
        updates = []
        for col in ch.get("colonies", []):
            pid = col["planet_id"]
            pn = colony_name(names, col)
            plan_col = planned.get((ch.get("character_id"), pid))
            u = colony_upkeep(pi, col, plan_col, now)
            if col.get("details_missing"):
                # ESI returned the colony but not its layout (#405): no visit, output or shortage conclusions
                u.update(output=None, shortages=[], issues=[], next=None, next_hours=None, state="ok",
                         restart_hours=None, restock_hours=None, runs_out_hours={}, collect_hours=None, program_days=None,
                         capacity_m3=None, fill_pct=None, fill_days=None, visit_every_days=None, restock={},
                         has_extractors=False, has_imports=False, idle=False, route_issues=0)
            u.update(details_missing=bool(col.get("details_missing")), details_stale=bool(col.get("details_stale")),
                     character=ch["name"], planet=pn["name"], system=pn["system"],
                     value_per_day=(plan_col or {}).get("value_per_day") or 0)
            rows.append(u)
            if not col.get("details_missing"):
                seen[(ch.get("character_id"), pid)] = u
            shortages += [{**x, "character": ch["name"], "planet": pn["name"], "system": pn["system"],
                           "value_per_day": u["value_per_day"]}
                          for x in u["shortages"]]
            if u["last_update"]:
                updates.append(u["last_update"])
        synced = ch.get("synced_at") or 0
        freshness.append({"character": ch["name"], "synced_at": synced,
                          "details_missing": sum(bool(c.get("details_missing")) for c in ch.get("colonies", [])),
                          "sync_stale": not synced or now - synced > SYNC_STALE_H * 3600,
                          "colony_update": min(updates) if updates else None,
                          "colony_stale": bool(updates and now - min(updates) > COLONY_STALE_H * 3600)})
    _feeder_visits(planned, seen)
    rows.sort(key=lambda r: (r["next_hours"] if r["next_hours"] is not None else 1e9))
    shortages.sort(key=lambda r: r["days_left"])

    def track(key: str, rows_in: List[dict], every_default: Optional[float] = None) -> dict:
        hrs = [r[key] for r in rows_in if r[key] is not None]
        # a factory standing idle (no inputs left) has no rhythm yet: it needs a restock, not a schedule
        every = [r["visit_every_days"] for r in rows_in if r["visit_every_days"] and not r.get("idle")]
        return {"colonies": len(rows_in), "next_hours": min(hrs) if hrs else None,
                "due": sum(1 for h in hrs if h < SOON_H), "every_days": min(every) if every else every_default}

    restarts = track("restart_hours", [r for r in rows if r["has_extractors"]])
    programs = [r["program_days"] for r in rows if r["program_days"]]
    restarts["every_days"] = min(programs) if programs else s.cycle_days
    restarts["expired"] = sum(1 for r in rows if r["restart_hours"] is not None and r["restart_hours"] <= 0)
    every_ship = float(((plan or {}).get("selling") or {}).get("every_days") or s.ship_every_days or 7)
    last = _last_shipment(characters)
    ship = {"every_days": every_ship, "last": last, "has_stock": _has_stock_to_ship(pi, characters, plan),
            "next_days": None if last is None else round(every_ship - (now - last) / 86400, 1)}
    ship["due"] = ship["has_stock"] and (last is None or ship["next_days"] <= 0)

    plan_checks = []
    for c in (plan or {}).get("colonies", []):
        b = c.get("upkeep") or plan_buffer(pi, c, s.cycle_days)
        if b["issues"]:
            plan_checks.append({"character": c.get("character"), "planet": c.get("planet"),
                                "product": c.get("product"), "issues": b["issues"]})
    return {"colonies": rows, "shortages": shortages, "freshness": freshness, "plan_checks": plan_checks,
            "tracks": {"restart": restarts,
                       "restock": track("restock_hours", [r for r in rows if r["has_imports"]]),
                       "collect": track("collect_hours", [r for r in rows if r["out_m3_day"] > 0]),
                       "ship": ship},
            "stale": any(f["sync_stale"] or f["colony_stale"] for f in freshness)}
