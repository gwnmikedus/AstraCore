"""Can the plan's output actually be sold where the plan says? A quoted top price is not demand.

For every product in the sell plan this compares one shipment (and the daily output) with the
buy orders you can see right now and the region's recent daily trade volume:

  buy orders   walk the visible buy-order book level by level: real proceeds after sales tax and
               the same per-unit hauling cost the planner used, and how much of the batch is left over.
  sell orders  an estimate only: how long the batch takes to sell if you capture a modest share of
               the daily traded volume, and how much the price moved over the history window.
  buyback      a buyback pays a share of the Jita buy price; its capacity is not published.

When a market is too thin for the plan it says so and names a practical alternative, and
`realistic_values` gives the planner what those batches really fetch so it can plan around them."""
from __future__ import annotations

from typing import Dict, List, Optional, Tuple

from ..settings import Settings
from ..static_data import destinations
from ..static_data.sde_loader import PIData
from . import prices, selling

MARKET_LABELS = {"jita": "Jita 4-4", "amarr": "Amarr VIII", "home": "Home market (regional estimate; buyer unverified)"}
# Share of a region's daily traded units a new seller can expect to take with sell orders.
SELL_CAPTURE = (0.10, 0.30)
THIN_PRICE_DROP = 0.05     # walking the book costs more than 5% below the top buy price
THIN_VOLUME_SHARE = 0.25   # daily output is more than a quarter of what the region trades per day
REPLAN_MIN_DROP = 0.01     # re-plan only when a batch really fetches at least 1% less than quoted
# For re-planning, buyers are assumed to absorb up to the share that earns no "Thin market" warning; output beyond
# that is valued at the alternative channel. One threshold for both (#515): a plan never counts on selling more
# than its own market check calls thin.
BUY_VOLUME_CAPTURE = THIN_VOLUME_SHARE
# Inputs a plan buys: at most this share of what the pilot's markets trade per day, so a plan never counts on
# buying up a market (the low end of SELL_CAPTURE, the same modest share a new trader can expect).
BUY_INPUT_SHARE = 0.10
# A buy order below this share of the best visible one is no buyer for a batch (a lowball order at a few ISK):
# the walk stops above it, and what's left counts as unsold.
JUNK_PRICE_SHARE = 0.5


def market_of(channel: str) -> str:
    if channel == "local_buy":
        return "home"
    if channel.startswith("amarr"):
        return "amarr"
    m = destinations.channel_market(channel)
    if m:
        return m.key   # a coalition market's visible buyers (static_data/destinations.py)
    return "jita"   # jita_*, buyback (priced off Jita buy)


def market_label(market: str) -> str:
    if market in MARKET_LABELS:
        return MARKET_LABELS[market]
    m = destinations.market(market)
    return f"{m.system} market" if m else market


def side_of(channel: str) -> str:
    if channel == "buyback":
        return "buyback"
    return "sell" if channel.endswith("_sell") else "buy"


def fill(levels: List[List[float]], qty: float) -> dict:
    """Sell `qty` units into buy orders from the best price down."""
    left, gross, used, worst = float(qty), 0.0, 0, None
    for price, units in levels or []:
        if left <= 0:
            break
        take = min(left, float(units))
        gross += take * price
        left -= take
        used += 1
        worst = price
    filled = float(qty) - left
    return {"filled": filled, "short": max(0.0, left), "gross": gross, "levels": used, "worst_price": worst,
            "avg_price": gross / filled if filled else 0.0}


def sane_depth(depth: List[List[float]]) -> List[List[float]]:
    """The buy-order levels that are buyers for a batch: none below JUNK_PRICE_SHARE of the best visible one."""
    return [lv for lv in depth or [] if lv[0] >= JUNK_PRICE_SHARE * depth[0][0]]


def _alternative(row: dict, channels: Dict[str, float], books: dict, history: dict,
                 dropoff: Optional[str] = None) -> Optional[dict]:
    """Best other channel that can take the whole batch (lowball buy orders are no room: `sane_depth`)."""
    for c in sorted(channels, key=channels.get, reverse=True):
        if c == row["channel"]:
            continue
        m, side = market_of(c), side_of(c)
        if side == "buy":
            if sum(u for _, u in sane_depth(books.get(f"{m}_buy_depth"))) < row["qty"]:
                continue
        elif side == "sell":
            vol = (history.get(m) or {}).get("avg_volume") or 0
            if not vol or row["qty"] / (SELL_CAPTURE[0] * vol) > 30:
                continue
        return {"channel": c, "label": selling.label(c, dropoff), "value": round(channels[c], 2)}
    return None


