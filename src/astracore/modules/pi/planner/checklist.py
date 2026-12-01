"""First-build checklist for a saved plan: what to buy, where to buy it, and what to build on each planet.

Three kinds of things go into a new colony, and the checklist keeps them apart:
  * bought on the market  - one command center per planet (of that planet's type), plus an optional
                            starter stock of factory inputs. AstraCore only produces a list to paste
                            into EVE's Multibuy window; it never buys anything or places market orders.
                            Recorded factory inputs keep the plan’s source mix and unit quotes. Other
                            startup items use current quotes under the saved delivery settings.
  * upgraded in game      - the command center level, paid from the wallet in the planetary interface
                            and capped by the Command Center Upgrades skill.
  * built in game         - the template's structures, also paid from the wallet when you submit.

Only DalShooth templates are referred to (never generated); "compatibility" says whether the template
the plan picked fits that planet type and the character's command center level.
"""
from __future__ import annotations

import math
from collections import defaultdict
from itertools import combinations
from typing import Dict, List, Optional, Tuple

from . import compare, demand, haul, selling
from ..settings import hour_value
from ..static_data import pi_rules as R
from ..static_data import carrier, markets
from ..static_data.sde_loader import PIData

HUBS = (("jita", "Jita 4-4"), ("amarr", "Amarr VIII"))
LOCAL_MARKET = "Home market"
DEFAULT_SUPPLY_DAYS = 3.0
# Said once per Operate page (and once in the plan export), not on every row that involves your own trip (#370).
OWN_TRIP_NOTE = "Own-trip time, fuel and loss risk are not priced."


def buy_source(book: Optional[dict], local: bool) -> Optional[Tuple[str, float]]:
    """Where to buy an item and the lowest sell price there, when hauling can't be priced. With
    colonies in the home regions a local seller saves hauling, so it wins whenever it lists the item; otherwise
    the cheaper trade hub. (With a known courier route, `allocate` compares landed cost instead.)"""
    book = book or {}
    if local and book.get("home_sell"):
        return LOCAL_MARKET, float(book["home_sell"])
    offers = [(float(book.get(f"{k}_sell") or 0), label) for k, label in HUBS]
    offers = [o for o in offers if o[0] > 0]
    if not offers:
        return None
    price, label = min(offers)
    return label, price


# --------------------------------------------------------------------------- landed cost (price + hauling)
LABELS = {**dict(HUBS), "home": LOCAL_MARKET}
# Your own trips: valued at the plan's "an hour of my time is worth" (goal default when unset) so a far
# home-market seller doesn't win only because AstraCore can't charge you for the flight.
MIN_PER_JUMP = compare.MIN_PER_JUMP   # align, warp and gate in a hauler
DEFAULT_HOUR_ISK = 45e6            # the Balanced goal (settings.HOUR_DEFAULTS)
DST_M3 = 60_000                    # a Deep Space Transport's cargo, for the fly-it-yourself hint
COURIER_HUBS = {"jita": carrier.JITA, "amarr": carrier.AMARR}


def hauling_routes(dropoff: str, area: Optional[dict], routes: Optional[List[dict]] = None, self_haul: bool = False,
                   settings: Optional[dict] = None, plan: Optional[dict] = None) -> Dict[str, dict]:
    """How a purchase gets from each trade hub to the drop-off, per hub key:
      free      the drop-off is that hub;
      courier   a courier from the hub's station to the courier pickup nearest the drop-off. A tariff may
                list only pickup -> hub; when the reverse isn't listed, the same tariff is assumed (`approx`);
      unpriced  no courier route is known: you haul it yourself and AstraCore doesn't price that."""
    origin, origin_jumps = selling.courier_origin(dropoff, area, settings, plan) if dropoff else (None, 0)
    out: Dict[str, dict] = {}
    for key, label in HUBS:
        if dropoff and dropoff == selling.HUB_SYSTEMS[key]:
            out[key] = {"status": "free"}
            continue
        if self_haul:
            out[key] = {"status": "unpriced"}
            continue
        r = carrier.route(COURIER_HUBS[key], origin, routes) if origin else None
        approx = False
        if origin and not r:
            r = carrier.route(origin, COURIER_HUBS[key], routes)
            approx = bool(r)
        if not r or origin in selling.HUB_SYSTEMS.values():
            out[key] = {"status": "unpriced"}
            continue
        out[key] = {"status": "courier", "route": r, "approx": approx, "to": origin,
                    "carry_jumps": origin_jumps if origin != dropoff else 0}
    return out


def courier_cost(h: dict, m3: float, collateral: float) -> Tuple[float, int]:
    """Courier fee for one hub's purchases (split into several contracts above the courier's size limit)."""
    if m3 <= 0 and collateral <= 0:
        return 0.0, 0
    r = h["route"]
    n = carrier.contracts_needed(r, m3, collateral)
    return n * carrier.courier_fee(r, m3 / n, collateral / n), n


def _variable(h: dict, m3: float, collateral: float) -> float:
    return carrier.courier_variable_per_unit(h["route"], m3, collateral)


