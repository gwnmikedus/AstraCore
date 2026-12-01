"""AstracorePI preferences: everything the planner can be tuned with.

Stored per profile in `module_settings` (module "pi"). A few instance-wide values
(the solver time limit) are admin settings: the admin edits them and they override
whatever a profile has stored. A profile's own buyback (issue #430) is stored per profile.
"""
from __future__ import annotations

import json
import re
from dataclasses import asdict, dataclass, field, fields
from typing import List, Optional, Tuple

# Instance-wide values: only the admin profile may change them (kept in the `admin_settings` kv).
ADMIN_FIELDS = ("solver_time_limit",)
# Wizard bookkeeping: saved with the settings, but no plan depends on it.
UI_FIELDS = ("guide_step", "answered")
# The buyback a profile sells to (static_data/buyback.py): which one, and the one it entered itself. Before #430
# buyback_pct / buyback_pct_p1 were instance-wide admin values for a courier's buyback; they are now the own buyback's
# terms, and a buyback only exists once it has a name, so values left from then create none.
BUYBACK_FIELDS = ("buyback_id", "buyback_name", "buyback_location", "buyback_pct", "buyback_pct_p1",
                  "buyback_refused", "buyback_contract_to", "buyback_site")
# What stays live when Operate follows the active plan (issue #242): the settings page's economics (taxes,
# customs, yields) describe the game and your skills today, not a choice the plan made. Everything else
# (area, sliders, selling channels, shipping rhythm, buying, the hour value) is a wizard answer: Operate
# uses the one saved with the active plan, so exploring the wizard doesn't change advice for that plan. Which buyback
# you sell to and its terms are a fact about your alliance today, like taxes: live too (whether to use it is an answer).
LIVE_FIELDS = ADMIN_FIELDS + UI_FIELDS + BUYBACK_FIELDS + ("poco_tax_pct", "taxes_from_skills", "sales_tax_pct",
                                                           "broker_fee_pct", "stack_yield_pct", "head_yield_per_hour",
                                                           "auto_calibrate", "own_couriers", "compare_isk_hour")
# Edited only through their own form (store.save_own_courier), never by a settings body or form.
OWN_FIELDS = ("own_couriers",)
# Server-side limits for free text a profile can store (issue #92): generous for real use, small enough
# that a crafted request can't fill the database. Longer values are cut, extra list entries dropped.
TEXT_LIMITS = {"extra_area": 500, "hub_system": 100, "home_system": 100, "self_haul_ship": 20, "buyback_name": 60,
               "buyback_location": 100, "buyback_contract_to": 100, "buyback_site": 300, "buyback_id": 30}
TEXT_MAX = 200          # any other text field
LEGACY_BUY_STEP = 4     # Buying position before Home was added; only for pre-Buying saved setups
LIST_MAX = 200          # entries in a list setting (constellations, excluded products, answered questions)
LIST_ITEM_MAX = 100     # characters per text entry
KEEP_MAX = 10           # products you use yourself (#509)


