"""Plain-English help for AstraCore PI: the glossary page (/pi/glossary) and the short "?" answers.

Every "?" in the guided setup and the plan result takes its words from `answers()`, so the browser and
the server show the same text, and its "More" link points at a glossary entry here (`/pi/glossary#<id>`).
Keep answers to 1-3 friendly sentences; the glossary entry can say a little more.
"""
from __future__ import annotations

from typing import Any, Dict, List

from .intel import richness as rich
from .planner import compare, haul
from .static_data import dalshooth

GLOSSARY_URL = "/pi/glossary"

# (id, term, text): the order they appear on the glossary page.
GLOSSARY: List[Dict[str, str]] = [
    {"id": "isk-vs-time", "term": "ISK versus your time",
     "text": "PI earns while you're offline. Of the time it asks, restarts and logins work from anywhere, in logins "
             "you make anyway, so they're never weighed. Trips are: the stops at your colonies' systems, customs-office "
             "pickups, hauling beyond a load per round, and factory restocks. What your goal sets is how much an extra "
             "trip has to earn before the planner takes it on, so a slot can stay free when nothing near enough pays "
             "for the trip. Set and forget asks about 90M ISK for each extra hour of trips, Balanced about 45M, and "
             "Maximum ISK takes any extra ISK. AstraCore doesn't weigh trips at your ratting rate: a high rate charged "
             "on every trip leaves no plan at all. Instead the plan says what its trips earn an hour, and you can hold "
             "that against what you make elsewhere. This weighing never comes off the income shown. That's why a plan "
             "can leave a little ISK on the table: it's the one that saves you trips. A wider "
             "area or more processing never shows less ISK than a narrower answer it includes: when its own plan "
             "comes out lower, it shows that answer's plan. Differences under about 1% or 3.5M ISK a week count as "
             "about the same."},
    {"id": "time-estimate", "term": "Your time per week",
     "text": "A rough yardstick, the same for every plan, so answers can be compared fairly. It comes in two parts. "
             "In your logins: extractor restarts, logins, buying inputs and sell-order upkeep, all from anywhere. "
             "Trips: each character's round through its systems and the gate jumps on the way (one round for "
             "characters that fly together), customs-office "
             "pickups, the trip to a courier pickup away from your drop-off, hauling beyond a load per round, "
             "factory restocks once per visit, transfers and contracts. Only trips take time from what you'd do "
             "otherwise, so only trips are weighed and compared with what you make an hour. It's not a stopwatch: use "
             "it to compare, not to schedule your evening."},
    {"id": "p0-p4", "term": "P0 to P4",
     "text": "The tiers of PI products. P0 is the raw resource your extractors pull from a planet. A miner colony "
             "turns it into P1. Factory colonies combine P1 into P2, P2 into P3, and P3 (sometimes with P1) into P4. "
             "Each step is worth more per m³, so there's less to haul, but every factory needs feeding."},
    {"id": "higher-tiers", "term": "Why higher tiers are rare",
     "text": "A factory only pays if enough input reaches it. One P3 factory eats the output of many miners, every "
             "factory takes a slot a miner could have used, and only some planets can host one. So on your own "
             "production alone, \"Up to P4\" often gives the same plan as \"Up to P2\". Buying inputs changes that: "
             "factories then run on P1-P3 from the market, and P3 or P4 pays when the market prices leave a margin."},
    {"id": "buying-inputs", "term": "Buying inputs",
     "text": "Factories can run on P1, P2 or P3 you buy in Jita, Amarr or your home market instead of only on what your own "
             "miners make. That's how most pilots make P3 and P4: a few factory planets fed from the market. The "
             "planner counts the price, the courier to your drop-off and customs, buys at most 10% of what those "
             "markets trade a day, and stays within your budget for ISK tied up in inputs. Operate lists what to buy "
             "for each restock."},
    {"id": "yield", "term": "Yield estimate and calibration",
     "text": "Yield is how much P0 an extractor head pulls per hour. Until your extractors have run, AstraCore uses an "
             "estimate, scaled by planet richness and how long your extraction program runs. Once your colonies have "
             "run a while, it measures the real rate from ESI (calibration) and plans with that instead."},
    {"id": "richness", "term": "Planet richness",
     "text": f"How much a planet's deposits yield compared with an average planet: 1.0× is average, 1.25× a quarter "
             f"more. ESI can't show it; only a scan in game does. Until you scan, AstraCore estimates it from the "
             f"system's security (high-sec {rich.sec_multiplier(0.5):g}×, low-sec {rich.sec_multiplier(0.3):g}×, "
             f"null-sec {rich.sec_multiplier(0.0):g}× to {rich.sec_multiplier(-1.0):g}×, richer the lower the "
             "security), or measures it from your own extractors once they have run there. On a plan row, press the "
             "richness of a planet and pick what your scan showed (poor, average, good or rich): the plan is worked "
             "out again with it. Factory planets extract nothing, so they have no richness to set."},
    {"id": "shared-deposits", "term": "Shared deposits",
     "text": "Several of your characters can each have a colony on the same planet. When they extract the same "
             "resource, they share its deposits, so each extra colony is counted at a lower yield (by default the "
             "second at 70% of the first, the third at 49%). Placing their heads on different hotspots helps."},
    {"id": "drop-off", "term": "Drop-off",
     "text": "The system where you collect your products before selling or shipping them. Choose somewhere you "
             "can reach near your colonies; available selling routes depend on this choice. Your pickup round "
             "starts and ends there."},
    {"id": "batch", "term": "Batch",
     "text": "Everything you sell in one go: the products collected since the last shipment, sent off together "
             "every week, two weeks or month. Bigger batches spread a courier's minimum fee; smaller ones pay out sooner."},
    {"id": "flying-together", "term": "Flying together",
     "text": "Characters on one account can't be online at the same time, so each flies its own round from the "
             "drop-off through the systems of its colonies. Characters on separate accounts that you multibox can fly "
             "one round together: a system they share is one stop, the gates on the way count once, and each still "
             "carries its own hauler load. A character whose colonies need a visit sooner flies those extra rounds "
             "on its own (set it under Travel range, Fine-tune)."},
    {"id": "on-your-way", "term": "On your way",
     "text": "If you rat, roam or patrol the systems in your travel range, a stop at a colony is a short detour, not a "
             "trip of its own. Say so under Travel range, Fine-tune: stops and gates then don't count as PI time, so the "
             "planner can use richer planets further out. Pulling goods out of customs offices, restocking factories "
             "and hauling still count."},
    {"id": "transfer", "term": "Transfer",
     "text": "Moving products between your own characters, for example one character's P1 feeding another's factory. "
             "You move the items in EVE yourself, for example with an item exchange contract."},
    {"id": "buffer", "term": "Buffer",
     "text": "The space on a colony that holds stock between visits: its launchpads, storage facilities and command "
             "center. The buffer decides how many days a factory can run on one restock, or how long a miner can "
             "fill up before you collect."},
    {"id": "restock", "term": "Restock",
     "text": "Bringing a factory its inputs. On each visit you drop off enough for the next few days (as many as its "
             "buffer holds) and take the products made since last time."},
    {"id": "buyback", "term": "Buyback",
     "text": "Selling products to your alliance or corp buyback (or a public one) near home, at a set share of the "
             "Jita buy price. No courier and no waiting, but a bit less ISK. Offered once you enter your buyback (its "
             "name, where it is and its % of Jita buy) at the Selling step or in Plan assumptions."},
    {"id": "courier", "term": "Courier",
     "text": "A hauling service: you give it a courier contract at its pickup and it flies the goods to Jita, "
             "Amarr or a coalition market (such as UALX-3) for a fee, per m³ plus a share of the collateral, with a "
             "minimum per contract. AstraCore plans "
             "with every courier on the Couriers page that runs now (Humpback Whale Logistic of Dracarys.) and takes "
             "the cheapest; it isn't affiliated with them."},
    {"id": "self-haul", "term": "Courier or hauling yourself",
     "text": "By default the plan ships through a courier, so you don't fly cargo out of null yourself. On the Selling step "
             "you can pick your own trip to Jita or Amarr instead: no courier fee, but the trip is yours. AstraCore "
             "estimates its time and weighs it when it chooses the plan, without taking it off the ISK shown. Under "
             "Fine-tune you choose the ship: a freighter through gates, or a jump freighter. If you fly to the hub "
             "anyway, say so there: the trip's time isn't charged then, but the cargo still has to fit. The risk "
             "of losing the cargo is never priced. The plan's Assumptions say which trip was priced and how."},
    {"id": "jump-freighter", "term": "Jump freighter trip",
     "text": f"A jump freighter jumps from cyno to cyno through low- and null-sec to a low-sec system a few gates from "
             f"Jita or Amarr, then takes those gates in. AstraCore works out that route from the star map, with the jump "
             f"range and isotope use of your hull from EVE's static data and your skills (or Jump Drive Calibration, "
             f"Jump Fuel Conservation and Jump Freighters at IV while it hasn't read them). It's an estimate: about "
             f"{haul.MIN_PER_CYNO_JUMP:g} min per cyno jump and {compare.MIN_PER_JUMP:g} min per gate, "
             f"{haul.JF_CAPACITY_M3:,} m³ per load, and isotopes at the Jita sell price. Your cyno alt, jump "
             f"fatigue and loss risk are not priced. From a high-sec drop-off it can't jump, so it takes the gates."},
    {"id": "ccu", "term": "CCU (Command Center Upgrades)",
     "text": "The skill that sets how much CPU and power a command center has, so which templates fit. DalShooth's "
             "factories need level 2 or 3, nullsec miners level 4 and lowsec miners level 5. Below level 2 a "
             "character can't be planned yet."},
    {"id": "poco", "term": "POCO (customs office)",
     "text": "The Player-Owned Customs Office in orbit around a planet. Every time you launch or import products, its "
             "owner charges a tax. AstraCore uses your Settings value, or the real rate where your characters "
             "can read it."},
    {"id": "esi", "term": "ESI",
     "text": "EVE's official API. With your permission, AstraCore reads your colonies, skills, hangars and contracts "
             "through it. It only reads, except sending waypoints to your client if you allow that.",
     "link": "/what-we-read", "link_label": "What we read"},
    {"id": "dalshooth", "term": "DalShooth templates",
     "text": "Free in-game PI templates made by the community (DalShooth's EVE_PI_Templates). AstraCore picks which "
             "template goes on which planet; it never makes templates itself. You load the template in game and place it.",
     "link": dalshooth.REPO_URL, "link_label": "DalShooth's templates on GitHub"},
]
TERMS = {g["id"] for g in GLOSSARY}