def offers(book: Optional[dict], qty: float, local: bool, estimate: Optional[float] = None) -> Dict[str, dict]:
    """Price per unit to buy `qty` at each market, walking the sell depth when it's cached.
    `short` = units the cached price levels don't cover (priced at the last level)."""
    book = book or {}
    out: Dict[str, dict] = {}
    for m in ("jita", "amarr") + (("home",) if local else ()):
        best = float(book.get(f"{m}_sell") or 0)
        if best <= 0:
            continue
        unit, short = best, 0
        levels = book.get(f"{m}_sell_depth")
        if levels and qty > 0:
            f = demand.fill(levels, qty)
            if f["filled"]:
                unit = (f["gross"] + f["short"] * (f["worst_price"] or best)) / qty
                short = int(f["short"])
        out[m] = {"unit": unit, "short": short, "estimated": False}
    if not out and estimate:
        out["jita"] = {"unit": float(estimate), "short": 0, "estimated": True}
    return out


def _own_trips(h: dict, m3: float) -> int:
    """Round trips of your own to carry `m3` from an unpriced hub."""
    load = float(h.get("load_m3") or 0) or haul.TRIP_CAPACITY_M3
    return math.ceil(m3 / load) if m3 > 0 else 0


def _trip_isk(lines: List[dict], choice: Dict[str, Optional[str]], hauls: Dict[str, dict],
              base: Dict[str, Tuple[float, float]]) -> float:
    """What your own trips to unpriced hubs cost: only the trips the chosen lines add to what `base` already
    carries there (the command centers' trip takes the starter stock along)."""
    total = 0.0
    for m, h in hauls.items():
        if h["status"] != "unpriced" or h.get("trip_isk") is None:
            continue
        chosen = [ln for ln in lines if choice.get(ln["key"]) == m]
        if not chosen:
            continue
        m3 = sum(ln["qty"] * ln["vol"] for ln in chosen)
        b_m3 = base.get(m, (0.0, 0.0))[0]
        trips = _own_trips(h, b_m3 + m3) - _own_trips(h, b_m3) if b_m3 else max(1, _own_trips(h, m3))
        total += trips * float(h["trip_isk"])
    return total


def allocate(lines: List[dict], hauls: Dict[str, dict], base: Optional[Dict[str, Tuple[float, float]]] = None):
    """Pick a market per line for the lowest landed cost: goods + courier fees, minimum fee included.
    Every combination of courier hubs is tried (two hubs: four cases), so a handful of command centers
    doesn't pay a 10M minimum fee to save a few ISK each. `base` = (m3, collateral) per hub already in a
    contract or on a trip (the command centers, when pricing the optional starter stock): only the extra counts.
    A hub with no courier route (`unpriced`) is never free once it carries a `trip_isk` (#543): buying there costs
    your own round trip, so it only wins when the saving pays for that trip.
    Returns ({line key: market or None}, {hub: contract})."""
    base = base or {}
    couriers = [k for k, h in hauls.items()
                if h["status"] == "courier" or (h["status"] == "unpriced" and h.get("trip_isk") is not None)]
    best = None
    for n in range(len(couriers) + 1):
        for used in combinations(couriers, n):
            choice, ok = {}, True
            for ln in lines:
                cands = {}
                for m, o in ln["offers"].items():
                    status = "home" if m == "home" else hauls.get(m, {}).get("status", "unpriced")
                    if status == "courier":
                        if m not in used:
                            continue
                        cands[m] = o["unit"] + _variable(hauls[m], ln["vol"], o["unit"])
                    elif status == "unpriced" and "home" in ln["offers"]:
                        continue          # a home-market seller saves a haul we can't price
                    elif status == "unpriced" and m in couriers and m not in used:
                        continue          # this case makes no trip there
                    elif status == "home":
                        trip = ln.get("trip")
                        cands[m] = o["unit"] + (trip["isk"] / ln["qty"] if trip and ln["qty"] else 0.0)
                    else:
                        cands[m] = o["unit"]
                priced = any(m != "home" and hauls.get(m, {}).get("status") in ("courier", "free")
                             for m in ln["offers"])
                outside = not ln.get("trip") and bool((ln.get("pickup") or {}).get("system"))
                if "home" in cands and outside and priced:
                    del cands["home"]    # a seller known to be outside your area doesn't beat a priced option
                if not cands and ln["offers"]:
                    ok = False
                    break
                choice[ln["key"]] = min(cands, key=lambda m: (cands[m], m != "home")) if cands else None
            if not ok:
                continue
            contracts = _contracts(lines, choice, hauls, base)
            total = sum(ln["qty"] * ln["offers"][choice[ln["key"]]]["unit"] for ln in lines if choice[ln["key"]])
            total += sum((ln.get("trip") or {}).get("isk", 0) for ln in lines if choice[ln["key"]] == "home")
            total += sum(c["fee"] for c in contracts.values())
            total += _trip_isk(lines, choice, hauls, base)
            if best is None or total < best[0] - 0.5:
                best = (total, choice, contracts)
    return (best[1], best[2]) if best else ({ln["key"]: None for ln in lines}, {})