@dataclass
class Settings:
    """Everything the planner can be tuned with. Persisted as JSON in the DB."""

    # --- Space (step 2) ----------------------------------------------------------
    home_system: str = ""                       # explicit home; fixes the drop-off and travel origin
    auto_area: bool = False                     # compare nearby areas instead of manual constellations
    extra_area: str = ""                         # extra names (region/constellation/system)
    selected_constellations: List[int] = field(default_factory=list)
    hub_system: str = ""                         # drop-off / hub; empty = auto (prefers a courier pickup)

    # --- Live sliders (step 3) ----------------------------------------------------
    effort: int = 30            # the goal: 0 = set and forget, 50 = balanced, 100 = max ISK
    max_tier: int = 4           # highest product tier allowed (1 = only sell P1)
    max_systems: int = 3        # 0 = unlimited
    max_jumps: int = 3          # from hub
    cycle_days: float = 3.0     # extractor program length
    per_planet: int = 1         # max of your colonies per planet
    cross_character: bool = False  # characters may supply each other's factories
    cross_character_set: bool = False  # the pilot chose Teamwork themselves (else it follows the tier: auto_teamwork)
    fly_together: bool = False     # the characters fly their visit rounds together (multiboxed accounts, #499)
    rounds_anyway: bool = False    # you're out in your travel range anyway (ratting, roaming): its flying isn't a PI trip
    product_blacklist: List[str] = field(default_factory=list)
    keep_products: List[str] = field(default_factory=list)   # "Coolant 3000": products you use yourself, units a week (#509)

    # --- Turning products into ISK (live) ------------------------------------------
    use_buyback: bool = True         # sell to the buyback, when one is configured (below)
    use_jita: bool = True            # courier to Jita
    use_amarr: bool = True           # courier to Amarr
    use_local: bool = True           # home-market buy orders
    use_coalition: bool = True       # courier to coalition markets (static_data/destinations.py) when couriering
    use_self_haul: bool = False      # own trips to trade hubs; the trip is charged in the solve (planner/haul.py)
    self_haul_ship: str = "gate"     # "gate" = a freighter through gates, else the jump freighter's hull (#427)
    self_haul_anyway: bool = False   # you fly to the hub anyway: the trip's time isn't charged, the cargo must fit
    self_haul_anyway_fuel: bool = False  # ... but a jump freighter's isotopes still are
    use_sell_orders: bool = False    # list sell orders in Jita/Amarr (more ISK, more effort)
    ship_every_days: int = 7         # how often you ship / sell a batch
    own_couriers: List[dict] = field(default_factory=list)   # your own courier rates (#428, carrier.clean_own)

    # --- Buying inputs (live) -----------------------------------------------------
    buy_inputs: bool = True          # factories may run on P1-P3 bought at Jita, Amarr or the home market
    input_budget_isk: float = 0.0    # ISK you want tied up in bought inputs; 0 = no limit

    # --- Wizard state (was browser localStorage) ----------------------------------
    hour_isk: float = -1.0          # retired (#464): always -1, the goal sets how extra effort is weighed
    # What you make an hour elsewhere (ratting, missions...), all your accounts together; 0 = not given. Only to
    # compare a plan's trips with (#497): never what the planner weighs time at, so a ratting rate can't empty a plan.
    compare_isk_hour: float = 0.0
    guide_step: int = 0             # where the plan wizard was left
    answered: List[str] = field(default_factory=list)   # wizard questions the user has answered

    # --- Buyback (static_data/buyback.py, #430) -----------------------------------
    buyback_id: str = ""             # "" = your own if entered, else the first active built-in; "own" or a built-in id
    buyback_name: str = ""           # your alliance / corp buyback; empty = you haven't entered one
    buyback_location: str = ""       # station or system where you contract it ("" = your drop-off)
    buyback_pct: float = 90.0        # your buyback, % of Jita buy for P2-P4
    buyback_pct_p1: float = 90.0     # your buyback, % of Jita buy for P1
    buyback_refused: List[int] = field(default_factory=list)   # tiers your buyback doesn't take
    buyback_contract_to: str = ""    # who the Item Exchange contract goes to ("" = the buyback's name)
    buyback_site: str = ""           # its appraisal or terms page (http/https only)

    # --- Economics (settings page) ---------------------------------------------
    # Fallback where your customs offices can't be read from ESI (export; import is half, economics.import_tax).
    # 10% is CCP's documented base rate for highsec customs offices (Rubicon "POCOs in hi-sec" news; EVE University
    # "Tax"), in the middle of what pilots report there (about 5-25%). No source gives typical lowsec or Skyhook rates;
    # alliances often tax members less, so 10% is the cautious single default (#555, checked 2026-12-01).
    poco_tax_pct: float = 10.0
    taxes_from_skills: bool = True   # sales tax / broker fee from the selling character's skills
    sales_tax_pct: float = 4.5       # used when taxes_from_skills is off
    broker_fee_pct: float = 3.0
    stack_yield_pct: float = 70.0    # yield of each extra colony extracting the same P0 on a planet
    head_yield_per_hour: float = 1000.0  # P0/hour/head at richness 1.0 on a 3-day cycle
    auto_calibrate: bool = True          # use real extractor data from ESI when available
    solver_time_limit: int = 6

    @classmethod
    def from_json(cls, raw: Optional[str]) -> "Settings":
        s = cls()
        if raw:
            data = json.loads(raw)
            for f in fields(cls):
                if f.name in data:
                    setattr(s, f.name, data[f.name])
            s.hour_isk = -1.0   # retired (#464): an own value of your time is no longer used
            if not isinstance(s.own_couriers, list):
                s.own_couriers = []
            s.own_couriers = [c for c in s.own_couriers if isinstance(c, dict)]
            if "buy_inputs" not in data and int(s.guide_step or 0) >= LEGACY_BUY_STEP:
                # Saved before Buying was introduced (#225): retain its historical index migration.
                # The guided UI resumes by answered question IDs when Home has not been confirmed.
                s.guide_step = int(s.guide_step) + 1
        return s

    def to_json(self) -> str:
        return json.dumps(asdict(self))

    def for_plan(self, plan_settings: Optional[dict]) -> "Settings":
        """These settings as a saved plan made them: its wizard answers, with today's LIVE_FIELDS.
        No stored settings (no plan): these settings unchanged."""
        if not plan_settings:
            return self
        out = Settings.from_json(json.dumps(plan_settings))
        for name in LIVE_FIELDS:
            setattr(out, name, getattr(self, name))
        return out

    def solve_json(self) -> str:
        """The settings a plan depends on, for cache keys: without where the guided setup was left."""
        data = asdict(self)
        for name in UI_FIELDS:
            data.pop(name, None)
        data.pop("hour_isk", None)   # retired (#464): never part of what a plan depends on
        data.pop("compare_isk_hour", None)   # only compared with, never planned with (#497)
        return json.dumps(data, sort_keys=True)

    def update(self, data: dict) -> None:
        """Apply values from a JSON body or HTML form, coercing to each field's type."""
        bools = set(data.get("__bool_fields__", []))
        for f in fields(self):
            if f.name in OWN_FIELDS or f.name == "hour_isk":   # hour_isk: retired (#464)
                continue
            cur = getattr(self, f.name)
            if isinstance(cur, bool):
                if f.name in data and isinstance(data[f.name], bool):
                    setattr(self, f.name, data[f.name])
                elif f.name in bools or f.name in data:
                    setattr(self, f.name, f.name in data and data[f.name] not in ("", "0", "false", "off"))
            elif f.name in data:
                try:
                    self._set(f.name, cur, data[f.name])
                except (TypeError, ValueError):
                    continue   # a value that doesn't parse leaves the setting as it was

    # Sensible bounds for numbers a pilot can type: out-of-range values are clamped, not stored as is.
    LIMITS = {
        "effort": (0, 100), "max_tier": (1, 4), "max_systems": (0, 50), "max_jumps": (0, 20),
        "cycle_days": (1, 30), "per_planet": (1, 3), "ship_every_days": (1, 90), "hour_isk": (-1, 1e12),
        "compare_isk_hour": (0, 1e11),
        "buyback_pct": (0, 100), "buyback_pct_p1": (0, 100), "poco_tax_pct": (0, 100), "sales_tax_pct": (0, 100),
        "broker_fee_pct": (0, 100), "stack_yield_pct": (0, 100), "head_yield_per_hour": (1, 100000),
        "solver_time_limit": (1, 600), "input_budget_isk": (0, 1e13),
    }
    def _set(self, name: str, cur, val) -> None:
        self._set_raw(name, cur, val)          # text and lists are cut to TEXT_LIMITS / LIST_MAX there
        lo_hi = self.LIMITS.get(name)
        if lo_hi:
            setattr(self, name, type(cur)(min(max(getattr(self, name), lo_hi[0]), lo_hi[1])))

    def _set_raw(self, name: str, cur, val) -> None:
        if isinstance(cur, list):
            if isinstance(val, str):
                val = [x.strip() for x in val.split(",") if x.strip()]
            val = list(val)[:LIST_MAX]
            if name == "selected_constellations":
                val = [int(x) for x in val]
            elif name == "keep_products":
                val = [str(x)[:LIST_ITEM_MAX] for x in val[:KEEP_MAX]]
            elif name == "buyback_refused":
                from .static_data.buyback import refused_tiers
                val = list(refused_tiers(val))
            else:
                val = [str(x)[:LIST_ITEM_MAX] for x in val]
            setattr(self, name, val)
        elif isinstance(cur, int):
            setattr(self, name, int(float(str(val or 0).replace(",", "."))))
        elif isinstance(cur, float):
            setattr(self, name, float(str(val or 0).replace(",", ".")))
        else:
            val = str(val)[:TEXT_LIMITS.get(name, TEXT_MAX)]
            if name == "buyback_site":
                from .static_data.buyback import safe_url
                val = safe_url(val)
            setattr(self, name, val)