def buy_limits(pi: PIData, s: Settings, books: Dict[int, dict], history: Dict[str, Dict[int, dict]],
               local: bool, days: float) -> Dict[int, Dict[str, float]]:
    """Units/day of each P1-P3 input a plan may buy per market the pilot uses (jita, amarr, home):
    BUY_INPUT_SHARE of what that market trades a day. Without trade history there, the sell orders
    visible now, spread over `days` (how long one purchase has to last)."""
    markets = [m for m, on in (("jita", s.use_jita), ("amarr", s.use_amarr), ("home", s.use_local and local)) if on]
    out: Dict[int, Dict[str, float]] = {}
    for t in pi.items:
        if not 1 <= pi.tier(t) <= 3:
            continue
        book = books.get(t) or {}
        caps = {}
        for m in markets:
            vol = ((history.get(m) or {}).get(t) or {}).get("avg_volume") or 0
            caps[m] = BUY_INPUT_SHARE * vol if vol > 0 else \
                sum(u for _, u in (book.get(f"{m}_sell_depth") or [])) / max(1.0, days)
        out[t] = caps
    return out


def volume_caps(assessment: dict) -> Dict[int, Tuple[float, float]]:
    """#515: {product: (units a day buyers take, ISK per unit of its next-best buyer)} for every product the plan sells
    into buy orders above BUY_VOLUME_CAPTURE of the region's daily trades. The re-plan solves with these caps, so a
    product is cut back to what its buyers take instead of every unit being valued lower (`realistic_values`
    with `capped`)."""
    out: Dict[int, Tuple[float, float]] = {}
    for r in assessment.get("rows", []):
        share, per_day = r.get("volume_share"), float(r.get("per_day") or 0)
        if r.get("unpaid") or r.get("book_missing") or r["side"] != "buy" or not share or per_day <= 0 \
                or share <= BUY_VOLUME_CAPTURE:
            continue
        cap = BUY_VOLUME_CAPTURE * per_day / share
        alt = (r.get("alternative") or {}).get("value") or 0.0
        if r["type_id"] not in out or cap < out[r["type_id"]][0]:
            out[r["type_id"]] = (cap, alt)
    return out


def realistic_values(assessment: dict, values: Dict[int, float],
                     min_drop: float = REPLAN_MIN_DROP, capped: bool = False) -> Dict[int, float]:
    """Net ISK per unit that each flagged product's batch really fetches, for re-planning.

    Re-valued, with the remainder at the alternative channel that can take the whole batch (0 if
    none can), or that alternative for everything if it pays more:
      buy orders   the units the visible book takes at their walked price; output above
                   BUY_VOLUME_CAPTURE of the region's daily trades only up to that share. Below that share,
                   buyers refill within the cycle: a day's output at a time against today's book.
      sell orders  "slow" batches: only the share that sells within one shipping cycle.
    Held batches are valued like any other: the plan counts them, and they ship with a later batch. A batch no
    courier pays to ship at all (`unpaid`) fetches nothing, whatever its buyers.
    `values` = what the plan was valued at; only products that would be worth noticeably less
    than that (by `min_drop`) are returned. `capped` = the solve carries the daily-volume share as a cap
    (`volume_caps`), so the units within it keep what buyers pay and the share isn't blended in here."""
    out: Dict[int, float] = {}
    cycle = float(assessment.get("cycle_days") or 0)
    for r in assessment.get("rows", []):
        if r.get("unpaid"):
            if values.get(r["type_id"], 0.0) > 0:
                out[r["type_id"]] = 0.0
            continue
        # an order book that didn't load says nothing about buyers: never value a product down for it
        if r.get("book_missing") or r["status"] not in ("short", "thin", "slow"):
            continue
        alt = (r.get("alternative") or {}).get("value") or 0.0
        im = r.get("immediate")
        if r["side"] == "buy" and im:
            im = im.get("daily") or im   # sold over the cycle as buyers refill: a day's portion at a time
            qty = im["filled"] + im["short"]
            if qty <= 0:
                continue
            real = (im["filled"] * im["avg_net"] + im["short"] * alt) / qty
            # steady state: buyers refill at the region's traded volume, not without limit
            share = r.get("volume_share")
            if share and share > BUY_VOLUME_CAPTURE and not capped:
                frac = BUY_VOLUME_CAPTURE / share
                real = frac * real + (1 - frac) * alt
        elif r["side"] == "sell" and r.get("horizon_days") and cycle and r.get("value"):
            # a batch that takes longer to sell than the shipping cycle piles up: only the share that
            # sells within one cycle earns the sell-order price, the rest goes to the alternative
            frac = min(1.0, cycle / (sum(r["horizon_days"]) / 2))
            real = frac * r["value"] + (1 - frac) * alt
        else:
            continue
        real = max(alt, real, 0.0)
        quoted = values.get(r["type_id"], 0.0)
        if real < quoted * (1 - min_drop):
            out[r["type_id"]] = min(out.get(r["type_id"], quoted), real)
    return out