def _contracts(lines: List[dict], choice: Dict[str, Optional[str]], hauls: Dict[str, dict],
               base: Dict[str, Tuple[float, float]]) -> Dict[str, dict]:
    agg: Dict[str, dict] = {}
    for ln in lines:
        m = choice.get(ln["key"])
        if m in hauls and hauls[m]["status"] == "courier":
            a = agg.setdefault(m, {"m3": 0.0, "collateral": 0.0, "lines": []})
            a["m3"] += ln["qty"] * ln["vol"]
            a["collateral"] += ln["qty"] * ln["offers"][m]["unit"]
            a["lines"].append(ln["key"])
    for m, a in agg.items():
        b_m3, b_coll = base.get(m, (0.0, 0.0))
        fee, n = courier_cost(hauls[m], b_m3 + a["m3"], b_coll + a["collateral"])
        a["fee"] = fee - courier_cost(hauls[m], b_m3, b_coll)[0]
        a["contracts"] = n
        a["shared"] = bool(b_m3 or b_coll)
    return agg


def _pickup(book: Optional[dict], area: Optional[dict], dropoff: str, qty: float, dist: dict) -> dict:
    """Where the cheapest home-market seller is: NPC station by name, a player structure by its system,
    and jumps from the drop-off when that system is in your area."""
    at = (book or {}).get("home_sell_at") or {}
    if not at:
        return {"text": "location not cached yet: refresh prices", "jumps": None}
    sid = at.get("system_id")
    system = at.get("system") or ((area or {}).get("systems", {}).get(str(sid)) or {}).get("name")
    if "start" not in dist and area and dropoff:
        from ..intel import area as area_mod
        start = area_mod.system_by_name(area, dropoff)
        dist["start"] = area_mod.jumps_from(area, start["system_id"]) if start else {}
    jumps = dist.get("start", {}).get(sid)
    place = at.get("station") or (f"a player structure in {system}" if at.get("structure") and system
                                  else system or "an unnamed location")
    text = place
    if jumps is not None:
        text += f" ({jumps} jump{'s' if jumps != 1 else ''} from {dropoff})" if jumps else f" (in {dropoff})"
    elif system:
        text += " (outside your area: check the route)"
    units = int(at.get("units") or 0)
    partial = bool(units and units < qty)
    if partial:
        text += f"; only {units:,} at that price there, the rest is elsewhere in {markets.home_label()}"
    return {"text": text, "station": at.get("station"), "system": system, "jumps": jumps,
            "units": units, "partial": partial}


def own_trip(jumps: Optional[int], m3: float, hour_isk: float) -> Optional[dict]:
    """Your own round trip to a seller `jumps` away and back, in minutes and in ISK at your hour value."""
    if jumps is None:
        return None
    minutes = 2 * jumps * MIN_PER_JUMP + m3 / 60_000 * compare.MIN_PER_60K_M3
    return {"jumps": jumps, "minutes": round(minutes, 1), "isk": round(minutes / 60 * max(0.0, hour_isk))}


def _whole_shares(total: int, weights: List[float]) -> List[int]:
    """Allocate whole units or ISK without losing the rounding remainder."""
    if not weights:
        return []
    weight_sum = sum(weights)
    exact = [total * weight / weight_sum for weight in weights] if weight_sum else [total / len(weights)] * len(weights)
    shares = [math.floor(value) for value in exact]
    order = sorted(range(len(weights)), key=lambda i: exact[i] - shares[i], reverse=True)
    for index in order[:total - sum(shares)]:
        shares[index] += 1
    return shares