# How each goal (the guided setup's first question) weighs extra effort, as ISK per hour of extra work: the
# planner takes on more hauling, systems or factory restocks only when they earn at least this much per hour
# they add. Fixed per goal, no longer the pilot's own value of time (#464): PI fills time you wouldn't rat in,
# and above ~150M ISK/h a courier route plans nothing at all. Between 0 and ~90M plans differ by a few percent.
# "Max ISK" counts income only.
GOAL_EFFORT = {"passive": 0, "balanced": 50, "max": 100}
HOUR_DEFAULTS = {"passive": 90e6, "balanced": 45e6, "max": 0.0}


AUTO_TEAMWORK_TIER = 2   # from this tier up there are factories, which other characters' miners can feed


def keep_amounts(s) -> List[Tuple[str, float]]:
    """"Products you use yourself" (#509) as (name as typed, units a week): each entry is a product name and a number,
    "Coolant 3000" or "3k Coolant". An entry without a positive number is left out."""
    out = []
    for entry in (s.get("keep_products") if isinstance(s, dict) else getattr(s, "keep_products", None)) or []:
        words, amount, name = str(entry).split(), None, []
        for w in words:
            m = re.fullmatch(r"(\d+(?:[.,]\d+)?)([kK]?)", w.replace("_", ""))
            if m and amount is None:
                amount = float(m.group(1).replace(",", ".")) * (1000 if m.group(2) else 1)
            else:
                name.append(w)
        if amount and amount > 0 and name:
            out.append((" ".join(name), amount))
    return out