def sell_order_days(sell_plan: dict, assessment: dict) -> None:
    """Give each sell-order batch the demand check's estimate of how long its listings take to sell, after
    the courier arrives (in place): [fastest, slowest] over its products, None without an estimate."""
    for b in sell_plan.get("batches", []):
        so = b.get("sell_orders")
        if not so:
            continue
        spans = [r["horizon_days"] for r in assessment.get("rows", [])
                 if r["channel"] == b["channel"] and r["item"] in b["items"] and r.get("horizon_days")]
        so["days"] = [max(lo for lo, _ in spans), max(hi for _, hi in spans)] if spans else None


def assess(pi: PIData, s: Settings, books: Dict[int, dict], history: Dict[str, Dict[int, dict]],
           sell_plan: dict, channels: List[dict], units_per_day: Dict[int, float],
           books_at: Optional[float] = None, history_at: Optional[float] = None) -> dict:
    """Demand check for every product the sell plan ships. `channels` = selling.compare_table rows."""
    tax = s.sales_tax_pct / 100.0
    by_type = {r["type_id"]: r for r in channels}
    by_name = {pi.name(t): t for t in units_per_day}
    rows, warnings = [], []
    for batch in sell_plan.get("batches", []):
        c = batch["channel"]
        for name, qty in batch["items"].items():
            t = by_name.get(name)
            if t is None:
                continue
            m, side = market_of(c), side_of(c)
            b = books.get(t, {})
            hist = (history.get(m) or {}).get(t)
            ch = (by_type.get(t) or {}).get("channels") or {}
            value = ch.get(c) or 0.0
            depth = b.get(f"{m}_buy_depth") or []
            per_day = units_per_day.get(t, 0.0)
            label = batch.get("label") if side == "buyback" else None    # "Buyback: <name>" (#430)
            row = {"type_id": t, "item": name, "tier": pi.tier(t), "channel": c, "label": label or selling.label(c, sell_plan.get("dropoff")),
                   "side": side, "market": m, "market_label": label or market_label(m), "qty": round(qty),
                   "per_day": round(per_day, 1), "hold": bool(batch.get("hold")),
                   "unpaid": bool(batch.get("unpaid")),
                   "visible_units": round(sum(u for _, u in depth)), "visible_levels": len(depth),
                   "history": hist, "volume_share": None, "immediate": None, "horizon_days": None,
                   "price_uncertainty_pct": None, "status": "ok", "advice": "", "alternative": None,
                   "book_missing": False, "min_volume_only": False, "reason": "",
                   "value": round(value, 2)}
            vol = (hist or {}).get("avg_volume") or 0
            if vol:
                row["volume_share"] = round(per_day / vol, 3)
            if hist and hist.get("price_cv") is not None:
                row["price_uncertainty_pct"] = round(100 * hist["price_cv"], 1)

            if side == "buy" and not prices.loaded(b, m):
                # No book (ESI failed, or an older cache): unknown, not "no buyers". The planner keeps
                # its quoted value, and realistic_values leaves it alone.
                row["status"] = "unknown"
                row["book_missing"] = True
                row["advice"] = (f"Order book not loaded: the {row['market_label']} buyers couldn't be checked. "
                                 "Refresh prices to check them.")
            elif side == "buy":
                top = b.get(f"{m}_buy", 0.0)
                cost = max(0.0, top * (1 - tax) - value)       # per-unit hauling the planner deducted
                sane = sane_depth(depth)
                f = fill(sane, qty)
                avg_net = f["avg_price"] * (1 - tax) - cost if f["filled"] else 0.0
                row["immediate"] = {"filled": round(f["filled"]), "short": round(f["short"]),
                                    "levels": f["levels"], "worst_price": f["worst_price"],
                                    "avg_net": round(avg_net, 2), "quoted_net": round(value, 2),
                                    "proceeds": round(f["filled"] * avg_net),
                                    "quoted": round(qty * value)}
                daily = None
                part = min(per_day, BUY_VOLUME_CAPTURE * vol) if vol else 0.0
                if part > 0:
                    # Buyers refill at the region's traded volume: a batch sold a day's output at a time over the
                    # cycle meets a book like today's each day, so what one day's portion fetches is what it earns.
                    # Above BUY_VOLUME_CAPTURE of the day's trades only that share is a day's portion (#515): the
                    # rest has no buyer that day, which realistic_values and volume_caps count apart.
                    d = fill(sane, part)
                    daily = {"filled": round(d["filled"], 1), "short": round(d["short"], 1),
                             "avg_net": round(d["avg_price"] * (1 - tax) - cost if d["filled"] else 0.0, 2)}
                    row["immediate"]["daily"] = daily
                if not depth and top > 0:
                    row["status"] = "short"
                    row["min_volume_only"] = True
                    row["reason"] = f"{row['market_label']} only has minimum-volume buy orders"
                    row["advice"] = (f"{row['market_label']} only has buy orders with a minimum volume right now, "
                                     f"so a batch can't count on filling them.")
                elif f["short"] > 0:
                    row["status"] = "short"
                    row["reason"] = f"buyers in {row['market_label']} can't take a full batch"
                    row["advice"] = (f"{row['market_label']} buy orders take only {f['filled']:,.0f} of the "
                                     f"{qty:,.0f} units in one batch right now.")
                elif top and f["worst_price"] is not None and f["avg_price"] < top * (1 - THIN_PRICE_DROP):
                    row["status"] = "thin"
                    row["reason"] = f"a full batch pushes the {row['market_label']} price down too far"
                    row["advice"] = (f"Selling the whole batch walks {f['levels']} price levels down to "
                                     f"{f['worst_price']:,.2f} ISK: ≈ {avg_net:,.2f} instead of {value:,.2f} net per unit.")
                elif row["volume_share"] is not None and row["volume_share"] > THIN_VOLUME_SHARE:
                    row["status"] = "thin"
                    row["reason"] = f"buyers in {row['market_label']} don't take that much per day"
                    row["advice"] = (f"The plan makes {per_day:,.0f}/day; {market_label(m)} traded about "
                                     f"{vol:,.0f}/day over the last {hist['window']} days, so buyers may not refill fast enough.")
                if daily and row["status"] in ("short", "thin") and not daily["short"]:
                    row["advice"] += (f" Buyers there trade about {vol:,.0f} a day: sold about {part:,.0f} a day "
                                      f"over the cycle, it fetches ≈ {daily['avg_net']:,.2f} net per unit"
                                      + ("." if part >= per_day else
                                         f"; that is as much as buyers take, so the rest of the {per_day:,.0f} a day "
                                         f"needs another buyer."))
            elif side == "sell":
                if vol:
                    lo, hi = (qty / (SELL_CAPTURE[1] * vol), qty / (SELL_CAPTURE[0] * vol))
                    row["horizon_days"] = [round(lo, 1), round(hi, 1)]
                    if hi > max(1.0, float(s.ship_every_days)):
                        row["status"] = "slow"
                        row["reason"] = "sell orders would take longer than your shipping cycle"
                        row["advice"] = (f"Estimate: a batch may take {lo:,.1f}–{hi:,.1f} days to sell, longer "
                                         f"than your {s.ship_every_days}-day shipping cycle, so stock would pile up.")
                else:
                    row["status"] = "unknown"
                    row["advice"] = "No recent trades in this region, so there is no basis to estimate how fast it sells."
            else:
                row["advice"] = ("The buyback pays a share of the Jita buy price; it doesn't publish how much it can take, "
                                 "so ask before shipping unusually large volumes.")

            if not hist or not hist.get("days"):
                if row["status"] == "ok" and side != "buyback":
                    row["status"] = "unknown"
                    row["advice"] = (row["advice"] + " " if row["advice"] else "") + \
                        "No trade history yet: the visible orders are the only evidence of demand."

            if row["status"] in ("short", "thin", "slow"):   # held batches too: they still have to sell
                alt = _alternative(row, ch, b, {mk: (h or {}).get(t) or {} for mk, h in history.items()},
                                   sell_plan.get("dropoff"))
                row["alternative"] = alt
                if alt:
                    row["advice"] += f" Alternative: {alt['label']} (≈ {alt['value']:,.2f} ISK net per unit)."
                else:
                    row["advice"] += (" Alternatives: ship smaller batches more often, split the batch "
                                      "between hubs, or list sell orders and accept a slower sale.")
                warnings.append(f"{name}: {row['advice']}")
            if c == "local_buy":
                # The caveat itself is shown once per page (the plan's Assumptions); the row only carries the flag.
                row["location_unverified"] = True
            rows.append(row)
    rows.sort(key=lambda r: ("ok", "unknown", "slow", "thin", "short").index(r["status"]), reverse=True)
    covered = [r["history"]["days"] for r in rows if r.get("history")]
    return {"rows": rows, "warnings": warnings, "books_at": books_at, "history_at": history_at,
            "books_missing": sorted({r["item"] for r in rows if r["book_missing"]}),
            "history_window": next((r["history"]["window"] for r in rows if r.get("history")), None),
            "history_days_min": min(covered) if covered else 0,
            "capture": list(SELL_CAPTURE), "replanned": [], "dropped": [],"cycle_days": max(1.0, float(s.ship_every_days))}
