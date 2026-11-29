"""Usage statistics for /admin (#445), counted from data AstraCore already keeps to run the site.

Nothing extra is collected: every figure is an aggregate over profiles, characters, sessions, saved plans and
community tables. Admin profiles (those holding an ASTRACORE_ADMIN_CHARACTER_IDS character) are left out, so the
maintainer's own testing doesn't count.

Limits, also shown on the page: a removed profile takes its history with it, sessions expire and each profile
keeps its most recent plans only. These are snapshots and recent windows, not month-by-month usage history.
"""
from __future__ import annotations

import sqlite3
import time
from datetime import datetime, timezone
from typing import List, Optional

from astracore import config, db

DAY = 86_400
WINDOWS = (("24 hours", 1), ("7 days", 7), ("30 days", 30))
MONTHS = 6          # new pilots per UTC month, this month included
TOP_ALLIANCES = 5


def _months(now: float, n: int = MONTHS) -> List[tuple]:
    """(label like "Mar ’31", start, end, name like "March 2031") of the last `n` UTC calendar months, oldest first;
    the last one is the current month."""
    d = datetime.fromtimestamp(now, timezone.utc)
    y, m = d.year, d.month
    out = []
    for _ in range(n):
        start = datetime(y, m, 1, tzinfo=timezone.utc)
        ny, nm = (y + 1, 1) if m == 12 else (y, m + 1)
        end = datetime(ny, nm, 1, tzinfo=timezone.utc)
        out.append((start.strftime("%b ’%y"), start.timestamp(), end.timestamp(), start.strftime("%B %Y")))
        y, m = (y - 1, 12) if m == 1 else (y, m - 1)
    return out[::-1]


def _count(c, sql: str, args=()) -> int:
    try:
        return c.execute(sql, args).fetchone()[0] or 0
    except sqlite3.OperationalError:   # a table an older database doesn't have yet
        return 0


def collect(now: Optional[float] = None) -> dict:
    now = time.time() if now is None else now
    admin_chars = sorted(config.ADMIN_CHARACTER_IDS) or [-1]
    marks = ",".join("?" * len(admin_chars))
    with db.session() as c:
        c.execute("CREATE TEMP TABLE IF NOT EXISTS stat_pilots (id INTEGER PRIMARY KEY)")
        c.execute("DELETE FROM stat_pilots")
        c.execute(f"INSERT INTO stat_pilots SELECT id FROM profiles WHERE id NOT IN "
                  f"(SELECT profile_id FROM characters WHERE character_id IN ({marks}))", admin_chars)
        pilots = _count(c, "SELECT COUNT(*) FROM stat_pilots")
        characters = _count(c, "SELECT COUNT(*) FROM characters WHERE profile_id IN (SELECT id FROM stat_pilots)")

        # Last activity per profile: its latest sign-in or the latest request of any of its browsers.
        c.execute("CREATE TEMP TABLE IF NOT EXISTS stat_seen (id INTEGER PRIMARY KEY, at REAL)")
        c.execute("DELETE FROM stat_seen")
        c.execute("INSERT INTO stat_seen SELECT p.id, MAX(COALESCE(p.last_login_at, 0), "
                  "COALESCE((SELECT MAX(s.last_seen_at) FROM sessions s WHERE s.profile_id = p.id), 0)) "
                  "FROM profiles p WHERE p.id IN (SELECT id FROM stat_pilots)")
        active = [{"label": label, "count": _count(c, "SELECT COUNT(*) FROM stat_seen WHERE at >= ?", (now - days * DAY,))}
                  for label, days in WINDOWS]

        months = [{"label": label, "name": name, "month": label[:3], "year": label[4:], "partial": end > now,
                   "count": _count(c, "SELECT COUNT(*) FROM profiles WHERE id IN (SELECT id FROM stat_pilots) "
                                      "AND created_at >= ? AND created_at < ?", (start, end))}
                  for label, start, end, name in _months(now)]

        planned = _count(c, "SELECT COUNT(DISTINCT profile_id) FROM plan_runs WHERE profile_id IN (SELECT id FROM stat_pilots)")
        active_plan = _count(c, "SELECT COUNT(DISTINCT profile_id) FROM plan_runs WHERE active = 1 "
                                "AND profile_id IN (SELECT id FROM stat_pilots)")
        planning = [{"label": label,
                     "pilots": _count(c, "SELECT COUNT(DISTINCT profile_id) FROM plan_runs WHERE created >= ? "
                                         "AND profile_id IN (SELECT id FROM stat_pilots)", (now - days * DAY,)),
                     "plans": _count(c, "SELECT COUNT(*) FROM plan_runs WHERE created >= ? "
                                        "AND profile_id IN (SELECT id FROM stat_pilots)", (now - days * DAY,))}
                    for label, days in WINDOWS[1:]]

        mine = "profile_id IN (SELECT id FROM stat_pilots)"
        community = {
            "reports": _count(c, f"SELECT COUNT(*) FROM community_feedback WHERE {mine}"),
            "published": _count(c, f"SELECT COUNT(*) FROM community_feedback WHERE {mine} AND issue_number IS NOT NULL"),
            "notes": _count(c, f"SELECT COUNT(*) FROM community_notes WHERE {mine}"),
            "votes": _count(c, f"SELECT COUNT(*) FROM community_votes WHERE {mine}"),
            "voters": _count(c, f"SELECT COUNT(DISTINCT profile_id) FROM community_votes WHERE {mine}"),
        }

        alliances = [{"name": r[0], "pilots": r[1]} for r in c.execute(
            "SELECT alliance_name, COUNT(DISTINCT profile_id) n FROM characters "
            "WHERE alliance_name IS NOT NULL AND alliance_name != '' AND profile_id IN (SELECT id FROM stat_pilots) "
            "GROUP BY alliance_id ORDER BY n DESC, alliance_name LIMIT ?", (TOP_ALLIANCES,))]
        no_alliance = _count(c, "SELECT COUNT(*) FROM stat_pilots p WHERE NOT EXISTS (SELECT 1 FROM characters ch "
                                "WHERE ch.profile_id = p.id AND ch.alliance_id IS NOT NULL)")

    peak = max([m["count"] for m in months] + [1])
    for i, m in enumerate(months):
        m["share"] = m["count"] / peak
        m["pct"] = round(100 * m["share"], 1)
        m["change"] = None if i == 0 else m["count"] - months[i - 1]["count"]
        # The year goes under the first month and every January, so six month labels fit side by side.
        m["show_year"] = i == 0 or m["month"] == "Jan"
    return {"pilots": pilots, "characters": characters,
            "per_pilot": round(characters / pilots, 1) if pilots else 0,
            "active": active, "months": months, "planned": planned, "active_plan": active_plan,
            "planning": planning, "community": community, "alliances": alliances, "no_alliance": no_alliance,
            "admins_excluded": bool(config.ADMIN_CHARACTER_IDS)}