def auto_teamwork(s: "Settings", characters: int) -> bool:
    """Whether the planner lets characters supply each other although the setting is off: as soon as factories are
    allowed (Up to P2 and up), until the pilot has chosen Teamwork themselves. Never for one character. It used to
    start at P3, so Up to P2 planned without it and could show far less than an Up to P4 plan that builds only P2
    (#553): two answers that differ in a setting nobody chose."""
    return (not s.cross_character and not s.cross_character_set and int(s.max_tier) >= AUTO_TEAMWORK_TIER
            and characters > 1)


def goal_of(effort: int) -> str:
    """The guided setup's goal for an effort value: 0 = set and forget, 50 = balanced, 100 = max ISK."""
    return "passive" if effort <= 25 else "balanced" if effort <= 75 else "max"


def hour_value(s) -> float:
    """ISK per hour of extra effort the pilot's goal asks for (HOUR_DEFAULTS), for Settings or a saved plan's
    settings dict (no effort = Balanced). A stored own value (`hour_isk`, retired in #464) is ignored."""
    effort = s.get("effort", 50) if isinstance(s, dict) else getattr(s, "effort", 50)
    try:
        effort = int(effort if effort is not None else 50)
    except (TypeError, ValueError):
        effort = 50
    return HOUR_DEFAULTS[goal_of(effort)]


