"""Courier (and buyback) providers AstraCore prices hauling with.

Every provider is one ``Provider`` in ``PROVIDERS``: who it is (name, corporation, site), where its
tariff comes from (an optional live source with its own parser, read at most once a day, and
fallback routes recorded by hand), whether it runs a buyback, and whether it is active by default.
The planner uses every *active* provider and, per route, the cheapest one. ``ASTRACORE_COURIERS``
(comma-separated ids) overrides which providers are active without a code change, for example
``humpback,voc`` when VOC runs again.

Contracts are recognised for every known provider, active or not, so older shipments keep counting.

A pilot can add their own courier rates (``Settings.own_couriers``, #428): each becomes a ``Provider`` with
``own=True`` for that profile only. ``use_own`` binds them to the current request (a context variable, so
another profile's request never sees them); every lookup below then includes them next to the built-in ones.

Fee rule: the higher of the minimum fee or m³ × rate + jumps × per-jump price + collateral × col%.
Add a provider only with its consent and credit it (docs/third-party.md).
"""
from __future__ import annotations

import html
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
    buyback_site: str = ""
    buyback_locations: Tuple[str, ...] = ()
    buyback_note: str = ""
    extra: Dict[str, str] = field(default_factory=dict)
    own: bool = False              # a pilot's own courier rates (#428), for their profile only

    @property
    def routes_key(self) -> str:
        return f"courier_routes_{self.id}"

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
    about="Dracarys.' courier service between its home systems and Jita (daily) or Amarr (weekly).",
    recorded="27 November 2026",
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
    ),
)

VOC = Provider(
    id="voc", name="VOC", full_name="VOC Hauling", corp_name="United East-Indian Compagnie", corp_id=98527816,
    site="https://vochauling.com/",
    about="Courier and buyback service in Delve.",
    recorded="10 October 2026", active_default=False, status="Stopped in November 2026.",
    source_url="https://vochauling.com/", parse=parse_voc,
    buyback_site="https://buyback.vochauling.com/", buyback_locations=("7G-QIG", "Q-02UL", "RF-K9W"),
    buyback_note="90% of Jita buy for P2–P4, P1 refused (appraisal at 7G-QIG on 10 October 2026).",
    pickup_regions={s: "Delve" for s in ("7G-QIG", "E3OI-U", "Q-02UL", "RF-K9W")},
    fallback=tuple((o, d, f, m, 1.0, 165_000, "") for o in ("7G-QIG", "E3OI-U", "Q-02UL", "RF-K9W")
                   for d, f, m in ((AMARR, 20_000_000, 650), (JITA, 10_000_000, 1000))),
)

PROVIDERS: List[Provider] = [HUMPBACK, VOC]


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


# --------------------------------------------------------------------------- buyback
def buyback_provider() -> Optional[Provider]:
    return next((p for p in active_providers() if p.buyback_site), None)


def has_buyback() -> bool:
    return buyback_provider() is not None


def buyback_site() -> str:
    p = buyback_provider()
    return p.buyback_site if p else ""


def buyback_locations() -> List[str]:
    return [loc for p in active_providers() for loc in p.buyback_locations]


def pickup_region(system: str) -> str:
    """The region of a known courier or buyback pickup ("" if unknown), for when universe data isn't loaded."""
    return next((p.pickup_regions[system] for p in known_providers() if system in p.pickup_regions), "")


# --------------------------------------------------------------------------- tariffs
def _fallback(p: Provider) -> List[dict]:
    return [dict(r) if isinstance(r, dict) else
            dict(zip(("origin", "dest", "min_fee", "per_m3", "collateral_pct", "max_m3", "frequency"), r))
            for r in p.fallback]


def provider_routes(p: Provider) -> List[dict]:
    raw = None if p.own else db.kv_get(p.routes_key)
    routes = raw["routes"] if raw and raw.get("routes") else _fallback(p)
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
    """Systems an active provider picks up from for Jita or Amarr, in provider order."""
    out: List[str] = []
    for r in routes_cached():
        if r["dest"] in HUB_STATIONS and r["origin"] not in HUB_STATIONS and r["origin"] not in out:
            out.append(r["origin"])
    return out


def _jump_fee(r: dict) -> float:
    """The per-contract charge for the jumps of a jump-priced route (0 for route-priced ones)."""
    return float(r.get("per_jump") or 0) * int(r.get("jumps") or 0)


def courier_fee(r: dict, m3: float, collateral: float) -> float:
    """Higher of the minimum fee or (m3 x rate) + (jumps x per-jump price) + (collateral x col%)."""
    return max(r["min_fee"], m3 * r["per_m3"] + _jump_fee(r) + collateral * r["collateral_pct"] / 100.0)


def route(origin: str, dest: str, routes: Optional[List[dict]] = None) -> Optional[dict]:
    """The cheapest route from `origin` to `dest` among the given (default: active providers') routes."""
    found = [r for r in (routes or routes_cached())
             if r["origin"] == origin and r["dest"] == dest]
    if not found:
        return None
    return min(found, key=lambda r: courier_fee(r, REFERENCE_M3, REFERENCE_COLLATERAL))


def pickup_name(origin: str) -> str:
    """Name of the provider whose cheapest route takes goods from `origin` to a trade hub ("courier" if unknown)."""
    best = [r for r in (route(origin, hub) for hub in HUB_STATIONS) if r]
    p = route_provider(min(best, key=lambda r: courier_fee(r, REFERENCE_M3, REFERENCE_COLLATERAL))) if best else None
    return p.name if p else "courier"


def route_provider(r: Optional[dict]) -> Optional[Provider]:
    return provider(r.get("provider", "")) if r else None


def assignee(r: Optional[dict]) -> str:
    """Who a courier contract on this route is assigned to."""
    p = route_provider(r)
    return p.corp_name if p else "the courier"


def courier_variable(r: dict, m3: float, collateral: float) -> float:
    """The fee of a shipment without the minimum-fee top-up (per-jump charge spread as for valuing)."""
    return courier_variable_per_unit(r, m3, collateral)


def tariff_text(r: dict) -> str:
    """The fee rule of one route in words, for checklists."""
    jumps = (f" + {int(r.get('jumps') or 0)} jumps × {float(r.get('per_jump') or 0):,.0f}"
             if r.get("per_jump") else "")
    return f"max({r['min_fee']:,.0f}, m³ × {r['per_m3']:,.0f}{jumps} + {r['collateral_pct']:g}% of collateral)"


def courier_variable_per_unit(r: dict, volume: float, collateral_value: float) -> float:
    """Per-unit cost ignoring the minimum fee (used for valuing products). A per-jump charge is spread over
    a full contract, so a courier priced only by the jump isn't valued as free."""
    per_m3 = r["per_m3"] + (_jump_fee(r) / r["max_m3"] if r.get("max_m3") else 0.0)
    return volume * per_m3 + collateral_value * r["collateral_pct"] / 100.0


def paste_list(items: Dict[str, float]) -> str:
    """EVE inventory paste format (name<TAB>qty) - works in multibuy, appraisal and buyback tools."""
    return "\n".join(f"{name}\t{int(q)}" for name, q in sorted(items.items()) if q >= 1)
