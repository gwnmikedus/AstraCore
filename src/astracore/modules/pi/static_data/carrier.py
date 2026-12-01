"""Courier providers AstraCore prices hauling with (buybacks are their own list: buyback.py).

Every provider is one ``Provider`` in ``PROVIDERS``: who it is (name, corporation, site), where its
tariff comes from (an optional live source with its own parser, read at most once a day, and
fallback routes recorded by hand), and whether it is active by default.
The planner uses every *active* provider and, per route, the cheapest one. ``ASTRACORE_COURIERS``
(comma-separated ids) overrides which providers are active without a code change, for example
``humpback,voc`` when VOC runs again.

Contracts are recognised for every known provider, active or not, so older shipments keep counting.

A pilot can add their own courier rates (``Settings.own_couriers``, #428): each becomes a ``Provider`` with
``own=True`` for that profile only. ``use_own`` binds them to the current request (a context variable, so
another profile's request never sees them); every lookup below then includes them next to the built-in ones.

Fee rule: the higher of the minimum fee or m³ × rate + jumps × per-jump price + collateral × col% + the price of
the route's volume and collateral tier (``tiers``, for couriers that charge a flat price per contract by size and
collateral). A shipment above a route's ``max_m3`` or ``max_collateral`` is split into several contracts.

Some couriers pick up wherever they serve and price each route in a public calculator (``quote_url`` +
``parse_quote``, #429): their routes for a drop-off are asked at most once a day (``refresh_quotes``) and kept;
hand-recorded, dated routes stand in until then or when the calculator doesn't answer.

Use public information only with every source referenced and credited (``sources``, docs/third-party.md and the
Couriers page).
"""
from __future__ import annotations

import html
import math
import re
import secrets
import time
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import Callable, Dict, Iterable, List, Optional, Tuple

import httpx

from astracore import config, db
from astracore.core.releases import user_agent

JITA = "Jita 4-4"
AMARR = "Amarr VIII - Emperor Family Academy"
MARKET_HUBS = {
    JITA: {"region_id": 10000002, "station_id": 60003760, "label": "Jita"},
    AMARR: {"region_id": 10000043, "station_id": 60008494, "label": "Amarr"},
}
HUB_STATIONS = (JITA, AMARR)

# A typical shipment, used to pick the cheaper provider when two serve the same route.
REFERENCE_M3, REFERENCE_COLLATERAL = 10_000.0, 1_000_000_000.0

Route = Tuple[str, str, float, float, float, float, str]   # origin, dest, min_fee, per_m3, col%, max_m3, frequency
# A route row may also be a dict with these keys and optionally ``per_jump`` (ISK per jump per contract) and
# ``jumps`` (gate jumps from origin to dest), for couriers that charge by the jump.


def _num(v) -> float:
    try:
        return float(str(v).replace(",", "").replace("%", "").replace(" ", "").strip() or 0)
    except ValueError:
        return 0.0


@dataclass(frozen=True)
class Provider:
    id: str
    name: str                      # short name in running text ("Humpback")
    full_name: str                 # credited name
    corp_name: str                 # the corporation contracts are assigned to
    corp_id: int
    site: str                      # where pilots check prices and terms
    about: str                     # one line for the reference page
    recorded: str                  # when the fallback routes were taken from the site
    fallback: Tuple            # Route tuples or route dicts (see Route)
    active_default: bool = True
    status: str = ""               # shown when inactive ("stopped in 2026")
    pickup_regions: Dict[str, str] = field(default_factory=dict)   # pickup system -> its region
    source_url: str = ""           # live tariff (read at most once a day); empty = fallback only
    parse: Optional[Callable[[str], List[dict]]] = None
    extra: Dict[str, str] = field(default_factory=dict)
    own: bool = False              # a pilot's own courier rates (#428), for their profile only
    # Couriers that quote any route they serve (#429): the calculator URL for (origin, dest), and its answer as
    # one route dict (None: the courier doesn't serve that route).
    quote_url: Optional[Callable[[str, str], str]] = None
    parse_quote: Optional[Callable[[str], Optional[dict]]] = None
    pricing: str = ""              # how it prices, one line for the Couriers page
    sources: Tuple[Tuple[str, str], ...] = ()   # (label, URL) of every page the prices come from, credited
    # The contract terms the courier asks for (#546): days until the contract expires and days to complete it. A
    # route can carry its own (`expiration_days`, `completion_days`); a weekly route gets at least a week.
    expiration_days: int = 7
    completion_days: int = 3

    @property
    def routes_key(self) -> str:
        return f"courier_routes_{self.id}"

    @property
    def quotes_key(self) -> str:
        return f"courier_quotes_{self.id}"

    @property
    def quoted(self) -> bool:
        return bool(self.quote_url and self.parse_quote)

    @property
    def active(self) -> bool:
        if self.own:
            return True
        return self.id in config.COURIERS if config.COURIERS else self.active_default


# --------------------------------------------------------------------------- tariff parsers
_HUB_ALIASES = {"jita": JITA, "jita 4-4": JITA, "jita iv - moon 4 - caldari navy assembly plant": JITA,
                "amarr": AMARR, "amarr viii - emperor family academy": AMARR}


def _station(name) -> str:
    name = str(name or "").strip()
    return _HUB_ALIASES.get(name.lower(), name)


def parse_humpback(text: str) -> List[dict]:
    """The JSON behind the Dracarys courier calculator: one row per direction."""
    import json
    try:
        rows = json.loads(text)
    except ValueError:
        return []
    routes = []
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict) or str(row.get("is_enabled", "1")) != "1":
            continue
        origin, dest = _station(row.get("star_system")), _station(row.get("end_system"))
        per_m3, max_m3 = _num(row.get("price_per_cubic_meter")), _num(row.get("max_value"))
        if not origin or not dest or per_m3 <= 0 or max_m3 <= 0:
            continue
        # The frequency key carries an invisible character on the source; match on its start.
        freq = next((str(v) for k, v in row.items() if str(k).startswith("freight_frequency")), "")
        routes.append({"origin": origin, "dest": dest, "min_fee": _num(row.get("minimum_reward")),
                       "per_m3": per_m3, "collateral_pct": _num(row.get("additional_collateral_rate")),
                       "max_m3": max_m3, "frequency": freq})
    return routes