def purchases(pi: PIData, cc_count: Dict[str, int], supply_need: Dict[str, float],
              books: Dict[int, dict], local: bool, dropoff: str, area: Optional[dict],
              routes: Optional[List[dict]] = None, hour_isk: float = DEFAULT_HOUR_ISK,
              settings: Optional[dict] = None, plan: Optional[dict] = None) -> dict:
    """What to buy where, at the lowest landed cost. The command centers are priced first; the
    optional starter stock then only adds what it costs on top of the same courier contracts.
    A home-market seller is compared including your own trip there, valued at `hour_isk`."""
    if settings is not None:
        enabled = {m for m, flag in (("jita", "use_jita"), ("amarr", "use_amarr"), ("home", "use_local"))
                   if settings.get(flag, True)}
        books = {tid: {k: v for k, v in book.items() if k.split("_", 1)[0] in enabled}
                 for tid, book in books.items()}
    hauls = hauling_routes(dropoff, area, routes, self_haul=settings is not None and settings.get("use_self_haul") is not False,
                           settings=settings, plan=plan)
    trips = haul.trip_isk(settings, dropoff)
    for key, h in hauls.items():
        if h["status"] == "unpriced":
            # your own round trip from the drop-off to that hub, as the solve charges it (#543): never free
            h.update(trip_isk=round(trips.get(key) or 0.0), load_m3=haul.capacity_m3(settings))
    dist: dict = {}
    cc_lines = []
    for ptype, qty in sorted(cc_count.items()):
        tid = R.COMMAND_CENTER_TYPES.get(ptype)
        cc_lines.append({"key": f"{ptype} Command Center", "qty": qty, "vol": R.COMMAND_CENTER_M3,
                         "type_id": tid, "planet_type": ptype, "book": books.get(tid) if tid else None,
                         "offers": offers(books.get(tid) if tid else None, qty, local,
                                          estimate=R.COMMAND_CENTER_ISK_ESTIMATE)})
    st_lines = []
    for item, qty in sorted(supply_need.items()):
        tid = pi.by_name.get(item.lower())
        st_lines.append({"key": item, "qty": int(qty), "vol": pi.volume(tid) if tid else 0.0, "type_id": tid,
                         "book": books.get(tid), "offers": offers(books.get(tid), qty, local)})
    for ln in cc_lines + st_lines:
        if "home" in ln["offers"]:
            ln["pickup"] = _pickup(ln["book"], area, dropoff, ln["qty"], dist)
            ln["trip"] = own_trip(ln["pickup"].get("jumps"), ln["qty"] * ln["vol"], hour_isk)
    cc_choice, cc_contracts = allocate(cc_lines, hauls)
    base = {m: (c["m3"], c["collateral"]) for m, c in cc_contracts.items()}
    for m, h in hauls.items():         # the command centers' own trip there: the starter stock rides along
        m3 = sum(ln["qty"] * ln["vol"] for ln in cc_lines if cc_choice.get(ln["key"]) == m)
        if h["status"] == "unpriced" and m3:
            base[m] = (m3, 0.0)
    st_choice, st_contracts = allocate(st_lines, hauls, base)

    def rows(lines, choice, contracts):
        freight = {}
        for market, contract in contracts.items():
            items = [line for line in lines if line["key"] in contract["lines"]]
            weights = [_variable(hauls[market], line["qty"] * line["vol"],
                                 line["qty"] * line["offers"][market]["unit"]) for line in items]
            if not sum(weights):
                weights = [line["qty"] * line["offers"][market]["unit"] for line in items]
            amounts = _whole_shares(round(contract["fee"]), weights)
            freight.update({line["key"]: amount for line, amount in zip(items, amounts)})
        out = []
        for ln in lines:
            m = choice.get(ln["key"])
            o = ln["offers"].get(m) if m else None
            unit = o["unit"] if o else 0.0
            isk = unit * ln["qty"]
            haul, haul_note = 0.0, None
            h = hauls.get(m) if m else None
            if h and h["status"] == "courier":
                haul = freight[ln["key"]]
                haul_note = "courier" + (", tariff assumed from the reverse route" if h["approx"] else "")
            elif h and h["status"] == "unpriced":
                haul_note = ("Delivery not recorded; transport costs unknown."
                             if settings is not None and "use_self_haul" not in settings else
                             "haul it yourself (not priced)")
            elif h and h["status"] == "free":
                haul_note = "no hauling: your drop-off is here"
            pickup = ln.get("pickup") if m == "home" else None
            trip = ln.get("trip") if m == "home" else None
            if m == "home":
                haul_note = (f"your trip: {trip['jumps']} jump{'s' if trip['jumps'] != 1 else ''} each way, "
                             f"≈ {trip['minutes']:g} min" if trip and trip["jumps"]
                             else f"pick it up yourself in {markets.home_label()}")
            out.append({"key": ln["key"], "qty": ln["qty"], "where": LABELS[m] if m else None, "market": m,
                        "unit_isk": round(unit), "isk": round(isk), "haul_isk": round(haul),
                        "landed_isk": round(isk + haul), "haul_note": haul_note, "pickup": pickup, "trip": trip,
                        "estimated": bool(o and o["estimated"]), "short": o["short"] if o else 0,
                        "m3": ln["qty"] * ln["vol"]})
        return out

    def summary(contracts, section):
        out = []
        for m, c in sorted(contracts.items()):
            h = hauls[m]
            r = h["route"]
            out.append({"section": section, "from": LABELS[m], "to": h["to"], "m3": round(c["m3"]),
                        "collateral": round(c["collateral"]), "fee": round(c["fee"]), "contracts": c["contracts"],
                        "shared": c["shared"], "approx": h["approx"], "carry_jumps": h["carry_jumps"],
                        "provider": carrier.route_provider(r).name if carrier.route_provider(r) else "",
                        "provider_site": carrier.route_provider(r).site if carrier.route_provider(r) else "",
                        # a minimum fee above the goods' value: worth knowing you could fly it yourself
                        "self_haul_trips": math.ceil(c["m3"] / DST_M3) if c["fee"] > c["collateral"] else 0,
                        "tariff": carrier.tariff_text(r), "items": c["lines"]})
        return out

    return {"hauls": hauls, "cc": rows(cc_lines, cc_choice, cc_contracts),
            "stock": rows(st_lines, st_choice, st_contracts),
            "contracts": summary(cc_contracts, "command_centers") + summary(st_contracts, "starter_stock")}


