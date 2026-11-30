"""Where a higher-tier factory dropped out of a plan, and what holds a planned factory below full speed (#410).

The solver only says what it picked. This module checks every product of a tier the plan may use but
doesn't, one candidate at a time, against the same gates the solve applies, in this order:

  never     the pilot's "Never produce" list
  template  no DalShooth factory template makes it (AstraCore never authors templates)
  skill     its template needs more Command Center Upgrades than any character has
  planet    no planet in reach suits it (P4 needs Barren or Temperate)
  quote     nothing quotes a buyer price for it at the pilot's selling options
  input_quote / own_chain   an input has no seller quote (or buying is off), so it needs its own chain

and then what caps one dedicated colony fed with bought inputs (the cheapest way to add the tier):

  thin_book  the pilot's markets sell less of an input per day than the factory uses (demand.buy_limits)
  budget     the input budget pays for only part of its inputs over the capital period
  storage    its launchpad/storage can't hold one restock cycle of inputs or products
  margin     at the speed those caps allow it nets less per colony than the plan's own colonies do

The binding cap is the one that allows the lowest speed. Pure functions: no market or solver calls.
"""
from __future__ import annotations

from typing import Dict, Iterable, List, Optional

from ..settings import Settings, time_weights
from ..static_data import pi_rules as R
from ..static_data.sde_loader import PIData
from . import economics as eco
from . import prices as price_books
from . import compare, selling, setups, upkeep

HEADROOM = 0.99          # the same space headroom the optimizer plans with (optimizer.BUFFER_HEADROOM)
FULL = 0.99              # a factory at or above this share of nameplate runs at full speed
PER_TIER = 3             # candidates explained per tier
THIN_PRICE_DROP = 0.05   # selling one batch walks the bids more than 5% below the top price

LIMIT_TEXT = {           # what a planned factory row says when it runs below full speed
    "storage": "launchpad space",
    "thin_book": "what the market sells",
    "budget": "your input budget",
    "inputs": "inputs",
}


def storage_share(pi: PIData, st: setups.Setup, cycle_days: float) -> Optional[float]:
    """The highest share of nameplate a factory's launchpad/storage allows when it is restocked once per
    extractor cycle (the optimizer's space constraint), or None when space never binds."""
    per_cycle = max(eco.m3(pi, st.inputs), eco.m3(pi, st.out)) * max(0.0, float(cycle_days))
    room = upkeep.plan_capacity(st.layout) * HEADROOM
    if per_cycle <= room or per_cycle <= 0:
        return None
    return room / per_cycle


def row_limit(util: float, storage: Optional[float], bought: Dict[int, float], saturated: set,
              budget_bound: bool) -> Optional[str]:
    """Why a planned factory runs at `util` of nameplate (None at full speed). `storage` = storage_share;
    `bought` = units/day of each input bought for it; `saturated` = items the plan buys up to the markets'
    limit (demand.buy_limits); `budget_bound` = the plan's purchases use up the input budget."""
    if util >= FULL:
        return None
    if storage is not None and util >= storage - 0.005:
        return "storage"
    buys = {t for t, q in bought.items() if q > 0}
    if buys & saturated:
        return "thin_book"
    if budget_bound and buys:
        return "budget"
    return "inputs"


def _pct(x: float) -> str:
    return "under 1%" if 0 < x < 0.005 else f"{max(0, round(100 * x))}%"


def _isk(v: float) -> str:
    a = abs(v)
    if a >= 1e9:
        s = f"{a / 1e9:.1f}B"
    elif a >= 1e6:
        s = f"{a / 1e6:.1f}M"
    elif a >= 1e3:
        s = f"{a / 1e3:.0f}k"
    else:
        s = f"{a:.0f}"
    return ("-" if v < 0 else "") + s


def _units(v: float) -> str:
    return f"{v:,.0f}"


def _best_setup(pi: PIData, product: int, tpls: List[dict]) -> Optional[setups.Setup]:
    tier = pi.tier(product)
    r = pi.recipe(product)
    best = None
    for tpl in tpls:
        n = tpl.get("hightech") if tier == 4 else tpl.get("advanced")
        if not r or not n:
            continue
        st = setups.Setup(kind="factory", product=product, template=tpl, out={product: r.per_hour_out() * n * 24},
                          inputs={t: q * n * 24 for t, q in r.per_hour_in().items()})
        if best is None or sum(st.out.values()) > sum(best.out.values()):
            best = st
    return best