def parse_voc(page: str) -> List[dict]:
    """The tariff table on vochauling.com (bidirectional rows are listed once)."""
    routes = []
    for m in re.finditer(r'<tr data-origin="([^"]+)" data-dest="([^"]+)" data-bidirectional="(\w+)"[^>]*>(.*?)</tr>',
                         page, re.S):
        origin, dest, bidi, body = html.unescape(m.group(1)), html.unescape(m.group(2)), m.group(3), m.group(4)
        cells = [re.sub(r"<[^>]+>", "", c).strip() for c in re.findall(r"<td[^>]*>(.*?)</td>", body, re.S)]
        nums = [c for c in cells[1:] if re.fullmatch(r"[\d,\.]+%?", c.replace(" ", ""))]
        if len(nums) < 4:
            continue
        r = {"origin": _station(origin), "dest": _station(dest), "min_fee": _num(nums[0]), "per_m3": _num(nums[1]),
             "collateral_pct": _num(nums[2]), "max_m3": _num(nums[3]), "frequency": ""}
        routes.append(r)
        if bidi == "true":
            routes.append({**r, "origin": r["dest"], "dest": r["origin"]})
    return routes


# --------------------------------------------------------------------------- providers
HUMPBACK = Provider(
    id="humpback", name="Humpback", full_name="Humpback Whale Logistic",
    corp_name="Humpback Whale Logistic", corp_id=98593679,
    site="https://dc.eve-hs.top/#/tool/tools_kuaidi",
    about="Dracarys.' courier service between its home systems and Jita (daily) or Amarr (weekly), and weekly "
          "to coalition markets such as UALX-3, C-J6MT and HY-RWO.",
    recorded="29 November 2026",
    source_url="https://api.eve-hs.top:13002/getRoute", parse=parse_humpback,
    pickup_regions={"O4T-Z5": "Paragon Soul", "R-ARKN": "Esoteria"},
    fallback=(
        ("O4T-Z5", JITA, 5_000_000, 1250, 1.0, 60_000, "Daily"),
        ("R-ARKN", JITA, 5_000_000, 1250, 1.0, 60_000, "Daily"),
        ("O4T-Z5", AMARR, 5_000_000, 1250, 1.0, 60_000, "Weekly"),
        ("R-ARKN", AMARR, 5_000_000, 1250, 1.0, 60_000, "Weekly"),
        (JITA, "O4T-Z5", 5_000_000, 1250, 1.0, 340_000, "Daily"),
        (JITA, "R-ARKN", 5_000_000, 1250, 1.0, 340_000, "Daily"),
        (AMARR, "O4T-Z5", 5_000_000, 1250, 1.0, 340_000, "Weekly"),
        (AMARR, "R-ARKN", 5_000_000, 1250, 1.0, 340_000, "Weekly"),
        # coalition markets (static_data/destinations.py, #272): no collateral fee
        ("O4T-Z5", "HY-RWO", 5_000_000, 750, 0.0, 160_000, "Weekly"),
        ("O4T-Z5", "UALX-3", 5_000_000, 750, 0.0, 160_000, "Weekly"),
        ("O4T-Z5", "C-J6MT", 5_000_000, 950, 0.0, 160_000, "Weekly"),
        ("O4T-Z5", "N-HK93", 5_000_000, 1750, 0.0, 340_000, "Daily"),
        ("R-ARKN", "HY-RWO", 5_000_000, 750, 0.0, 160_000, "Weekly"),
        ("R-ARKN", "UALX-3", 5_000_000, 750, 0.0, 160_000, "Weekly"),
        ("R-ARKN", "C-J6MT", 5_000_000, 950, 0.0, 160_000, "Weekly"),
        ("C-J6MT", "O4T-Z5", 5_000_000, 950, 0.0, 160_000, "Weekly"),
        ("C-J6MT", "R-ARKN", 5_000_000, 950, 0.0, 160_000, "Weekly"),
        ("UALX-3", "O4T-Z5", 5_000_000, 750, 0.0, 160_000, "Weekly"),
        ("UALX-3", "R-ARKN", 5_000_000, 750, 0.0, 160_000, "Weekly"),
        (JITA, "HY-RWO", 5_000_000, 950, 1.0, 340_000, "Weekly"),
        (JITA, "UALX-3", 5_000_000, 950, 1.0, 340_000, "Weekly"),
        (JITA, "N-HK93", 5_000_000, 600, 0.0, 340_000, "Daily"),
    ),
)

VOC = Provider(
    id="voc", name="VOC", full_name="VOC Hauling", corp_name="United East-Indian Compagnie", corp_id=98527816,
    site="https://vochauling.com/",
    about="Courier service in Delve.",
    recorded="10 October 2026", active_default=False, status="Stopped in November 2026.",
    source_url="https://vochauling.com/", parse=parse_voc,
    pickup_regions={s: "Delve" for s in ("7G-QIG", "E3OI-U", "Q-02UL", "RF-K9W")},
    fallback=tuple((o, d, f, m, 1.0, 165_000, "") for o in ("7G-QIG", "E3OI-U", "Q-02UL", "RF-K9W")
                   for d, f, m in ((AMARR, 20_000_000, 650), (JITA, 10_000_000, 1000))),
)

# --------------------------------------------------------------------------- public couriers (#429)
# Hand-recorded on 29 November 2026 from each service's own calculator and rates page (docs/third-party.md).
FROG_API = "https://red-frog.org/api/public/v1/calculator"
FROG_SPEC = "https://red-frog.org/openapi/redfrog.public.1.1.0.yaml"
BN = 1_000_000_000
M = 1_000_000


def _q(name: str) -> str:
    return re.sub(r"[^A-Za-z0-9 \-']", "", _hub_system(name)).replace(" ", "+")


def _hub_system(name: str) -> str:
    """A hub station's solar system (Jita 4-4 -> Jita), for calculators that take system names."""
    return MARKET_HUBS[name]["label"] if name in MARKET_HUBS else name


def _json(text: str):
    import json
    try:
        return json.loads(text)
    except ValueError:
        return None


