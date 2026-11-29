"""Admin statistics (#445): aggregates over data AstraCore already keeps, admins left out.

The test database is shared with other modules, so windows use a fixed clock in 2031 (nothing else is that
recent) and totals are compared before and after."""
from __future__ import annotations

from datetime import datetime, timezone
from itertools import count
import time

import pytest

from astracore import config, db
from astracore.core import stats
from test_core import browser, eve, sso_login  # noqa: F401 (fixtures)

NOW = datetime(2031, 3, 15, 12, tzinfo=timezone.utc).timestamp()
DAY = 86_400
_cids = count(93_000_000)
ALLIANCES = {"Stat Alliance One": 99_500_001, "Stat Alliance Two": 99_500_002}


def pilot(c, created, seen=None, alliance=None, admin=False):
    pid = c.execute("INSERT INTO profiles(created_at, last_login_at, display_name) VALUES (?,?,?)",
                    (created, seen, "Stat pilot")).lastrowid
    cid = next(_cids)
    c.execute("INSERT INTO characters(character_id, profile_id, name, alliance_id, alliance_name) VALUES (?,?,?,?,?)",
              (cid, pid, f"Char {cid}", ALLIANCES.get(alliance), alliance))
    if admin:
        config.ADMIN_CHARACTER_IDS.add(cid)
    return pid


def plan(c, pid, created, active=0):
    c.execute("INSERT INTO plan_runs(profile_id, created, active, settings_json, result_json) VALUES (?,?,?,?,?)",
              (pid, created, active, "{}", "{}"))


def test_months_are_utc_calendar_months_ending_with_this_one():
    labels = [m[0] for m in stats._months(datetime(2031, 1, 31, 23, tzinfo=timezone.utc).timestamp())]
    assert labels == ["Aug ’30", "Sep ’30", "Oct ’30", "Nov ’30", "Dec ’30", "Jan ’31"]


@pytest.fixture()
def cleanup():
    yield
    with db.session() as c:
        ids = [r[0] for r in c.execute("SELECT id FROM profiles WHERE display_name = 'Stat pilot'")]
        for table in ("plan_runs", "sessions", "characters"):
            c.executemany(f"DELETE FROM {table} WHERE profile_id = ?", [(i,) for i in ids])
        c.executemany("DELETE FROM profiles WHERE id = ?", [(i,) for i in ids])


def test_statistics_count_pilots_activity_plans_and_alliances_without_admins(monkeypatch, cleanup):
    monkeypatch.setattr(config, "ADMIN_CHARACTER_IDS", set(config.ADMIN_CHARACTER_IDS))
    before = stats.collect(NOW)
    with db.session() as c:
        a = pilot(c, NOW - 2 * DAY, seen=NOW - 3600, alliance="Stat Alliance One")        # March, seen today
        b = pilot(c, NOW - 20 * DAY, seen=NOW - 10 * DAY, alliance="Stat Alliance One")   # February
        pilot(c, NOW - 45 * DAY, alliance="Stat Alliance Two")                           # January, never seen
        boss = pilot(c, NOW - DAY, seen=NOW - 60, alliance="Stat Alliance Two", admin=True)
        c.execute("INSERT INTO sessions(id_hash, profile_id, csrf, created_at, last_seen_at, expires_at) "
                  "VALUES ('stat-session', ?, 'x', ?, ?, ?)", (b, NOW - 30 * DAY, NOW - 5 * DAY, NOW + DAY))
        plan(c, a, NOW - DAY, active=1)
        plan(c, a, NOW - 2 * DAY)
        plan(c, b, NOW - 20 * DAY)
        plan(c, boss, NOW - 60)
    s = stats.collect(NOW)

    assert s["pilots"] - before["pilots"] == 3 and s["characters"] - before["characters"] == 3   # admin left out
    assert [w["count"] for w in s["active"]] == [1, 2, 2]       # a today; b's browser 5 days ago; c never
    months = {m["label"]: m for m in s["months"]}
    assert months["Mar ’31"]["count"] == 1 and months["Mar ’31"]["partial"]
    assert months["Feb ’31"]["count"] == 1 and months["Jan ’31"]["count"] == 1 and not months["Jan ’31"]["partial"]
    assert s["planned"] - before["planned"] == 2 and s["active_plan"] - before["active_plan"] == 1
    assert [(w["pilots"], w["plans"]) for w in s["planning"]] == [(1, 2), (2, 3)]
    alliances = {x["name"]: x["pilots"] for x in s["alliances"]}
    assert alliances.get("Stat Alliance One") == 2 and alliances.get("Stat Alliance Two") == 1
    assert max(m["share"] for m in s["months"]) == 1 and months["Mar ’31"]["name"] == "March 2031"
    assert months["Mar ’31"]["change"] == 0 and months["Feb ’31"]["change"] == 0 and s["months"][0]["change"] is None
    assert [m["show_year"] for m in s["months"]] == [True, False, False, True, False, False]   # Oct ’30 … Mar ’31


def test_admin_page_shows_statistics(browser, eve, cleanup):
    with db.session() as conn:
        pilot(conn, time.time())                     # this month has a bar, so the chart (not its empty state) shows
    c = browser()
    sso_login(c, eve, next(iter(config.ADMIN_CHARACTER_IDS)), "Boss")
    html = c.get("/admin").text
    assert 'id="statistics"' in html and "New pilots per month" in html and "admin profiles left out" in html
    panel = html.split('id="statistics"')[1].split("</article>")[0]
    assert 'role="tooltip"' in panel and 'tabindex="0"' in panel and 'style="' not in panel   # the CSP forbids inline styles