def candidate(pi: PIData, s: Settings, product: int, templates: List[dict], max_ccu: int, planet_types: set,
              prices: Dict[int, float], buy: Optional[dict], buy_cap: Optional[dict], capital_days: float,
              per_colony: Optional[float]) -> dict:
    """One candidate product's verdict: {product, tier, code, text, util, per_day, reasons: [{code, text}]}.
    `code` is the reason that rules it out or binds hardest; `util` the share of nameplate one bought-input
    colony could run at; `per_day` what that colony would net (None when a gate rules it out first)."""
    name = pi.name(product)
    tier = pi.tier(product)
    out = {"product": name, "type_id": product, "tier": tier, "util": None, "per_day": None, "reasons": []}

    def gate(code: str, text: str) -> dict:
        out["reasons"].append({"code": code, "text": text})
        out.update(code=code, text=text)
        return out

    if name.lower() in {b.strip().lower() for b in s.product_blacklist}:
        return gate("never", f"{name} is on your Never produce list.")
    mine = [t for t in templates if t.get("kind") == "factory" and t.get("product_id") == product]
    if not mine:
        return gate("template", f"No DalShooth template builds {name}.")
    fits = [t for t in mine if setups.template_min_ccu(t) <= max_ccu]
    if not fits:
        need = min(setups.template_min_ccu(t) for t in mine)
        return gate("skill", f"Its DalShooth template needs Command Center Upgrades {need}; your best character "
                             f"has {max_ccu}.")
    usable = R.HIGH_TECH_PLANETS if tier == 4 else {p for p in R.PLANET_TYPES.values()} - {"Shattered", "Unknown"}
    if not planet_types & set(usable):
        where = "a Barren or Temperate planet" if tier == 4 else "a planet that takes factories"
        return gate("planet", f"It needs {where}; none is in reach of your drop-off.")
    if prices.get(product, 0) <= 0:
        return gate("quote", f"No buyer price for {name} at your selling options, so it is valued at 0.")
    st = _best_setup(pi, product, fits)
    if st is None:
        return gate("template", f"No DalShooth template builds {name}.")
    out["full_out"] = round(sum(st.out.values()), 1)

    buy = buy or {}
    unquoted = [t for t in st.inputs if min((buy.get(t) or {}).values(), default=0) <= 0]
    if not buy:
        out["reasons"].append({"code": "own_chain", "text": "Buying inputs is off, so its whole input chain "
                                                            "needs colonies of your own."})
    elif unquoted:
        out["reasons"].append({"code": "input_quote",
                               "text": f"No seller quote for {', '.join(pi.name(t) for t in unquoted)}, so "
                                       f"{'that input needs' if len(unquoted) == 1 else 'those inputs need'} "
                                       "colonies of your own."})

    caps = []   # (share of nameplate, code, text)
    if buy and not unquoted:
        for t, q in st.inputs.items():
            cap = sum((buy_cap or {}).get(t, {}).values()) if (buy_cap or {}).get(t) else None
            if cap is not None and cap < q * FULL:
                caps.append((cap / q, "thin_book",
                             f"Your markets sell about {_units(cap)} {pi.name(t)}/day to a new buyer; one factory "
                             f"uses {_units(q)}/day at full speed."))
        cost_day = sum(q * min(v for v in buy[t].values() if v > 0) for t, q in st.inputs.items())
        budget = float(s.input_budget_isk or 0)
        if budget > 0 and cost_day * capital_days > budget:
            caps.append((budget / (cost_day * capital_days), "budget",
                         f"Its inputs tie up about {_isk(cost_day * capital_days)} ISK at full speed; your input "
                         f"budget is {_isk(budget)}."))
    room = storage_share(pi, st, s.cycle_days)
    if room is not None:
        caps.append((room, "storage", f"Its launchpad holds one {s.cycle_days:g}-day restock only at "
                                      f"{_pct(room)} of full speed."))
    caps.sort(key=lambda c: c[0])
    util = min([1.0] + [c[0] for c in caps])
    for share, code, text in caps:
        out["reasons"].append({"code": code, "text": f"{text} It can run at {_pct(min(1.0, share))}."})
    out["util"] = round(util, 3)

    w = time_weights(s)
    per_m3 = w.get("self_haul_isk_per_m3") or {}

    def unit(t: int) -> float:
        """What an input costs this colony: bought and landed (the solver's own trip charged), or, with no seller
        quote, what your own would have sold for."""
        b = min((v + selling.haul_charge(per_m3, ch, pi.volume(t)) for ch, v in (buy.get(t) or {}).items() if v > 0),
                default=0.0)
        return b or prices.get(t, 0.0)

    ins = {t: q * util for t, q in st.inputs.items()}
    made = {t: q * util for t, q in st.out.items()}
    priced = all(unit(t) > 0 for t in ins)
    flow = (sum(prices.get(t, 0) * q for t, q in made.items()) - sum(unit(t) * q for t, q in ins.items())
            - eco.export_tax(pi, s, made) - eco.import_tax(pi, s, ins)
            - w["isk_per_m3"] * (eco.m3(pi, made) + eco.m3(pi, ins)))   # scales with speed
    # restocking takes the same time at any speed, once per visit at the factory's own rhythm (as the solve charges it)
    fill = upkeep.setup_fill_days(pi, st, util) if util > 0 else None
    every = compare.visit_every_days(s, [max(fill, float(s.cycle_days)) if fill is not None else None])
    net = flow - w["isk_per_restock"] / every
    out["per_day"] = round(net) if priced else None
    margin = None
    if priced and net <= 0:
        margin = {"code": "margin", "text": f"At {_pct(util)} of full speed one colony would lose about "
                                            f"{_isk(-net)} ISK/day after inputs, customs, hauling and restock time."}
    elif priced and per_colony is not None and net < per_colony:
        margin = {"code": "margin", "text": f"At {_pct(util)} of full speed one colony nets about {_isk(net)} "
                                            f"ISK/day; this plan's colonies average {_isk(per_colony)}."}
    if margin:
        out["reasons"].append(margin)
    hard = [r for r in out["reasons"] if r["code"] in ("own_chain", "input_quote")]
    binding = next((c for c in caps if c[0] < FULL), None)
    if hard:                     # without a quote nothing below can be trusted
        first = hard[0]
    elif margin and flow <= 0:   # every unit loses ISK, so no cap is to blame
        first = margin
    elif binding:                # the cap that holds it lowest, and what that speed earns
        cap = next(r for r in out["reasons"] if r["code"] == binding[1])
        tail = margin["text"].replace(f"At {_pct(util)} of full speed", "At that speed", 1) if margin else ""
        first = {"code": cap["code"], "text": (cap["text"] + " " + tail).strip()}
    elif margin:
        first = margin
    else:
        first = {"code": "margin", "text": f"One colony would net about {_isk(net)} ISK/day; the solver found "
                                           "better uses for your slots, logistics and time."}
        out["reasons"].append(first)
    out.update(code=first["code"], text=first["text"])
    return out