def _route(origin: str, dest: str, **kw) -> dict:
    return {"origin": _station(origin), "dest": _station(dest), "min_fee": 0.0, "per_m3": 0.0,
            "collateral_pct": 0.0, "max_m3": 0.0, "frequency": "", **kw}


def red_frog_route(origin: str, dest: str, reward: float, jumps: int) -> dict:
    """Red Frog Freight: one flat reward per contract by gate jumps (up to 845,000 m³ and 1.5 bn collateral)."""
    return _route(origin, dest, min_fee=float(reward), max_m3=845_000.0, max_collateral=1.5 * BN, jumps=int(jumps))


def parse_red_frog(text: str) -> Optional[dict]:
    d = _json(text)
    if not isinstance(d, dict) or d.get("error") or not d.get("reward_base"):
        return None
    return red_frog_route(d.get("origin_name", ""), d.get("destination_name", ""), _num(d["reward_base"]),
                          int(_num(d.get("jumps"))))


# Black Frog's surcharge above 1 bn collateral, read from its calculator's answers (it rounds the collateral up to
# these steps): +25M per bn up to 5 bn, then +20M per bn; at most 50 bn per contract.
BLACK_FROG_COLLATERAL = tuple([[c * BN, 1, (c - 1) * 25 * M] for c in (1, 2, 3, 4, 5)] +
                              [[c * BN, 1, 100 * M + (c - 5) * 20 * M] for c in (7.5, 10, 15, 20, 25, 30, 35, 40, 45, 50)])


def black_frog_route(origin: str, dest: str, reward_at_1bn: float) -> dict:
    """Black Frog Logistics: the route's price at 1 bn collateral plus its collateral surcharge, up to 340,000 m³."""
    return _route(origin, dest, max_m3=340_000.0, max_collateral=50.0 * BN,
                  tiers=[{"max_m3": 340_000.0, "flat": float(reward_at_1bn), "coll": [list(r) for r in BLACK_FROG_COLLATERAL]}])


def parse_black_frog(text: str) -> Optional[dict]:
    d = _json(text)
    if not isinstance(d, dict) or d.get("error") or not d.get("reward_base"):
        return None
    if d.get("message") and "blacklisted" in str(d["message"]).lower():
        return None
    return black_frog_route(d.get("origin_name", ""), d.get("destination_name", ""), _num(d["reward_base"]))


# PushX rates (pushx.net/rates.php), checked against its quote API on 1 December 2026 (#546): per high-sec system
# ("warps": the API's HighsecSystems) times a collateral multiplier by step. Small ships carry up to 62,500 m³ and
# 10 bn collateral. Freighters carry up to 950,000 m³ and 5 bn: above 5 bn PushX quotes jump freight instead, so
# the batch is split. Low-sec small ships ("Lowsec (X-Small)") carry up to 12,500 m³ and 5 bn, at 1.5M per high-sec
# and 3.75M per low-sec system, with the small-ship steps. Jump freight costs 200M + 100M per cyno, with a collateral
# fee above 5 bn. Never below 4.5M. PushX prices a shipment on its combined volume and collateral (its "Split
# contracts" rule, wiki.pushx.net/en/public/discounts), so a batch is split only where a limit says so. Rush and
# discounts aren't priced.
PUSHX_SMALL_COLLATERAL = tuple([[c * BN, c if c > 1.5 else 1, 0] for c in (1.5, 2, 2.5, 3, 3.5, 4, 4.5, 5)] +
                               [[c * BN, 5, (c - 5) * 20 * M] for c in (6, 7, 8, 9, 10)])
PUSHX_FREIGHTER_COLLATERAL = ((1.5 * BN, 1, 0), (3 * BN, 2, 0), (5 * BN, 4, 0))
PUSHX_JF_COLLATERAL = tuple([[5 * BN, 1, 0]] + [[c * BN, 1, (50 + (c - 10) * 20) * M] for c in range(10, 55, 5)])
PUSHX_LOWSEC_PER_SYSTEM = 3.75 * M
PUSHX_TERMS = {"expiration_days": 3, "completion_days": 3}     # the quote API's DaysToAccept and DaysToComplete
PUSHX_JF_TERMS = {"expiration_days": 7, "completion_days": 3}


def pushx_route(origin: str, dest: str, warps: int = 0, cynos: int = 0, lowsec: int = 0) -> dict:
    """A PushX route: high-sec by warps (small ships up to 62,500 m³, freighters up to 950,000 m³), low-sec small
    ships through `lowsec` low-sec systems (up to 12,500 m³), or jump freight by cynos (up to 360,000 m³)."""
    if cynos:
        tiers = [{"max_m3": 360_000.0, "flat": 200 * M + 100 * M * cynos, "coll": [list(r) for r in PUSHX_JF_COLLATERAL]}]
        return _route(origin, dest, min_fee=4.5 * M, max_m3=360_000.0, max_collateral=50.0 * BN, tiers=tiers,
                      **PUSHX_JF_TERMS)
    small = [list(r) for r in PUSHX_SMALL_COLLATERAL]
    if lowsec:
        flat = 1.5 * M * warps + PUSHX_LOWSEC_PER_SYSTEM * lowsec
        return _route(origin, dest, min_fee=4.5 * M, max_m3=12_500.0, max_collateral=5.0 * BN,
                      tiers=[{"max_m3": 12_500.0, "flat": flat, "coll": [r for r in small if r[0] <= 5 * BN]}],
                      jumps=max(0, int(warps) + int(lowsec) - 1), **PUSHX_TERMS)
    tiers = [{"max_m3": 62_500.0, "flat": 1.5 * M * warps, "coll": small},
             {"max_m3": 950_000.0, "flat": (2.25 * M if warps <= 30 else 2.5 * M) * warps,
              "coll": [list(r) for r in PUSHX_FREIGHTER_COLLATERAL], "max_collateral": 5.0 * BN}]
    return _route(origin, dest, min_fee=4.5 * M, max_m3=950_000.0, max_collateral=10.0 * BN, tiers=tiers,
                  jumps=max(0, int(warps) - 1), **PUSHX_TERMS)


