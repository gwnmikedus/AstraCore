"""Buybacks are their own list (#430): built-in public buybacks and the alliance or corp buyback a pilot enters.

Synthetic data only: fictional buyback names, stations and links."""
from __future__ import annotations

import json

import pytest

from astracore import config, db
from astracore.modules.pi import store
from astracore.modules.pi.planner import demand, selling
from astracore.modules.pi.settings import Settings
from astracore.modules.pi.static_data import buyback
from test_core import browser, csrf, eve, me, new_id, sso_login  # noqa: F401
from test_planner import BOOKS, pi  # noqa: F401 - shared SDE fixture and books

BIOFUELS, BIOCELLS = 2396, 2329


def own(**extra) -> Settings:
    s = Settings(buyback_name="Fictional Alliance Buyback", buyback_location="Fictional-1 - Alliance Market",
                 buyback_pct=92.0, buyback_pct_p1=85.0, buyback_contract_to="Fictional Industry Corp")
    for k, v in extra.items():
        setattr(s, k, v)
    return s


# --- the list ---------------------------------------------------------------------------
def test_voc_is_built_in_inactive_and_switchable(monkeypatch):
    monkeypatch.setattr(config, "BUYBACKS", [])
    assert buyback.VOC in buyback.BUILT_IN and not buyback.VOC.active
    assert buyback.for_settings(Settings()) is None                      # nobody can value a buyback by default
    monkeypatch.setattr(config, "BUYBACKS", ["voc"])
    bb = buyback.for_settings(Settings())
    assert bb is buyback.VOC and bb.fraction(1) == 0 and bb.fraction(3) == pytest.approx(0.9)
    assert bb.rates() == "90% of Jita buy for P2–P4, P1 refused"


def test_own_buyback_terms_and_refused_tiers():
    bb = buyback.for_settings(own(buyback_refused=[4]))
    assert bb.own and bb.name == "Fictional Alliance Buyback" and bb.assign_to == "Fictional Industry Corp"
    assert (bb.fraction(1), bb.fraction(2), bb.fraction(4)) == (pytest.approx(0.85), pytest.approx(0.92), 0.0)
    assert bb.rates() == "92% of Jita buy for P2 and P3, 85% for P1, P4 refused"
    assert buyback.own(own(buyback_pct_p1=92.0)).rates() == "92% of Jita buy for P1–P4"
    assert buyback.own(own(buyback_contract_to="")).assign_to == "Fictional Alliance Buyback"
    assert buyback.own(Settings(buyback_name="  ")) is None              # a buyback needs a name


def test_which_buyback_a_profile_sells_to(monkeypatch):
    monkeypatch.setattr(config, "BUYBACKS", ["voc"])
    assert buyback.for_settings(own()).own                               # your own one comes first
    assert buyback.for_settings(own(buyback_id="voc")) is buyback.VOC     # unless you picked a built-in
    assert buyback.for_settings(Settings(buyback_id="own")) is None       # picked your own but never entered it
    monkeypatch.setattr(config, "BUYBACKS", [])
    assert buyback.for_settings(own(buyback_id="voc")) is None            # a stopped built-in isn't offered


def test_typed_values_are_cleaned():
    s = Settings()
    s.update({"buyback_site": "javascript:alert(1)", "buyback_refused": ["1", "x", "9", "3", "3"],
              "buyback_pct": "150", "buyback_name": "N" * 500})
    assert s.buyback_site == "" and s.buyback_refused == [1, 3] and s.buyback_pct == 100.0
    assert len(s.buyback_name) == 60
    s.update({"buyback_site": "https://buyback.example.test/appraise"})
    assert s.buyback_site == "https://buyback.example.test/appraise"


# --- selling ------------------------------------------------------------------------------
def test_coverage_offers_your_buyback_away_from_the_home_market(monkeypatch):
    monkeypatch.setattr(config, "BUYBACKS", ["voc"])
    away = selling.coverage("Nowhere-9", None, own())
    assert away["buyback"]["name"] == "Fictional Alliance Buyback" and away["buyback"]["own"]
    assert away["buyback"]["rates"].startswith("92% of Jita buy")
    # A built-in buyback stays limited to a drop-off in a home-market region; without settings there's none.
    assert selling.coverage("Nowhere-9", None, Settings())["buyback"] is False
    assert selling.coverage("Nowhere-9", None)["buyback"] is False


def test_channel_values_use_your_buyback_per_tier(pi):  # noqa: F811
    s = own(buyback_refused=[2])
    assert selling.channel_values(pi, s, BOOKS, BIOFUELS, "Nowhere-9", local=False)["buyback"] == pytest.approx(680.0)
    assert "buyback" not in selling.channel_values(pi, s, BOOKS, BIOCELLS, "Nowhere-9", local=False)
    p2 = selling.channel_values(pi, own(), BOOKS, BIOCELLS, "Nowhere-9", local=False)
    assert p2["buyback"] == pytest.approx(9200.0)
    assert "buyback" not in selling.channel_values(pi, own(use_buyback=False), BOOKS, BIOCELLS, "Nowhere-9", local=False)