def explain(pi: PIData, s: Settings, used: int, templates: List[dict], characters: Iterable[dict],
            planet_types: Iterable[str], prices: Dict[int, float], buy: Optional[dict], buy_cap: Optional[dict],
            capital_days: float, per_colony: Optional[float]) -> Dict[str, List[dict]]:
    """{tier: [candidate, ...]} for every tier above `used` the plan may use, the PER_TIER most promising
    candidates each: ones that pass every gate first, by what one colony would net, then ones that need an
    input chain of their own, then the ones a gate rules out."""
    max_ccu = max((int(c.get("ccu_level") or 0) for c in characters), default=0)
    kinds = set(planet_types)
    out: Dict[str, List[dict]] = {}
    for tier in range(max(2, used + 1), int(s.max_tier) + 1):
        rows = [candidate(pi, s, t, templates, max_ccu, kinds, prices, buy, buy_cap, capital_days, per_colony)
                for t in pi.of_tier(tier)]
        rows.sort(key=lambda r: (r["util"] is None, r["per_day"] is None, -(r["per_day"] or 0), r["product"]))
        if rows:
            out[str(tier)] = rows[:PER_TIER]
    return out


def thin_bids(pi: PIData, s: Settings, books: Dict[int, dict], sell_channels: Optional[dict],
              dropouts: Dict[str, List[dict]]) -> None:
    """Add a `thin_book` reason to candidates whose best sale is into buy orders that can't take one shipment
    at full speed without walking the price more than THIN_PRICE_DROP down (or at all)."""
    from . import demand   # demand imports selling; keep this module light for the optimizer
    for rows in (dropouts or {}).values():
        for row in rows:
            if row.get("util") is None:
                continue
            ch = (sell_channels or {}).get(row["type_id"]) or {}
            if not ch:
                continue
            best = max(ch, key=ch.get)
            m, side = demand.market_of(best), demand.side_of(best)
            book = books.get(row["type_id"]) or {}
            if side != "buy" or not price_books.loaded(book, m):
                continue
            tpl_out = row.get("full_out") or 0
            qty = tpl_out * row["util"] * max(1.0, float(s.ship_every_days))
            if qty <= 0:
                continue
            top = book.get(f"{m}_buy", 0.0)
            f = demand.fill(book.get(f"{m}_buy_depth") or [], qty)
            if f["short"] > 0:
                text = (f"{demand.MARKET_LABELS[m]} buy orders take only {_units(f['filled'])} of the "
                        f"{_units(qty)} {row['product']} in one shipment.")
            elif top and f["avg_price"] < top * (1 - THIN_PRICE_DROP):
                text = (f"One shipment of {_units(qty)} {row['product']} walks {demand.MARKET_LABELS[m]} buy "
                        f"orders down to {f['worst_price']:,.0f} ISK.")
            else:
                continue
            row["reasons"].append({"code": "thin_book", "text": text})
            if row["code"] == "margin":   # a thin book explains a weak margin better than the margin itself
                row.update(code="thin_book", text=text)