def parse_pushx(text: str) -> Optional[dict]:
    d = _json(text)
    if not isinstance(d, dict) or d.get("PriceError") or d.get("GeneralError"):
        return None
    service = str(d.get("ServiceType") or "")
    cynos = int(_num(d.get("LowsecCynos"))) + int(_num(d.get("NullsecCynos")))
    if "JF" in service and cynos:
        return pushx_route(d.get("StartSystemName", ""), d.get("EndSystemName", ""), cynos=cynos)
    if service.startswith("Highsec") and _num(d.get("HighsecSystems")) > 0:
        return pushx_route(d.get("StartSystemName", ""), d.get("EndSystemName", ""), warps=int(_num(d["HighsecSystems"])))
    if (service.startswith("Lowsec") and "Small" in service and _num(d.get("LowsecSystems")) > 0
            and not _num(d.get("NullsecSystems"))):
        return pushx_route(d.get("StartSystemName", ""), d.get("EndSystemName", ""),
                           warps=int(_num(d.get("HighsecSystems"))), lowsec=int(_num(d["LowsecSystems"])))
    return None   # null-sec without cynos, Thera, Pochven and Zarzakh services aren't priced here


def _both_ways(*routes: dict) -> Tuple[dict, ...]:
    return tuple(r2 for r in routes for r2 in (r, {**r, "origin": r["dest"], "dest": r["origin"]}))


RED_FROG = Provider(
    id="redfrog", name="Red Frog", full_name="Red Frog Freight", corp_name="Red Frog Freight", corp_id=1495741119,
    site="https://red-frog.org/red_calculator",
    about="Public high-sec courier service.",
    pricing="A flat reward per contract by gate jumps along a high-sec route (5M + 2M per jump on 29 November 2026), "
            "up to 845,000 m³ and 1.5 bn collateral. Only routes that stay in high-sec. Rush isn’t priced.",
    recorded="29 November 2026", expiration_days=7, completion_days=7,
    quote_url=lambda o, d: f"{FROG_API}/red/?origin={_q(o)}&destination={_q(d)}", parse_quote=parse_red_frog,
    sources=(("Red Frog calculator", "https://red-frog.org/red_calculator"),
             ("Red Frog public API (BSD-2-Clause)", FROG_SPEC)),
    fallback=_both_ways(red_frog_route("Dodixie", JITA, 35 * M, 15), red_frog_route("Hek", JITA, 43 * M, 19),
                        red_frog_route("Rens", JITA, 53 * M, 24), red_frog_route(AMARR, JITA, 73 * M, 34)),
)

BLACK_FROG = Provider(
    id="blackfrog", name="Black Frog", full_name="Black Frog Logistics", corp_name="Black Frog Logistics",
    corp_id=384667640, site="https://red-frog.org/black_calculator",
    about="Public jump-freight service for low-sec and null-sec.",
    pricing="A price per route at 1 bn collateral, plus 25M per extra bn up to 5 bn and 20M per bn above "
            "(collateral rounded up to 1–5, 7.5, 10 bn, then steps of 5 bn), up to 340,000 m³ and 50 bn collateral.",
    recorded="29 November 2026", expiration_days=7, completion_days=7,
    quote_url=lambda o, d: f"{FROG_API}/black/?origin={_q(o)}&destination={_q(d)}&collateral={BN}",
    parse_quote=parse_black_frog,
    sources=(("Black Frog calculator", "https://red-frog.org/black_calculator"),
             ("Black Frog instructions", "https://sites.google.com/site/blackfroglogistics/instructions"),
             ("Red Frog public API (BSD-2-Clause)", FROG_SPEC)),
    fallback=_both_ways(*(black_frog_route(o, d, p * M) for o, d, p in (
        ("O4T-Z5", JITA, 1050), ("R-ARKN", JITA, 1050), ("O4T-Z5", AMARR, 800), ("R-ARKN", AMARR, 800),
        ("1DQ1-A", JITA, 925), ("1DQ1-A", AMARR, 675), ("T-NNJZ", JITA, 775), ("T-NNJZ", AMARR, 525),
        ("Tama", JITA, 250), ("Amamake", JITA, 375)))),
)

PUSHX = Provider(
    id="pushx", name="PushX", full_name="PushX", corp_name="Push Industries", corp_id=98079862,
    site="https://www.pushx.net/",
    about="Public courier service in high-sec and low-sec, with jump freight to low-sec and null-sec.",
    pricing="High-sec: 1.5M per warp up to 62,500 m³ and 10 bn collateral, 2.25M per warp (2.5M from 31 warps) up "
            "to 950,000 m³ and 5 bn, multiplied by collateral steps; low-sec: 1.5M per high-sec and 3.75M per "
            "low-sec system up to 12,500 m³ and 5 bn; jump freight: 200M + 100M per cyno, collateral fee above 5 bn. "
            "At least 4.5M. A bigger batch is split into several contracts. Rush and discounts aren’t priced.",
    recorded="1 December 2026", expiration_days=3, completion_days=3,
    quote_url=lambda o, d: (f"https://api.pushx.net/api/quote/json/?startSystemName={_q(o)}&endSystemName={_q(d)}"
                            f"&volume=10000&collateral={BN}&apiClient=AstraCore"),
    parse_quote=parse_pushx,
    sources=(("PushX rates", "https://www.pushx.net/rates.php"), ("PushX quote API", "https://api.pushx.net/"),
             ("PushX split contracts", "https://wiki.pushx.net/en/public/discounts")),
    fallback=_both_ways(pushx_route("Dodixie", JITA, warps=16), pushx_route("Hek", JITA, warps=20),
                        pushx_route(AMARR, JITA, warps=35), pushx_route("T-NNJZ", JITA, cynos=5),
                        pushx_route("Tama", JITA, warps=4, lowsec=1), pushx_route("Amamake", JITA, warps=27, lowsec=1)),
)

PROVIDERS: List[Provider] = [HUMPBACK, VOC, RED_FROG, BLACK_FROG, PUSHX]


# --------------------------------------------------------------------------- a pilot's own couriers (#428)
OWN_MAX = 20                     # own couriers per profile
OWN_PREFIX = "own-"
_OWN: ContextVar[Tuple[Provider, ...]] = ContextVar("astracore_own_couriers", default=())
OWN_LIMITS = {"min_fee": (0, 1e11), "per_m3": (0, 1e7), "collateral_pct": (0, 100), "max_m3": (1, 1e7),
              "per_jump": (0, 1e10), "jumps": (0, 200)}