def plan_input_rows(pi: PIData, need: Dict[str, float], bought: List[dict], dropoff: str,
                    plan: Optional[dict] = None) -> Tuple[List[dict], List[str]]:
    """Scale recorded source quantities, not courier contracts, to a restock or starter-stock list. A courier
    delivers to the pickup the solved `plan` ships from (`selling.plan_origin`), which the row then names.

    Saved unit costs are historical planning assumptions. Older courier quotes lack a goods/freight split;
    keep that combined amount rather than inventing components or repricing the saved plan.
    """
    rows, unresolved = [], []
    origin, jumps = selling.plan_origin(plan, dropoff) or (None, 0)
    staged = {"system": origin, "jumps": jumps,
              "text": f"courier to {origin}, carry it {jumps} jump{'s' if jumps != 1 else ''} home"} \
        if origin and origin != dropoff else None
    for item, total in need.items():
        planned = next((r for r in bought if r.get("item") == item), {})
        sources = [src for src in planned.get("sources") or [] if src.get("units_per_day", 0) > 0]
        if (not sources or any(src.get("channel") not in selling.BUY_LABELS or
                               src.get("isk_per_unit") is None for src in sources)):
            unresolved.append(item)
            continue
        quantities = _whole_shares(math.ceil(total), [src["units_per_day"] for src in sources])
        for src, qty in zip(sources, quantities):
            if not qty:
                continue
            channel = src["channel"]
            market = "home" if channel.startswith("local") else channel.split("_", 1)[0]
            own = channel.endswith("_self")
            free = market == "home" or dropoff == selling.HUB_SYSTEMS.get(market)
            unit = float(src["isk_per_unit"])
            goods_unit = src.get("goods_isk_per_unit")
            if goods_unit is None and (own or free):
                goods_unit = unit
            freight_unit = None if goods_unit is None else max(0.0, unit - goods_unit)
            total_isk = round(unit * qty)
            goods = None if goods_unit is None else round(goods_unit * qty)
            freight = None if freight_unit is None else total_isk - goods
            # `haul_note` says how it travels in a few words (the shopping list's hauling column); `note` keeps the
            # caveats (its notes column, #543).
            if own:
                haul_note, note = "Own hauling (not priced).", ""
            elif market == "home":
                haul_note, note = "Home-market pickup.", "Confirm seller location and access."
            elif free:
                haul_note, note = "No transport: the drop-off is this trade hub.", ""
            else:
                haul_note = "Courier delivery assumed."
                note = ("Saved unit allowance, not a current contract quote. "
                        "Confirm minimum fees and cargo limits before contracting.")
            if freight is None:
                note = (note + " Goods and freight are combined in this older quote.").strip()
            rows.append({"key": item, "qty": qty, "market": market, "channel": channel,
                         "where": LABELS[market] + (" · buy order" if "_order" in channel else ""),
                         "unit_isk": round(unit, 2), "isk": goods if goods is not None else total_isk,
                         "goods_isk": goods, "haul_isk": freight or 0, "landed_isk": total_isk,
                         "haul_note": haul_note, "note": note or None, "combined_quote": goods is None,
                         "plan_quote": True,
                         "pickup": staged if not (own or free) else None, "trip": None, "estimated": False,
                         "short": 0, "m3": qty * pi.volume(planned.get("type_id") or pi.by_name.get(item.lower()))})
    return rows, unresolved


def courier_round_fees(rows: List[dict], plan: Optional[dict], dropoff: str,
                       routes: Optional[List[dict]] = None) -> List[dict]:
    """Price the freight of one buying round (`plan_input_rows`) with what the courier really charges for the batch
    shipped, in place: the route's fee for the round's m³ and goods value, its minimum fee per contract included,
    shared over the rows by volume. The saved per-unit allowance only carries the per-m³ part, so a small round on a
    route with a 5M minimum fee looked cheaper than it is. Rows whose older quote combines goods and freight, and
    rows nothing is couriered for, keep what they have. Returns one line per courier batch."""
    groups: Dict[str, List[dict]] = defaultdict(list)    # hub -> its couriered rows (instant buys and buy orders)
    for row in rows:
        channel = row.get("channel") or ""
        if (row.get("plan_quote") and row.get("goods_isk") is not None and row.get("m3")
                and not channel.endswith("_self") and row.get("market") in ("jita", "amarr")):
            groups[row["market"]].append(row)
    out = []
    for hub, members in sorted(groups.items()):
        r = selling.input_route(members[0]["channel"], plan, dropoff, routes)
        if not r:
            continue
        m3 = sum(row["m3"] for row in members)
        value = sum(row["goods_isk"] for row in members)
        fee = carrier.shipment_fee(r, m3, value)
        n = carrier.contracts_needed(r, m3, value)
        p = carrier.route_provider(r)
        floor = bool(r.get("min_fee")) and fee <= n * float(r["min_fee"]) + 0.5
        given = 0
        for i, row in enumerate(members):
            share = fee - given if i == len(members) - 1 else round(fee * row["m3"] / m3)
            given += share
            row["haul_isk"] = share
            row["landed_isk"] = row["goods_isk"] + share
            row["haul_note"] = (f"{p.name if p else 'The courier'}’s fee for this round’s {m3:,.0f} m³ from "
                                f"{LABELS.get(hub, hub)}" + (", its minimum fee" if floor else "")
                                + f", shared by volume. Confirm the fee and cargo limits before contracting.")
        out.append({"provider": p.name if p else "the courier", "market": LABELS.get(hub, hub),
                    "to": r.get("dest"), "m3": round(m3, 1), "fee": round(fee), "contracts": n,
                    "minimum": floor, "frequency": (r.get("frequency") or "").lower()})
    return out