def _num(x: float) -> str:
    return f"{x:g}"


def _term_answer(term_id: str, label: str) -> Dict[str, str]:
    entry = next(entry for entry in GLOSSARY if entry["id"] == term_id)
    return {"label": label, "text": entry["text"], "more": term_id}


def time_note() -> str:
    """How the time estimate adds up: the minutes from planner/compare.py, so they can't drift apart. Two parts
    (#497): what fits in a login, and trips (the only part the planner weighs)."""
    c = compare
    return (f"In your logins, from anywhere: {_num(c.MIN_PER_RESTART)} min per extractor restart, "
            f"{_num(c.MIN_PER_LOGIN)} min per login, {_num(c.MIN_PER_PURCHASE)} min to buy inputs per batch and "
            f"{_num(c.MIN_SELL_ORDERS_WEEK)} min a week for sell orders. Trips, the only part the planner weighs: "
            f"for each batch (sooner when storage fills or a factory needs restocking) each character flies from the "
            f"drop-off through its colonies' systems, {_num(c.MIN_PER_SYSTEM_VISIT)} min per system (a system two "
            f"characters visit counts twice, once if they fly together), "
            f"{_num(c.MIN_PER_JUMP)} min per gate jump and {_num(c.MIN_PER_PICKUP)} min per colony pickup, plus "
            f"{_num(c.MIN_PER_RESTOCK)} min per factory restock, {_num(c.MIN_PER_TRANSFER)} min per transfer, "
            f"{_num(c.MIN_PER_BATCH)} min of contracts per batch and any trip to a courier pickup away from your "
            f"drop-off. Each round carries a hauler load ({c.HAULER_LOAD_M3:,.0f} m³) and more counts "
            f"{_num(c.MIN_PER_60K_M3)} min per 60,000 m³.")