OWN_LABELS = {"min_fee": "The minimum fee", "per_m3": "ISK per m³", "collateral_pct": "The collateral fee",
              "max_m3": "The maximum m³", "per_jump": "The price per jump", "jumps": "The number of jumps"}


def _clean_text(value, limit: int) -> str:
    return re.sub(r"\s+", " ", str(value or "")).strip()[:limit]


def clean_own(data: dict, systems: Iterable[list] = ()) -> dict:
    """One own courier from a form or JSON body, checked and normalised. Raises ValueError with a sentence
    for the pilot. `systems`: the universe list (``[[name, region, security], ...]``) to check and spell the
    pickup and destination with, and to note the pickup's region; empty = accept them as typed."""
    known = {row[0].casefold(): row for row in systems}

    def system(key: str, label: str) -> Tuple[str, str]:
        raw = _station(_clean_text(data.get(key), 100))
        if not raw:
            raise ValueError(f"Enter the {label}.")
        if raw in MARKET_HUBS or not known:
            return raw, ""
        row = known.get(raw.casefold())
        if not row:
            raise ValueError(f"No solar system called {raw}. Pick the {label} from the list.")
        return row[0], row[1]

    name = _clean_text(data.get("name"), 60)
    if not name:
        raise ValueError("Give the courier a name.")
    (pickup, region), (dest, _) = system("pickup", "pickup system"), system("dest", "destination")
    if pickup == dest:
        raise ValueError("The pickup and the destination are the same.")
    out = {"id": re.sub(r"[^a-z0-9]", "", str(data.get("id") or ""))[:16] or secrets.token_hex(4),
           "name": name, "pickup": pickup, "dest": dest, "region": region}
    for key, (lo, hi) in OWN_LIMITS.items():
        raw = str(data.get(key) if data.get(key) is not None else "").replace(",", "").replace(" ", "").strip()
        if key == "jumps" and raw == "":
            out[key] = None          # looked up from the gate route when a price per jump needs it
            continue
        try:
            value = float(raw or 0)
        except ValueError:
            raise ValueError(f"{OWN_LABELS[key]} must be a number.") from None
        if not lo <= value <= hi:
            raise ValueError(f"{OWN_LABELS[key]} must be between {lo:,.0f} and {hi:,.0f}.")
        out[key] = int(value) if key == "jumps" else value
    if out["per_m3"] <= 0 and out["per_jump"] <= 0 and out["min_fee"] <= 0:
        raise ValueError("Enter a minimum fee, an ISK per m³ or a price per jump.")
    out["both_ways"] = data.get("both_ways") is True or str(data.get("both_ways", "")).lower() in ("1", "true", "on")
    out["corp_name"] = _clean_text(data.get("corp_name"), 60)
    try:
        out["corp_id"] = int(data.get("corp_id") or 0) if out["corp_name"] else 0
    except (TypeError, ValueError):
        out["corp_id"] = 0
    return out


def own_provider(entry: dict) -> Provider:
    """A pilot's own courier rates as a provider: one route from the pickup to the destination (and back,
    when it hauls both ways), named and assigned as the pilot entered it."""
    route = {"origin": entry["pickup"], "dest": entry["dest"], "min_fee": float(entry.get("min_fee") or 0),
             "per_m3": float(entry.get("per_m3") or 0), "collateral_pct": float(entry.get("collateral_pct") or 0),
             "max_m3": float(entry.get("max_m3") or 0), "frequency": "",
             "per_jump": float(entry.get("per_jump") or 0), "jumps": int(entry.get("jumps") or 0)}
    routes = [route] + ([{**route, "origin": route["dest"], "dest": route["origin"]}] if entry.get("both_ways") else [])
    return Provider(id=OWN_PREFIX + str(entry["id"]), name=entry["name"], full_name=entry["name"],
                    corp_name=entry.get("corp_name") or entry["name"], corp_id=int(entry.get("corp_id") or 0),
                    site="", about="Your own courier rates.", recorded="", fallback=tuple(routes),
                    pickup_regions={entry["pickup"]: entry["region"]} if entry.get("region") else {}, own=True)


def use_own(entries: Optional[Iterable[dict]]) -> None:
    """Price couriers for this request with these own courier rates (one profile's ``Settings.own_couriers``)
    next to the built-in providers. Entries that don't read are skipped."""
    out = []
    for e in list(entries or [])[:OWN_MAX]:
        try:
            out.append(own_provider(e))
        except (KeyError, TypeError, ValueError):
            continue
    _OWN.set(tuple(out))


def own_providers() -> List[Provider]:
    return list(_OWN.get())


def known_providers() -> List[Provider]:
    """Built-in providers and the current profile's own couriers."""
    return PROVIDERS + own_providers()


def provider(pid: str) -> Optional[Provider]:
    return next((p for p in known_providers() if p.id == pid), None)


def active_providers() -> List[Provider]:
    return [p for p in known_providers() if p.active]


def by_corp(corp_id) -> Optional[Provider]:
    """The provider (active or not) a contract's assignee or acceptor belongs to."""
    return next((p for p in known_providers() if corp_id and p.corp_id == corp_id), None)


def pickup_region(system: str) -> str:
    """The region of a known courier pickup ("" if unknown), for when universe data isn't loaded."""
    return next((p.pickup_regions[system] for p in known_providers() if system in p.pickup_regions), "")


# --------------------------------------------------------------------------- tariffs
def _fallback(p: Provider) -> List[dict]:
    return [dict(r) if isinstance(r, dict) else
            dict(zip(("origin", "dest", "min_fee", "per_m3", "collateral_pct", "max_m3", "frequency"), r))
            for r in p.fallback]


def _quotes(p: Provider) -> Dict[str, dict]:
    """Routes this courier's calculator answered, by "origin|dest" ({"at", "route": dict or None})."""
    raw = db.kv_get(p.quotes_key) if p.quoted else None
    return (raw or {}).get("routes") or {}