def _compat(col: dict, tpl: Optional[dict], skill: int) -> dict:
    """Does the plan's DalShooth template fit this planet and this character?"""
    min_ccu = int(col.get("min_ccu") or 0)
    tpl_lvl = int((tpl or {}).get("ccu_level") or 0)
    target = max(min_ccu, min(tpl_lvl, skill))   # the level the template was saved at, if trained
    tpl_type = R.PLANET_TYPES.get((tpl or {}).get("planet_type_id"))
    if tpl is None:
        return {"status": "bad", "target": min_ccu, "label": "Template missing",
                "text": "This template is no longer in DalShooth/EVE_PI_Templates. Make a new plan."}
    if col.get("tier") == 4 and col.get("planet_type") not in R.HIGH_TECH_PLANETS:
        return {"status": "bad", "target": target, "label": "Wrong planet type",
                "text": "High-Tech Production Plants only exist on Barren and Temperate planets."}
    if skill < min_ccu:
        return {"status": "bad", "target": min_ccu, "label": "Train first",
                "text": f"Needs Command Center Upgrades {min_ccu}; {col['character']} has {skill}."}
    notes = []
    if tpl_type and col.get("planet_type") and tpl_type != col["planet_type"]:
        notes.append(f"Saved on a {tpl_type} planet: apply it here and check that every structure lands.")
    if tpl_lvl > skill:
        notes.append(f"Saved with a level {tpl_lvl} command center; the structures fit level {min_ccu} on paper.")
    if notes:
        return {"status": "warn", "target": target, "label": "Check in game", "text": " ".join(notes)}
    return {"status": "ok", "target": target, "label": "Fits",
            "text": f"Fits a {col.get('planet_type') or 'this'} planet at command center level {target}."}


def _structures(layout: dict) -> List[dict]:
    rows = []
    for key, name in R.STRUCTURE_NAMES.items():
        n = int(layout.get(key) or 0)
        if n:
            rows.append({"name": name, "count": n, "isk": n * R.STRUCTURE_ISK[key]})
    return rows


def _steps(col: dict, compat: dict, upgrade: dict, structures: List[dict], supplies: Dict[str, int],
           cycle_days: float) -> List[str]:
    steps = []
    if col["action"] == "rebuild":
        steps.append(f"Empty the launchpad and storage on {col['planet']}, then decommission the old structures "
                     f"(keep the command center).")
    else:
        ptype = col["planet_type"]
        article = "an" if str(ptype)[:1].upper() in "AEIOU" else "a"
        steps.append(f"Fly to {col['system']} with {article} {ptype} Command Center in your cargo and "
                     f"place it on {col['planet']}.")
    if upgrade["isk"]:
        steps.append(f"Upgrade the command center from level {upgrade['from']} to {upgrade['to']} in the "
                     f"planetary interface.")
    built = ", ".join(f"{s['count']}× {s['name']}" for s in structures)
    steps.append(f"Apply the template “{col['template']}”" + (f" ({built})" if built else "")
                 + " and check that every structure lands before you submit.")
    if col["kind"] == "miner":
        what = ", ".join(col.get("p0") or []) or "the resource"
        steps.append(f"Put the extractor heads on the best {what} hotspot and start a "
                     f"{cycle_days:g}-day program.")
    else:
        steps.append(f"Check that every factory is set to {col['product']} and routed from the launchpad.")
        if supplies:
            # In game the launchpad only exists once the layout is submitted: submit first, then import (#543).
            items = ", ".join(f"{q:,} {k}" for k, q in sorted(supplies.items()))
            steps.append("Submit the colony layout.")
            steps.append(f"Import the starter stock ({items}) through the customs office to the launchpad, then "
                         f"refresh AstraCore so Operate can see the colony.")
            return steps
    steps.append("Submit, then refresh AstraCore so Operate can see the colony.")
    return steps


