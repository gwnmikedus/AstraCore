"""Buybacks AstraCore can value PI products at: a buyer that pays a share of the Jita buy price where you are.

Buybacks are their own list, apart from couriers (issue #430). Every buyback is one ``Buyback``:

* the built-in ones in ``BUILT_IN`` (public services with published terms, credited in docs/third-party.md), each
  active by default or not; ``ASTRACORE_BUYBACKS`` (comma-separated ids) overrides which are offered;
* the pilot's own (``own(settings)``): the alliance or corp buyback they enter for their profile, with its name,
  station or system, % of Jita buy for P1 and for P2–P4, the tiers it refuses, who the contract goes to and an
  optional site link. It is offered whenever it has a name.

``for_settings(settings)`` is the buyback a profile sells to (or None): the one it picked (``settings.buyback_id``: ``"own"`` or a
built-in id), otherwise its own buyback when it entered one, otherwise the first active built-in.

A buyback's capacity isn't published, and AstraCore doesn't check that a pilot may use it (membership, accepted
items): the pilot confirms that with the buyback. Add a public buyback only from its own published terms and credit it.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import List, Optional, Tuple

from astracore import config

OWN = "own"
TIERS = (1, 2, 3, 4)


@dataclass(frozen=True)
class Buyback:
    id: str
    name: str                       # in running text ("Dracarys buyback")
    pct: float                      # % of Jita buy paid for P2–P4
    pct_p1: float                   # % of Jita buy paid for P1
    refused: Tuple[int, ...] = ()   # tiers it doesn't take
    location: str = ""              # station or system where the contract is made ("" = your drop-off)
    contract_to: str = ""           # who the Item Exchange contract is assigned to ("" = the buyback's name)
    site: str = ""                  # where the list is appraised / terms are published
    corp_id: int = 0                # contracts to this corporation are recognised on Operate
    about: str = ""                 # one line for the reference page
    terms: str = ""                 # the published terms, as recorded
    recorded: str = ""              # when the terms were taken from the source
    status: str = ""                # shown when inactive ("Stopped in November 2026.")
    active_default: bool = True
    home_only: bool = True          # offered only from a drop-off in a home-market region (built-ins)

    @property
    def own(self) -> bool:
        return self.id == OWN

    @property
    def active(self) -> bool:
        if self.own:
            return bool(self.name)
        return self.id in config.BUYBACKS if config.BUYBACKS else self.active_default

    @property
    def assign_to(self) -> str:
        return self.contract_to or self.name

    def fraction(self, tier: int) -> float:
        """Share of the Jita buy price it pays for a product of this tier (0 = refused)."""
        if tier in self.refused:
            return 0.0
        return max(0.0, min(100.0, self.pct_p1 if tier <= 1 else self.pct)) / 100.0

    def accepted(self) -> List[int]:
        return [t for t in TIERS if self.fraction(t) > 0]

    def rates(self) -> str:
        """Its terms in one line: "90% of Jita buy for P2–P4, P1 refused"."""
        def pct(v: float) -> str:
            return f"{v:g}%"
        parts, refused = [], [t for t in TIERS if self.fraction(t) <= 0]
        p1 = self.fraction(1) > 0
        high = [t for t in (2, 3, 4) if self.fraction(t) > 0]
        if p1 and high and self.pct_p1 == self.pct:
            parts.append(f"{pct(self.pct)} of Jita buy for {_tiers([1] + high)}")
        else:
            if high:
                parts.append(f"{pct(self.pct)} of Jita buy for {_tiers(high)}")
            if p1:
                parts.append(f"{pct(self.pct_p1)} for P1" if high else f"{pct(self.pct_p1)} of Jita buy for P1")
        if refused:
            parts.append(f"{_tiers(refused)} refused")
        return ", ".join(parts) or "refuses every tier"

    def serves(self, local: bool) -> bool:
        """Offered from this drop-off: a pilot's own buyback always (they told us they use it); a built-in only from
        a home-market region when it is limited to one."""
        return self.active and (local or not self.home_only)

    def summary(self) -> dict:
        """What the wizard and the plan pages show about it."""
        d = asdict(self)
        d.update(own=self.own, assign_to=self.assign_to, accepted=self.accepted(), refused=list(self.refused),
                 rates=self.rates())
        return d


def _tiers(tiers) -> str:
    """[2, 3, 4] -> "P2–P4", [1, 3] -> "P1 and P3"."""
    tiers = sorted(tiers)
    if len(tiers) > 2 and tiers == list(range(tiers[0], tiers[-1] + 1)):
        return f"P{tiers[0]}–P{tiers[-1]}"
    names = [f"P{t}" for t in tiers]
    return names[0] if len(names) == 1 else ", ".join(names[:-1]) + " and " + names[-1]


VOC = Buyback(
    id="voc", name="VOC buyback", pct=90.0, pct_p1=0.0, refused=(1,),
    location="7G-QIG", contract_to="United East-Indian Compagnie", corp_id=98527816,
    site="https://buyback.vochauling.com/",
    about="VOC Hauling's buyback in Delve (7G-QIG, Q-02UL, RF-K9W).",
    terms="90% of Jita buy for P2–P4, P1 refused (appraisal at 7G-QIG).",
    recorded="10 October 2026", status="Stopped in November 2026.", active_default=False,
)

# Public buybacks with published terms. Alliance-internal programmes belong in a pilot's own buyback, not here.
BUILT_IN: List[Buyback] = [VOC]


def built_in(bid: str) -> Optional[Buyback]:
    return next((b for b in BUILT_IN if b.id == bid), None)


def active_built_in() -> List[Buyback]:
    return [b for b in BUILT_IN if b.active]


def by_corp(corp_id) -> Optional[Buyback]:
    """The built-in buyback (active or not) a contract's assignee belongs to."""
    return next((b for b in BUILT_IN if corp_id and b.corp_id == corp_id), None)


def refused_tiers(values) -> Tuple[int, ...]:
    out = []
    for v in values or ():
        try:
            t = int(v)
        except (TypeError, ValueError):
            continue
        if t in TIERS and t not in out:
            out.append(t)
    return tuple(sorted(out))


def own(settings) -> Optional[Buyback]:
    """The buyback this profile entered itself, or None without a name."""
    name = str(getattr(settings, "buyback_name", "") or "").strip()
    if not name:
        return None
    return Buyback(id=OWN, name=name, pct=float(settings.buyback_pct or 0), pct_p1=float(settings.buyback_pct_p1 or 0),
                   refused=refused_tiers(settings.buyback_refused), location=str(settings.buyback_location or "").strip(),
                   contract_to=str(settings.buyback_contract_to or "").strip(), site=safe_url(settings.buyback_site),
                   home_only=False)


def for_settings(settings) -> Optional[Buyback]:
    """The buyback this profile sells to, or None when none is configured or the picked one isn't offered."""
    pick = str(getattr(settings, "buyback_id", "") or "")
    mine = own(settings)
    if pick == OWN:
        return mine
    if pick:
        b = built_in(pick)
        return b if b and b.active else None
    if mine:
        return mine
    return next(iter(active_built_in()), None)


def safe_url(url) -> str:
    """A link a pilot typed, kept only when it is an http or https address (never javascript: or data:)."""
    url = str(url or "").strip()
    return url if url.lower().startswith(("https://", "http://")) and " " not in url else ""