def provider_routes(p: Provider, quotes: bool = True) -> List[dict]:
    """A provider's routes: its live tariff (or the fallback), plus routes its calculator quoted (`quotes`), which
    replace a recorded route for the same leg; a route it said it doesn't serve drops the recorded one."""
    raw = None if p.own else db.kv_get(p.routes_key)
    routes = raw["routes"] if raw and raw.get("routes") else _fallback(p)
    if quotes and p.quoted:
        asked = _quotes(p)
        routes = [r for r in routes if f"{r['origin']}|{r['dest']}" not in asked]
        routes += [q["route"] for q in asked.values() if q.get("route")]
    return [{**r, "provider": p.id} for r in routes]


def routes_cached() -> List[dict]:
    """Every active provider's routes, each tagged with its provider id."""
    return [r for p in active_providers() for r in provider_routes(p)]


def _client() -> httpx.AsyncClient:
    return httpx.AsyncClient(timeout=20, headers={"User-Agent": user_agent()})


async def refresh_provider(p: Provider) -> List[dict]:
    if not p.source_url or not p.parse:
        return provider_routes(p)
    try:
        async with _client() as c:
            r = await c.get(p.source_url)
            r.raise_for_status()
        routes = p.parse(r.text)
        if routes:
            db.kv_set(p.routes_key, {"at": time.time(), "routes": routes, "source": p.source_url})
    except (httpx.HTTPError, ValueError):
        pass
    return provider_routes(p)


async def refresh_routes() -> List[dict]:
    for p in active_providers():
        await refresh_provider(p)
    return routes_cached()


QUOTE_EVERY = 24 * 3600        # ask a calculator about one route at most once a day
QUOTES_KEPT = 400              # routes kept per courier (the oldest are dropped)


async def refresh_quotes(origins: Iterable[str]) -> int:
    """Ask every active quoting courier for its price from each origin to Jita and Amarr, unless asked within
    the last day. The answer is kept for both directions (these calculators price a route the same both ways).
    A calculator that doesn't answer keeps what it said before. Returns how many routes were asked."""
    asked = 0
    origins = [o for o in dict.fromkeys(_station(o) for o in origins if o) if o not in HUB_STATIONS]
    for p in active_providers():
        if not p.quoted or not origins:
            continue
        stored = dict(_quotes(p))
        now = time.time()
        due = [(o, d) for o in origins for d in HUB_STATIONS
               if now - float((stored.get(f"{o}|{d}") or {}).get("at") or 0) > QUOTE_EVERY]
        if not due:
            continue
        try:
            async with _client() as c:
                for o, d in due:
                    r = await c.get(p.quote_url(o, d))
                    if r.status_code >= 500:
                        continue
                    route = p.parse_quote(r.text)
                    if route:
                        route = {**route, "origin": o, "dest": d}
                    asked += 1
                    for a, b, leg in ((o, d, route), (d, o, route and {**route, "origin": d, "dest": o})):
                        stored[f"{a}|{b}"] = {"at": now, "route": leg}
        except (httpx.HTTPError, ValueError):
            pass
        if len(stored) > QUOTES_KEPT:
            stored = dict(sorted(stored.items(), key=lambda kv: kv[1].get("at") or 0)[-QUOTES_KEPT:])
        db.kv_set(p.quotes_key, {"routes": stored})
    return asked


def quoted_from(origin: str) -> bool:
    """Whether a quoting courier has a route from `origin` to a trade hub (it picks up there itself)."""
    return any(r["origin"] == origin and r["dest"] in HUB_STATIONS
               for p in active_providers() if p.quoted for r in provider_routes(p))


def provider_info(p: Provider) -> dict:
    raw = db.kv_get(p.routes_key) or {}
    return {"at": raw.get("at"), "live": bool(raw.get("routes"))}


def routes_info() -> dict:
    """When the active providers' live tariffs were last read: ``at`` is the oldest (None when one with a
    live source was never read), ``live`` = every one of them has a cached live tariff."""
    infos = [provider_info(p) for p in active_providers() if p.source_url]
    if not infos:
        return {"at": None, "live": False}
    ats = [i["at"] for i in infos]
    return {"at": None if None in ats else min(ats), "live": all(i["live"] for i in infos)}


def courier_origins() -> List[str]:
    """Fixed pickups: systems an active provider picks up from for Jita or Amarr, in provider order. Couriers that
    quote any route they serve aren't fixed pickups (see `quoted_from`)."""
    quoting = {p.id for p in known_providers() if p.quoted}
    out: List[str] = []
    for r in routes_cached():
        if r.get("provider") in quoting:
            continue
        if r["dest"] in HUB_STATIONS and r["origin"] not in HUB_STATIONS and r["origin"] not in out:
            out.append(r["origin"])
    return out


def _jump_fee(r: dict) -> float:
    """The per-contract charge for the jumps of a jump-priced route (0 for route-priced ones)."""
    return float(r.get("per_jump") or 0) * int(r.get("jumps") or 0)


def _tier(r: dict, m3: float) -> Optional[dict]:
    """The volume tier (ship class) one contract of `m3` falls in (None without tiers)."""
    tiers = r.get("tiers") or []
    return next((t for t in tiers if m3 <= t["max_m3"]), tiers[-1]) if tiers else None


def _tier_price(r: dict, m3: float, collateral: float) -> float:
    """The flat price of the route's volume tier for one contract, with its collateral step (0 without tiers)."""
    tier = _tier(r, m3)
    if not tier:
        return 0.0
    rows = tier.get("coll") or [[math.inf, 1, 0]]
    _, mult, add = next((row for row in rows if collateral <= row[0]), rows[-1])
    return float(tier["flat"]) * float(mult) + float(add)


def courier_fee(r: dict, m3: float, collateral: float) -> float:
    """One contract: higher of the minimum fee or (m3 x rate) + (jumps x per-jump price) + (collateral x col%)
    + the volume and collateral tier's price."""
    return max(r["min_fee"], m3 * r["per_m3"] + _jump_fee(r) + collateral * r["collateral_pct"] / 100.0
               + _tier_price(r, m3, collateral))


def contracts_needed(r: dict, m3: float, collateral: float) -> int:
    """Contracts a shipment needs on this route: above the route's maximum m³ or collateral, or the maximum collateral
    of the ship class its contracts need (a PushX freighter's 5 bn, #546), it is split into equal contracts. Never
    more than a limit asks: PushX prices split contracts as one shipment, so splitting to save isn't priced."""
    n = math.ceil(m3 / r["max_m3"]) if r.get("max_m3") else 1
    if r.get("max_collateral"):
        n = max(n, math.ceil(collateral / r["max_collateral"]))
    n = max(1, int(n))
    for _ in range(100):
        cap = float((_tier(r, m3 / n) or {}).get("max_collateral") or 0)
        if not cap or collateral / n <= cap:
            break
        n = max(n + 1, math.ceil(collateral / cap))
    return n