def test_buyback_batch_names_the_buyback_and_where_to_contract(pi):  # noqa: F811
    s = own(use_jita=False, use_amarr=False, use_local=False)
    plan = selling.sell_plan(pi, s, BOOKS, "Nowhere-9", {BIOCELLS: 10}, local=False)
    b = plan["batches"][0]
    assert b["channel"] == "buyback" and b["label"] == "Buyback: Fictional Alliance Buyback"
    assert b["contract"]["assign_to"] == "Fictional Industry Corp"
    assert b["contract"]["location"] == "Fictional-1 - Alliance Market"
    assert "for about" in b["contract"]["how"] and "92% of Jita buy" in b["contract"]["how"]
    assert b["note"] == "Take it from Nowhere-9 to Fictional-1 - Alliance Market first: that trip isn't priced."
    # At the buyback's own system: no trip note. With a site: paste the list there.
    s.buyback_site = "https://buyback.example.test/"
    b = selling.sell_plan(pi, s, BOOKS, "Fictional-1", {BIOCELLS: 10}, local=False)["batches"][0]
    assert "note" not in b and b["contract"]["how"].startswith("Paste the list at https://buyback.example.test/")
    sp = selling.sell_plan(pi, s, BOOKS, "Fictional-1", {BIOCELLS: 10}, per_day=False, local=False)
    table = selling.compare_table(pi, s, BOOKS, "Fictional-1", [BIOCELLS], False)
    rows = demand.assess(pi, s, BOOKS, {}, sp, table, {BIOCELLS: 10}, books_at=1.0, history_at=2.0)["rows"]
    assert rows[0]["market_label"] == "Buyback: Fictional Alliance Buyback"


# --- saved settings and plans ------------------------------------------------------------
def test_old_settings_and_admin_percentages_create_no_buyback(monkeypatch):
    monkeypatch.setattr(config, "BUYBACKS", [])
    old = Settings.from_json(json.dumps({"use_buyback": True, "buyback_pct": 85.0, "buyback_pct_p1": 0.0}))
    assert buyback.for_settings(old) is None
    pid = db.create_profile("Old buyback settings")
    db.set_admin_settings({"buyback_pct": 70.0, "buyback_pct_p1": 10.0})   # the instance-wide values before #430
    try:
        assert store.load_settings(pid).buyback_pct == 90.0                  # no longer applied to profiles
    finally:
        db.kv_set("admin_settings", {})
        db.delete_profile(pid)


def test_a_saved_plan_sells_to_todays_buyback():
    plan_settings = json.loads(Settings(buyback_pct=50.0, use_buyback=True).to_json())
    now = own().for_plan(plan_settings)
    assert now.buyback_name == "Fictional Alliance Buyback" and now.buyback_pct == 92.0 and now.use_buyback


# --- pages ---------------------------------------------------------------------------------
def test_wizard_saves_and_removes_your_buyback(browser, eve):  # noqa: F811
    c = browser()
    sso_login(c, eve, new_id(), "Buyback saver")
    pid = me(c)
    h = {"X-CSRF-Token": csrf(c)}
    assert c.post("/pi/api/buyback", json={"buyback_name": " "}, headers=h).status_code == 400
    r = c.post("/pi/api/buyback", headers=h, json={
        "buyback_name": "Fictional Alliance Buyback", "buyback_location": "Fictional-1", "buyback_pct": "92",
        "buyback_pct_p1": "85,5", "buyback_refused": ["4"], "buyback_site": "javascript:alert(1)",
        "effort": 100}).json()
    assert r["buyback"]["name"] == "Fictional Alliance Buyback" and r["buyback"]["refused"] == [4]
    assert r["settings"]["buyback_id"] == "own" and r["settings"]["buyback_site"] == ""
    s = store.load_settings(pid)
    assert (s.buyback_pct, s.buyback_pct_p1, s.effort) == (92.0, 85.5, Settings().effort)   # only buyback fields
    assert db.module_settings(pid, "pi")["buyback_name"] == "Fictional Alliance Buyback"    # stored per profile
    r = c.post("/pi/api/buyback", headers=h, json={"clear": True}).json()
    assert r["buyback"] is None or not r["buyback"]["own"]
    assert store.load_settings(pid).buyback_name == ""


def test_plan_assumptions_page_edits_your_buyback(browser, eve):  # noqa: F811
    c = browser()
    sso_login(c, eve, new_id(), "Buyback form")
    form = {"csrf_token": csrf(c), "buyback_name": "Fictional Corp Buyback", "buyback_location": "Fictional-2",
            "buyback_pct": "88", "buyback_pct_p1": "80", "buyback_refused": ["", "1", "4"],
            "buyback_contract_to": "", "buyback_site": "https://buyback.example.test/"}
    r = c.post("/pi/plan/assumptions", data={**form, "section": "buyback"}, follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"].endswith("#buyback")
    s = store.load_settings(me(c))
    assert (s.buyback_name, s.buyback_refused, s.buyback_site) == ("Fictional Corp Buyback", [1, 4],
                                                                    "https://buyback.example.test/")
    html = c.get("/pi/plan/assumptions").text
    assert 'id="buyback"' in html and "Plans sell to <strong>Fictional Corp Buyback</strong>" in html
    assert "88% of Jita buy for P2 and P3, P1 and P4 refused" in html
    # Unticking every tier clears them (the hidden empty entry is still sent).
    c.post("/pi/plan/assumptions", data={**form, "buyback_refused": [""]}, follow_redirects=False)
    assert store.load_settings(me(c)).buyback_refused == []