def answers(settings: Any = None, head_yield: float = 0.0, calibrated: bool = False) -> Dict[str, Dict[str, str]]:
    """The "?" answers: {key: {"label": what the button asks, "text": 1-3 sentences, "more": glossary id}}."""
    stack = float(getattr(settings, "stack_yield_pct", 70.0) if settings is not None else 70.0)
    second, third = round(stack), round(stack * stack / 100)
    if calibrated:
        yield_text = ("This yield is measured from your own extractors (calibration), so ISK follows what your "
                      "colonies really produce. It updates as they keep running.")
    else:
        yield_text = (f"Until your extractors have run, AstraCore assumes {head_yield:,.0f} P0 an hour per extractor "
                      "head, scaled by planet richness and program length. Build 2–3 colonies and come back: "
                      "the plan then measures the real rate from your extractors.") if head_yield else (
                      "Until your extractors have run, AstraCore estimates the yield. Build 2–3 colonies and "
                      "come back: the plan then measures the real rate from your extractors.")
    return {
        "dropoff": _term_answer("drop-off", "What is a drop-off?"),
        "transfer": _term_answer("transfer", "What is a transfer between characters?"),
        "fleet": _term_answer("flying-together", "How do rounds count when characters fly together?"),
        "roam": _term_answer("on-your-way", "What counts when you're out there anyway?"),
        "batch": _term_answer("batch", "What is a batch?"),
        "isk": {"label": "Why this ISK figure?", "more": "isk-vs-time",
                "text": "The plan weighs ISK against extra trips: hauling, extra systems and factory restocks are "
                        "only taken on when they earn what your goal asks per extra hour of trips, so a plan can leave a bit of "
                        "ISK on the table to save time. A wider or deeper answer never shows less than a narrower one it "
                        "includes: then it shows that answer's plan. Differences under about 1% or 3.5M ISK a week are "
                        "about the same."},
        "time": {"label": "How is your time estimated?", "more": "time-estimate", "text": time_note()},
        "tier": {"label": "Why does a higher tier often give the same plan?", "more": "higher-tiers",
                 "text": "A factory pays only when enough input reaches it: a P3 factory eats the output of many "
                         "miners, each factory takes a miner's slot, and few planets can host one. With bought inputs "
                         "P3 and P4 can pay; the planner adds a factory only when the ISK justifies it."},
        "buy": {"label": "How does buying inputs work?", "more": "buying-inputs",
                "text": "Factories run on P1-P3 bought in Jita, Amarr or the home market, priced with the courier to your "
                        "drop-off and customs. The planner buys at most 10% of what a market trades a day and keeps "
                        "the ISK tied up within your budget. Operate lists what to buy each restock."},
        "yield": {"label": "Why is yield an estimate?" if not calibrated else "How is yield measured?",
                  "more": "yield", "text": yield_text},
        "richness": {"label": "What does the richness on a planet mean?", "more": "richness",
                     "text": "How much the planet's deposits yield against an average planet (1.0×). ESI can't "
                             "show it, so until you scan the planet in game it's an estimate from the system's "
                             "security, or measured from your own extractors there. Press the richness button on a "
                             "planet's row to set what your scan showed."},
        "share": {"label": "What do shared colonies yield?", "more": "shared-deposits",
                  "text": f"Your colonies extracting the same resource on one planet share its deposits: the second "
                          f"one is counted at {second}% of the first, the third at {third}%. Put their extractor "
                          f"heads on different hotspots."},
        "upkeep": {"label": "What do restart, collect and restock mean?", "more": "restock",
                   "text": "Extractors restart from anywhere, no need to fly there. A miner fills its storage "
                           "(launchpads and storage facilities) with products: collect them at the customs office "
                           "before it's full. A factory runs on inputs you bring it: each restock drops off enough "
                           "for the days its storage can hold, and like collecting it needs you in the system."},
        "courier": {"label": "Courier or haul it yourself?", "more": "self-haul",
                "text": "The plan ships through a courier: a contract from its pickup to Jita, Amarr "
                        "or a coalition market, priced per m³ plus collateral with a minimum fee. Your own trip saves the "
                        "fee; the planner weighs its time (and a jump freighter's isotopes), but the ISK shown "
                        "doesn't subtract them, and loss risk is yours."},
    }


def entries() -> List[Dict[str, str]]:
    return GLOSSARY