def shipment_fee(r: dict, m3: float, collateral: float) -> float:
    """What a shipment costs on this route: split into equal contracts where a limit says so (`contracts_needed`),
    each paying its own price at its own ship class and collateral step, the minimum fee included (#546: a Humpback
    batch over 60,000 m³ pays it per contract)."""
    n = contracts_needed(r, m3, collateral)
    return n * courier_fee(r, m3 / n, collateral / n)


def paying_m3(r: dict, value_per_m3: float, net_per_m3: float, share: float, most: float) -> Optional[float]:
    """The smallest shipment on route `r`, up to `most` m³, whose fee is at most `share` of its value and still
    leaves something: goods worth `value_per_m3` (the collateral) that net `net_per_m3` per m³ before the part of
    the fee the per-unit values don't cover. Rounded up to 100 m³; None when no shipment up to `most` does."""
    m = 100.0
    while m <= most:
        fee = shipment_fee(r, m, m * value_per_m3)
        if fee <= share * m * value_per_m3 and net_per_m3 * m - (fee - courier_variable(r, m, m * value_per_m3)) > 0:
            return math.ceil(m / 100) * 100.0
        m = max(m + 100.0, m * 1.02)
    return None


def routes_between(origin: str, dest: str, routes: Optional[List[dict]] = None) -> List[dict]:
    """Every route from `origin` to `dest` among the given (default: active providers') routes."""
    return [r for r in (routes or routes_cached()) if r["origin"] == origin and r["dest"] == dest]


def route(origin: str, dest: str, routes: Optional[List[dict]] = None,
          m3: Optional[float] = None, collateral: Optional[float] = None) -> Optional[dict]:
    """The cheapest route from `origin` to `dest` among the given (default: active providers') routes, for a shipment
    of `m3` worth `collateral` (default: a typical one, REFERENCE_M3 worth REFERENCE_COLLATERAL). A real batch names
    its size (#546): 154,000 m³ worth 3.26 bn goes with Red Frog in three contracts, not one PushX freighter."""
    found = routes_between(origin, dest, routes)
    if not found:
        return None
    if not m3 or m3 <= 0:
        m3, collateral = REFERENCE_M3, REFERENCE_COLLATERAL
    coll = REFERENCE_COLLATERAL if collateral is None else float(collateral)
    return min(found, key=lambda r: shipment_fee(r, float(m3), coll))


def frequency_days(r: Optional[dict]) -> Optional[float]:
    """How many days apart a route's scheduled runs are ("Daily" 1, "Weekly" 7, "Every 3 days" 3); None when the
    route has no schedule (it runs when a contract is up)."""
    text = str((r or {}).get("frequency") or "").strip().lower()
    if not text:
        return None
    if "twice a week" in text:
        return 3.5
    if text.startswith(("daily", "every day")):
        return 1.0
    if text.startswith(("weekly", "every week", "once a week")):
        return 7.0
    m = re.search(r"(\d+(?:\.\d+)?)\s*days?", text)
    return float(m.group(1)) if m else None


def pickup_name(origin: str) -> str:
    """Name of the provider whose cheapest route takes goods from `origin` to a trade hub ("courier" if unknown)."""
    best = [r for r in (route(origin, hub) for hub in HUB_STATIONS) if r]
    p = route_provider(min(best, key=lambda r: shipment_fee(r, REFERENCE_M3, REFERENCE_COLLATERAL))) if best else None
    return p.name if p else "courier"


def route_provider(r: Optional[dict]) -> Optional[Provider]:
    return provider(r.get("provider", "")) if r else None


def assignee(r: Optional[dict]) -> str:
    """Who a courier contract on this route is assigned to."""
    p = route_provider(r)
    return p.corp_name if p else "the courier"


def per_contract(r: Optional[dict]) -> bool:
    """Whether a route is priced per contract (a jump-freight or public courier's flat price, a volume and
    collateral tier) rather than per m³. Its price is the same for a small batch as for a full contract, so the
    solve charges it per contract (`contract_charge`, #474) instead of per unit."""
    return bool(r) and (bool(r.get("tiers")) or (bool(r.get("max_collateral")) and not r.get("per_m3")))


def contract_options(r: dict) -> List[dict]:
    """The contracts the solve can buy on per-contract route `r` (#546): one per ship class (volume tier), with the
    room it gives (`load` m³, and `max_collateral` up to the class's or route's limit) at its price for the first
    collateral step (`isk`). A batch then pays the class it needs: 15,000 m³ goes by PushX small ship at 1.5M a warp,
    not at a 950,000 m³ freighter's 2.25M. A higher collateral step isn't in the option: the solve is priced again
    when the batch's real fee is higher (optimizer.plan), so an option is never dearer than the contract it stands for."""
    out = []
    route_cap = float(r.get("max_collateral") or 0)
    for t in r.get("tiers") or [{"max_m3": float(r.get("max_m3") or 0) or REFERENCE_M3}]:
        caps = [c for c in (float(t.get("max_collateral") or 0), route_cap) if c > 0]
        cap = min(caps) if caps else 0.0
        first = next((float(row[0]) for row in t.get("coll") or [] if math.isfinite(row[0])), cap or REFERENCE_COLLATERAL)
        load = float(t["max_m3"])
        out.append({"load": load, "max_collateral": cap, "isk": courier_fee(r, load, min(first, cap) if cap else first),
                    "provider": r.get("provider", "")})
    return _prune(out)


def _prune(options: List[dict]) -> List[dict]:
    """`options` without those that whole copies of a cheaper one always replace (max_collateral 0: no limit)."""
    def copies(o: dict, a: dict) -> float:
        if not a["max_collateral"]:
            by_coll = 1
        elif not o["max_collateral"]:
            by_coll = math.inf
        else:
            by_coll = math.ceil(o["max_collateral"] / a["max_collateral"] - 1e-9)
        return max(math.ceil(o["load"] / a["load"] - 1e-9), by_coll)

    kept: List[dict] = []
    for o in sorted(options, key=lambda o: o["isk"]):
        if not any(a["isk"] > 0 and copies(o, a) * a["isk"] <= o["isk"] for a in kept):
            kept.append(o)
    return kept