def time_weights(s: "Settings") -> dict:
    """Penalty weights (ISK per day) for the trips a plan asks (#497): hauling beyond a load per round, each
    character's visit round (a stop per system it visits and its gate jumps from the drop-off; one fleet round for
    characters that fly together, #499), customs-office
    pickups and factory restocks. They use the same minutes as the time estimate the guided setup shows
    (planner/compare.py), valued at the goal's ISK per hour, so the planner and the advice weigh effort the same way.
    What fits in a login you make anyway (restarts, logins, buying) is never charged.
    `self_haul_trips` (per hub key) is your own round trip to Jita / Amarr from the drop-off `s.hub_system`
    (planner/haul.py, #386): the solve charges it per trip (#448), never below a floor hour value, in the chosen
    ship (#427): a jump freighter adds its isotopes, a trip you fly anyway charges no time. `self_haul_isk_per_m3`
    is that trip spread over a full load, only a marginal figure."""
    from .planner import compare, haul
    per_min = hour_value(s) / 60
    # out in your travel range anyway (ratting, roaming): stops and gates cost no PI time, pickups and restocks still do
    fly_min = 0.0 if compare.rounds_anyway(s) else per_min
    stage = int(getattr(s, "stage_jumps", 0) or 0)
    every = compare.visit_every_days(s)
    return {
        # hauling beyond the load each character's round carries anyway (compare.HAULER_LOAD_M3, #497):
        # `free_m3_per_visit` is that load per day for each character stop
        "isk_per_m3": per_min * compare.MIN_PER_60K_M3 / 60000,
        "free_m3_per_visit": compare.HAULER_LOAD_M3 / every,
        # each system a character visits, and each gate jump of its round, once per batch (compare.visit_every_days);
        # a colony that must be collected or restocked sooner adds rounds at `isk_per_minute` (optimizer._travel)
        "isk_per_system": fly_min * compare.travel_minutes(1, 0) / every,
        "isk_per_jump": fly_min * compare.travel_minutes(0, 1) / every,
        "isk_per_minute": fly_min,
        # characters flying together (#499) make one stop per system and one round trip to it, whoever's colonies
        "together": compare.flies_together(s),
        # a customs-office pickup per colony and batch, and a restock per factory and visit: the solve divides
        # `isk_per_restock` by each factory's own rhythm; `isk_per_factory` is one restock per batch
        "isk_per_colony": per_min * compare.MIN_PER_PICKUP / every,
        "isk_per_restock": per_min * compare.MIN_PER_RESTOCK,
        "isk_per_factory": per_min * compare.MIN_PER_RESTOCK / every,
        "self_haul_isk_per_m3": haul.isk_per_m3(s, s.hub_system) if s.use_self_haul else {},
        "self_haul_trips": ({k: {"isk": v, "load": haul.capacity_m3(s)}
                             for k, v in haul.trip_isk(s, s.hub_system).items()} if s.use_self_haul else {}),
        # The round trip to a courier pickup `stage_jumps` gates from the drop-off (#475), charged per trip in the
        # self-haul ship's loads. `stage_jumps` is set on the solve's settings by the planner, not saved.
        "stage_trip": ({"isk": haul.stage_trip_isk(s, stage), "load": haul.capacity_m3(s)}
                       if stage > 0 and not s.use_self_haul else {}),
        # Courier legs priced per contract (#474, selling.contract_legs), set on the solve's settings by the planner.
        "contract_legs": dict(getattr(s, "contract_legs", None) or {}) if not s.use_self_haul else {},
    }