def generic_steps(new: bool, rebuild: bool, miners: bool, factories: bool) -> List[str]:
    """The build steps every planet shares, said once above the per-planet rows (#370).
    Each row then only gives what differs: template, fit, resource, program length, level and cost."""
    steps = []
    if new:
        steps.append("New colony: fly to the planet's system with a Command Center of that planet's type in your "
                     "cargo and place it.")
    if rebuild:
        steps.append("Rebuild: empty the launchpad and storage, then decommission the old structures "
                     "(keep the command center).")
    steps.append("Upgrade the command center to the level shown for the planet, in the planetary interface.")
    steps.append("Apply the planet's DalShooth template and check that every structure lands before you submit.")
    if miners:
        steps.append("Extractor colony: put the extractor heads on the best hotspot for the resource shown and "
                     "start a program of the length shown.")
    if factories:
        steps.append("Factory colony: check that every factory is set to the product shown and routed from the "
                     "launchpad.")
    steps.append("Submit, then refresh AstraCore so Operate can see the colony.")
    if factories:
        # the launchpad takes imports only once the colony is submitted (#543)
        steps.append("Factory colony: after you submit, import any starter stock through the customs office to the "
                     "launchpad.")
    return steps


def build(pi: PIData, plan: dict, characters: List[dict], books: Dict[int, dict], templates: List[dict],
          settings: Optional[dict] = None, local: bool = False,
          planet_names: Optional[Dict[int, dict]] = None, area: Optional[dict] = None,
          courier_routes: Optional[List[dict]] = None) -> Optional[dict]:
    """The checklist for the colonies a saved plan still needs (action new or rebuild).
    `plan` should already reflect what was built since it was saved (service.progress_against).
    `area` (systems and gates) finds the courier's pickup and the jumps to a home-market seller; `courier_routes` = courier tariffs."""
    if not plan or "colonies" not in plan:
        return None
    settings = settings or {}
    cycle_days = float(settings.get("cycle_days") or DEFAULT_SUPPLY_DAYS)
    tpl_by_file = {t.get("file"): t for t in templates or []}
    chars = {c["character_id"]: c for c in characters}
    names = planet_names or {}

    cc_count: Dict[str, int] = defaultdict(int)
    supply_need: Dict[str, float] = defaultdict(float)
    supply_for: Dict[str, List[str]] = defaultdict(list)
    per_char: Dict[int, dict] = {}
    upgrades_isk = structures_isk = 0
    blocked = warned = 0

    todo = [c for c in plan["colonies"] if c.get("action") in ("new", "rebuild")]
    for col in todo:
        ch = chars.get(col["character_id"], {})
        skill = int(ch.get("ccu_level", 0) or 0)
        tpl = tpl_by_file.get(col.get("template_file"))
        compat = _compat(col, tpl, skill)
        blocked += compat["status"] == "bad"
        warned += compat["status"] == "warn"
        current = 0
        if col["action"] == "rebuild":
            current = next((int(x.get("upgrade_level") or 0) for x in ch.get("colonies", [])
                            if x.get("planet_id") == col["planet_id"]), 0)
        else:
            cc_count[col["planet_type"]] += 1
        upgrade = {"from": current, "to": max(current, compat["target"]),
                   "isk": R.upgrade_isk(current, compat["target"])}
        structures = _structures(col.get("layout") or {})
        supplies = {k: int(math.ceil(v * cycle_days)) for k, v in (col.get("in_per_day") or {}).items() if v > 0}
        for k, q in supplies.items():
            supply_need[k] += q
            supply_for[k].append(col["planet"])
        build_isk = upgrade["isk"] + sum(s["isk"] for s in structures)
        upgrades_isk += upgrade["isk"]
        structures_isk += sum(s["isk"] for s in structures)
        entry = per_char.setdefault(col["character_id"], {
            "character_id": col["character_id"], "name": col["character"], "ccu_skill": skill,
            "planets": [], "removals": [], "command_centers": defaultdict(int), "isk": 0})
        if col["action"] == "new":
            entry["command_centers"][col["planet_type"]] += 1
        entry["isk"] += build_isk
        entry["planets"].append({
            "planet": col["planet"], "planet_type": col["planet_type"], "system": col["system"],
            "action": col["action"], "kind": col["kind"], "product": col["product"], "tier": col.get("tier"),
            "template": col["template"], "template_url": col.get("template_url"),
            "compat": compat, "upgrade": upgrade, "structures": structures, "supplies": supplies,
            "build_isk": build_isk, "p0": list(col.get("p0") or []),
            "program_days": cycle_days if col["kind"] == "miner" else None,
            "steps": _steps(col, compat, upgrade, structures, supplies, cycle_days)})

    if not todo:
        return {"todo": 0}

    # visit planets in each character's pickup-route order, systems first
    routes = {c["character_id"]: (c.get("route") or {}).get("order") or [] for c in plan.get("characters", [])}
    for cid, entry in per_char.items():
        order = {s: i for i, s in enumerate(routes.get(cid, []))}
        entry["planets"].sort(key=lambda p: (order.get(p["system"], len(order)), p["system"], p["planet"]))
        entry["command_centers"] = dict(sorted(entry["command_centers"].items()))
    for r in plan.get("removals", []):
        cid = next((c for c, e in per_char.items() if e["name"] == r.get("character")), None)
        if cid is not None:
            pn = names.get(r.get("planet_id"), {})
            per_char[cid]["removals"].append({"planet": pn.get("name") or r.get("planet") or f"planet {r.get('planet_id')}",
                                              "system": pn.get("system") or r.get("system", ""),
                                              "current": r.get("current")})

    # what to buy and where: lowest landed cost (price + courier to the drop-off)
    dropoff = plan.get("hub") or ""
    planned_need = {item: qty for item, qty in supply_need.items()
                    if any(r.get("item") == item for r in plan.get("bought") or [])}
    planned_rows, unresolved = plan_input_rows(pi, planned_need, plan.get("bought") or [], dropoff, plan)
    recorded = set(planned_need) - set(unresolved)
    current_need = {item: qty for item, qty in supply_need.items() if item not in recorded}
    buy = purchases(pi, cc_count, current_need, books, local, dropoff, area, courier_routes,
                    hour_value(settings or {}), settings=settings, plan=plan)
    buy["stock"] += planned_rows
    command_centers, estimated = [], False
    for r in buy["cc"]:
        ptype = r["key"][:-len(" Command Center")]
        estimated |= r["estimated"]
        command_centers.append({"name": r["key"], "type_id": R.COMMAND_CENTER_TYPES.get(ptype), "planet_type": ptype,
                                **{k: v for k, v in r.items() if k != "key"}})
    supplies, unpriced = [], []
    for r in buy["stock"]:
        if not r["where"]:
            unpriced.append(r["key"])
        supplies.append({"item": r["key"], **{k: v for k, v in r.items() if k != "key"},
                         "for": sorted(set(supply_for[r["key"]]))})
    cc_isk = sum(c["isk"] for c in command_centers)
    supply_isk = sum(x["isk"] for x in supplies)
    cc_haul = sum(c["fee"] for c in buy["contracts"] if c["section"] == "command_centers")
    st_haul = sum(r["haul_isk"] for r in buy["stock"])
    self_markets = set()
    for row in command_centers + supplies:
        if row.get("plan_quote"):
            own_delivery = (row.get("channel") or "").endswith("_self")
        else:
            own_delivery = (settings.get("use_self_haul") is not None and
                            buy["hauls"].get(row.get("market"), {}).get("status") == "unpriced")
        if own_delivery and row.get("market"):
            self_markets.add(row["market"])
    self_haul = sorted(LABELS[m] for m in self_markets)

    supply_totals: Dict[str, int] = defaultdict(int)
    for row in supplies:
        supply_totals[row["item"]] += row["qty"]
    cc_qty = sum(cc_count.values())
    # Inputs the plan buys every restock anyway: their starter stock is the first restock round, the same goods,
    # not extra (#543). The ISK they keep tied up is working capital on top of the startup cost.
    restocked = {r.get("item") for r in plan.get("bought") or [] if float(r.get("units_per_day") or 0) > 0}
    first_load = sorted(item for item in supply_totals if item in restocked)
    capital = float((plan.get("totals") or {}).get("capital_isk") or 0)
    return {
        "todo": len(todo), "new": sum(1 for c in todo if c["action"] == "new"),
        "rebuild": sum(1 for c in todo if c["action"] == "rebuild"),
        "blocked": blocked, "warned": warned, "local": local, "cycle_days": cycle_days,
        "command_centers": command_centers, "cc_qty": cc_qty, "cc_m3": cc_qty * R.COMMAND_CENTER_M3,
        "cc_local": any(c["where"] == LOCAL_MARKET for c in command_centers),
        "multibuy": carrier.paste_list({c["name"]: c["qty"] for c in command_centers}),
        "supplies": supplies, "supply_days": cycle_days,
        "first_load": first_load, "all_bought": bool(supply_totals) and len(first_load) == len(supply_totals),
        "supplies_multibuy": carrier.paste_list(supply_totals),
        "unpriced": unpriced,
        "purchase_note": ("Recorded bought inputs use the saved plan’s source mix and unit quotes; optional quantities are scaled. "
                          "Other startup items use current cached quotes. Customs are separate."
                          + (" Delivery is not recorded for this older plan; confirm transport before buying."
                             if "use_self_haul" not in settings else "")),
        "costs": {"command_centers": round(cc_isk), "upgrades": upgrades_isk, "structures": structures_isk,
                  "supplies": round(supply_isk), "supplies_landed": round(sum(r["landed_isk"] for r in supplies)),
                  "estimated_cc": estimated,
                  "hauling": round(cc_haul), "supplies_hauling": round(st_haul),
                  "working_capital": round(capital),      # bought inputs, tied up until sold: not in `total`
                  "total": round(cc_isk + cc_haul + upgrades_isk + structures_isk)},   # starter stock is optional
        "hauling": {"contracts": buy["contracts"], "self_haul": self_haul, "dropoff": dropoff,
                    "approx": any(c["approx"] for c in buy["contracts"])},
        "characters": sorted(per_char.values(), key=lambda e: e["name"]),
        "steps": generic_steps(any(c["action"] == "new" for c in todo), any(c["action"] == "rebuild" for c in todo),
                               any(c["kind"] == "miner" for c in todo), any(c["kind"] != "miner" for c in todo)),
    }