def contract_charge(routes) -> dict:
    """What the solve charges for contracts on a per-contract courier leg (#474): `options`, every contract it can buy
    from the leg's per-contract couriers (`contract_options`), a whole number of each; `routes` for the real fee
    (`leg_fee`). The solve's choice is approximate: it may mix classes and steps, where a courier prices the batch as
    one shipment (PushX) or rounds its collateral up (Black Frog), so the plan's headline charges what the batch
    really pays after the solve (optimizer._solve) and the selling step charges per batch."""
    rs = [routes] if isinstance(routes, dict) else [r for r in routes if r]
    # one courier's option can make another's redundant; each option is an integer in the solve, which CBC must
    # finish, so a leg keeps two: the cheapest contract and the cheapest per m³ of the bigger ones
    options = _prune([o for r in rs for o in contract_options(r)])
    if len(options) > 2:
        bigger = [o for o in options[1:] if o["load"] > options[0]["load"]]
        options = options[:1] + ([min(bigger, key=lambda o: (o["isk"] / o["load"], o["isk"]))] if bigger else [])
    return {"options": options, "routes": rs}


def leg_fee(leg: dict, m3: float, collateral: float) -> float:
    """What a batch of `m3` worth `collateral` really pays on a contract leg (`contract_charge`): its cheapest courier."""
    return min(shipment_fee(r, m3, collateral) for r in leg["routes"])


def contract_terms(r: Optional[dict]) -> Tuple[int, int]:
    """Days until a courier contract on this route expires and days to complete it, as its courier asks (#546): Red
    Frog and Black Frog 7 and 7, PushX 3 and 3 (7 days to accept jump freight). A weekly route gets at least a week for
    both: the courier may not move before its next run."""
    p = route_provider(r)
    r = r or {}
    expiration = int(r.get("expiration_days") or (p.expiration_days if p else 7))
    completion = int(r.get("completion_days") or (p.completion_days if p else 3))
    if "week" in str(r.get("frequency") or "").lower():
        expiration, completion = max(expiration, 7), max(completion, 7)
    return expiration, completion


def speed_text(r: Optional[dict]) -> str:
    """How soon a courier batch reaches the market, from its route's terms: "weekly courier, up to 7 days"."""
    freq = str((r or {}).get("frequency") or "").strip().lower()
    return f"{freq + ' ' if freq else ''}courier, up to {contract_terms(r)[1]} days"


def courier_variable(r: dict, m3: float, collateral: float) -> float:
    """The part of a shipment's fee the per-unit values carry (`unit_cost`); the rest (a minimum fee, a price per
    contract) is the batch's top-up."""
    return unit_cost(r, m3, collateral)


def unit_cost(r: dict, volume: float, collateral_value: float) -> float:
    """What the per-unit values charge for shipping on route `r`: the per-m³ part of its fee, and nothing for a
    route priced per contract, which the solve charges per contract instead (#474)."""
    return 0.0 if per_contract(r) else courier_variable_per_unit(r, volume, collateral_value)


def _isk_short(v: float) -> str:
    return f"{v / BN:,.2f}".rstrip("0").rstrip(".") + " bn" if v >= BN else f"{v / M:,.1f}".rstrip("0").rstrip(".") + "M"


def price_text(r: dict) -> str:
    """A per-contract route's price in words for the Couriers page ("" for a route priced per m³)."""
    tiers = r.get("tiers") or []
    if tiers:
        parts = []
        for t in tiers:
            row = (t.get("coll") or [[0, 1, 0]])[0]
            parts.append(f"{_isk_short(float(t['flat']) * row[1] + row[2])} up to {t['max_m3']:,.0f} m³")
        first = (tiers[0].get("coll") or [[0]])[0][0]
        return " · ".join(parts) + (f" (collateral up to {_isk_short(first)})" if first else "")
    if r.get("max_collateral") and not r.get("per_m3"):
        return _isk_short(r["min_fee"]) + (f" ({int(r['jumps'])} jumps)" if r.get("jumps") else "")
    return ""


def tariff_text(r: dict) -> str:
    """The fee rule of one route in words, for checklists."""
    if r.get("tiers"):
        p = route_provider(r)
        return (f"{p.name if p else 'the courier'}’s price by volume and collateral (see Couriers), "
                f"at most {r['max_m3']:,.0f} m³" + (f" and {r['max_collateral'] / BN:g} bn collateral" if r.get("max_collateral") else "")
                + " per contract")
    jumps = (f" + {int(r.get('jumps') or 0)} jumps × {float(r.get('per_jump') or 0):,.0f}"
             if r.get("per_jump") else "")
    return f"max({r['min_fee']:,.0f}, m³ × {r['per_m3']:,.0f}{jumps} + {r['collateral_pct']:g}% of collateral)"


def courier_variable_per_unit(r: dict, volume: float, collateral_value: float) -> float:
    """Per-unit cost ignoring the minimum fee (used for valuing products). A per-jump charge is spread over
    a full contract, so a courier priced only by the jump isn't valued as free; so is a per-contract route's price,
    for a full contract of goods worth as much per m³ (limited by the route's maximum collateral)."""
    if (r.get("tiers") or r.get("max_collateral")) and volume > 0 and r.get("max_m3"):
        density = collateral_value / volume
        full = r["max_m3"]
        if r.get("max_collateral") and density > 0:
            full = min(full, r["max_collateral"] / density)
        return courier_fee(r, full, full * density) / full * volume
    per_m3 = r["per_m3"] + (_jump_fee(r) / r["max_m3"] if r.get("max_m3") else 0.0)
    return volume * per_m3 + collateral_value * r["collateral_pct"] / 100.0


def paste_list(items: Dict[str, float]) -> str:
    """EVE inventory paste format (name<TAB>qty) - works in multibuy, appraisal and buyback tools."""
    return "\n".join(f"{name}\t{int(q)}" for name, q in sorted(items.items()) if q >= 1)
