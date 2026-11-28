"""Public roadmap and consented feedback, backed by GitHub issues.

Private ownership and delivery state stay in SQLite. GitHub is authoritative for public
issue status. A timed-out create is reconciled before any administrator can retry it.

The Community hub also keeps three small, private signals per profile (ENGAGEMENT_SCHEMA):
"this would help me" marks on roadmap directions and open ideas, opt-in "Reported by" credit
per report, and the last report stage a pilot has seen (for the "your report moved" notice).
MARK_SEEN_SCHEMA adds the same "seen" record for marks, so a pilot hears once when something they
said would help them goes live.

Quick notes (QUICK_NOTES_SCHEMA) are the low-friction side: the in-page Feedback panel and the one-tap
"Was this clear?" on the plan result and Operate. They stay private in SQLite and never reach GitHub on
their own. An administrator reads them on /community/admin and can promote one into the normal preview
and consent flow, which publishes as the administrator with only the note text prefilled.
"""
from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import logging
import re
import secrets
import sqlite3
import time
from pathlib import Path
from typing import Optional

import httpx
import jwt
from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from astracore import config, db
from . import sessions
from .project import REPOSITORY_URL, SITE_URL
from .releases import user_agent
from .web import redirect, render, templates

router = APIRouter()
log = logging.getLogger("astracore.community")
SCHEMA = """
CREATE TABLE IF NOT EXISTS community_feedback (
    id TEXT PRIMARY KEY,
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    submission_key TEXT NOT NULL,
    kind TEXT NOT NULL CHECK(kind IN ('bug', 'idea')),
    title TEXT NOT NULL, body TEXT NOT NULL, version TEXT NOT NULL,
    created_at REAL NOT NULL, updated_at REAL NOT NULL,
    delivery TEXT NOT NULL DEFAULT 'queued', issue_number INTEGER,
    attempts INTEGER NOT NULL DEFAULT 0, next_attempt_at REAL NOT NULL DEFAULT 0,
    lease_until REAL NOT NULL DEFAULT 0, problem TEXT NOT NULL DEFAULT '',
    UNIQUE(profile_id, submission_key)
);
CREATE INDEX IF NOT EXISTS community_delivery ON community_feedback(delivery, next_attempt_at);
CREATE TABLE IF NOT EXISTS community_issues (
    number INTEGER PRIMARY KEY, title TEXT NOT NULL, body TEXT NOT NULL,
    state TEXT NOT NULL, state_reason TEXT, labels_json TEXT NOT NULL,
    roadmap_slug TEXT, updated_at TEXT NOT NULL, cached_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS community_webhooks (
    delivery_id TEXT PRIMARY KEY, received_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS community_sync (
    id INTEGER PRIMARY KEY CHECK(id=1), last_success REAL NOT NULL DEFAULT 0,
    next_poll_at REAL NOT NULL DEFAULT 0, problem TEXT NOT NULL DEFAULT ''
);
INSERT OR IGNORE INTO community_sync(id) VALUES(1);
"""
# Added by migration v8. Additive only: older builds ignore these tables.
ENGAGEMENT_SCHEMA = """
CREATE TABLE IF NOT EXISTS community_votes (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    target TEXT NOT NULL, created_at REAL NOT NULL,
    PRIMARY KEY(profile_id, target)
);
CREATE INDEX IF NOT EXISTS community_votes_target ON community_votes(target);
CREATE TABLE IF NOT EXISTS community_credit (
    feedback_id TEXT PRIMARY KEY REFERENCES community_feedback(id) ON DELETE CASCADE,
    character_id INTEGER NOT NULL, created_at REAL NOT NULL
);
CREATE TABLE IF NOT EXISTS community_report_seen (
    feedback_id TEXT PRIMARY KEY REFERENCES community_feedback(id) ON DELETE CASCADE,
    stage TEXT NOT NULL, seen_at REAL NOT NULL
);
"""
# Added by migration v9. Additive only: older builds ignore the table and the index.
MARK_SEEN_SCHEMA = """
CREATE TABLE IF NOT EXISTS community_vote_seen (
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    target TEXT NOT NULL, stage TEXT NOT NULL, seen_at REAL NOT NULL,
    PRIMARY KEY(profile_id, target)
);
CREATE INDEX IF NOT EXISTS community_issues_roadmap ON community_issues(roadmap_slug);
"""

# Added by migration v11. Additive only: older builds ignore the table and its indexes.
QUICK_NOTES_SCHEMA = """
CREATE TABLE IF NOT EXISTS community_notes (
    id TEXT PRIMARY KEY,
    profile_id INTEGER NOT NULL REFERENCES profiles(id) ON DELETE CASCADE,
    kind TEXT NOT NULL CHECK(kind IN ('confusing', 'idea', 'bug', 'clear', 'unclear')),
    body TEXT NOT NULL DEFAULT '', context_json TEXT NOT NULL DEFAULT '{}',
    created_at REAL NOT NULL,
    state TEXT NOT NULL DEFAULT 'new' CHECK(state IN ('new', 'archived', 'promoted')),
    feedback_id TEXT REFERENCES community_feedback(id) ON DELETE SET NULL
);
CREATE INDEX IF NOT EXISTS community_notes_state ON community_notes(state, created_at);
CREATE INDEX IF NOT EXISTS community_notes_profile ON community_notes(profile_id, created_at);
"""

ROADMAP_VERSION = 1
ROADMAP = (
    {"slug": "reliable-market-advice", "area": "PI", "title": "PI recommendations that account for real market demand",
     "summary": "Compare prices with available buyers and historical trading, and distinguish estimated value from sale proceeds.",
     "basis": "Requested by the creator and confirmed by the PI planner audit.",
     "details": "Use full buy-order depth, market-history coverage, conservative sell-order scenarios and one consistent calculation of taxes and hauling. Show data freshness and uncertainty."},
    {"slug": "complete-first-build", "area": "PI", "title": "A complete shopping and construction checklist",
     "summary": "Know which command centers to buy, where to collect them, and what each character needs to build.",
     "basis": "Requested by the creator during the first-build review.",
     "details": "Copy a Multibuy list from the saved plan; separate purchased items from planetary construction and upgrades. Include template compatibility, startup costs and initial factory supplies."},
    {"slug": "practical-upkeep", "area": "PI", "title": "A restock and collection schedule that fits each colony",
     "summary": "Plan factory restocks, extractor restarts and collections around real storage limits.",
     "basis": "Storage and scheduling problems confirmed by the PI planner audit.",
     "details": "Keep extractor cadence separate from factory visits and market shipments. Validate launchpad capacity and show actual-versus-planned output, input shortages and data freshness. Optional reminders are a later extension."},
    {"slug": "clearer-plan-comparison", "area": "PI", "title": "Clear comparisons and easy plan editing",
     "summary": "Compare income and effort clearly, revisit earlier choices, and use the planner comfortably on mobile.",
     "basis": "Tour findings and firsthand feedback about other community PI tools; not an AstraCore vote count.",
     "details": "Preserve answered choices, support direct navigation to completed steps, fix time formatting and offer readable comparison tables. Validate actual multi-character and multi-system examples rather than only theoretical totals."},
    # Directions without an issue sit under Exploring; a linked `roadmap` issue moves them by its status.
    {"slug": "upkeep-reminders", "area": "PI", "title": "Reminders when a colony needs you",
     "summary": "Optional notices when an extractor stops or a colony's storage is about to fill.",
     "basis": "Named as a later extension of the upkeep schedule.",
     "details": "Reminders would stay opt-in. Community tools such as Industrial EVE and Planets in Space already send PI "
                "alerts, so we'd rather work with them or link to them than build a copy. Tell us what they miss for you, "
                "which moments are worth a notice and where you'd like to receive it."},
    {"slug": "fittings", "area": "Fittings", "title": "Fittings across your alts",
     "summary": "The right ship on the right character, with a shared preparation routine.",
     "basis": "A community direction, not yet scoped.",
     "details": "Describe the fitting problem across your characters you'd most like AstraCore to solve."},
    {"slug": "fleet-preparation", "area": "Fleet", "title": "Ready for the next fleet",
     "summary": "PvP and fleet preparation across your characters.",
     "basis": "A community direction, not yet scoped.",
     "details": "Bring the preparation step that costs you the most time before a fleet."},
    {"slug": "more-modules", "area": "Your operation", "title": "More of your operation in one place",
     "summary": "Logistics, industry, markets, skills and intel could follow.",
     "basis": "Ideas to explore together, with no promised availability.",
     "details": "Suggest the part of your operation you'd like to see next."},
)
ROADMAP_BY_SLUG = {item["slug"]: item for item in ROADMAP}
# Other tools pilots use alongside AstraCore (#72). Only tools verified to exist; neutral wording.
COMMUNITY_TOOLS = (
    {"name": "Janice", "url": "https://janice.e-351.com", "use": "Appraisals and item prices."},
    {"name": "EVE Ref", "url": "https://everef.net", "use": "Reference data for items, blueprints and markets."},
    {"name": "zKillboard", "url": "https://zkillboard.com", "use": "Killmails and PvP history."},
    {"name": "Pyfa", "url": "https://github.com/pyfa-org/Pyfa", "use": "Ship fitting, offline on your own computer."},
)
RESEARCH_URL = "https://www.reddit.com/r/Eve/comments/1w5vnhx/the_new_and_improved_solution_to_your_pi_problems/"
FIELDS = ("kind", "title", "description", "steps", "expected", "actual")
_sync_lock = asyncio.Lock()
_token_cache = {}


def repository() -> str:
    value = config.env("ASTRACORE_GITHUB_REPOSITORY", "gwnmikedus/AstraCore")
    if not re.fullmatch(r"[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+", value):
        raise GitHubError("The repository configuration needs attention.")
    return value


def repository_url() -> str:
    return f"https://github.com/{repository()}"


def configured() -> bool:
    return bool(config.env("ASTRACORE_GITHUB_TOKEN") or (
        config.env("ASTRACORE_GITHUB_APP_ID") and config.env("ASTRACORE_GITHUB_INSTALLATION_ID")
        and config.env("ASTRACORE_GITHUB_PRIVATE_KEY_PATH")))


def current_version() -> str:
    from .releases import current
    return str(current()["version"])


class GitHubError(Exception):
    """A safe, user-facing failure; never contains request credentials or API bodies."""


class AmbiguousCreate(GitHubError):
    pass


async def access_token(client: httpx.AsyncClient) -> str:
    app_id = config.env("ASTRACORE_GITHUB_APP_ID")
    installation_id = config.env("ASTRACORE_GITHUB_INSTALLATION_ID")
    key_path = config.env("ASTRACORE_GITHUB_PRIVATE_KEY_PATH")
    if app_id and installation_id and key_path:
        cache_key = (app_id, installation_id, key_path)
        if _token_cache.get("key") == cache_key and _token_cache.get("expires", 0) > time.time():
            return _token_cache["token"]
        if not installation_id.isdigit():
            raise GitHubError("The GitHub installation configuration needs attention.")
        try:
            private_key = Path(key_path).expanduser().read_text()
            now = int(time.time())
            signed = jwt.encode({"iat": now - 60, "exp": now + 540, "iss": app_id}, private_key, algorithm="RS256")
            response = await client.post(f"https://api.github.com/app/installations/{installation_id}/access_tokens",
                                         headers={"Authorization": f"Bearer {signed}"},
                                         json={"repositories": [repository().split("/")[1]],
                                               "permissions": {"issues": "write"}})
            response.raise_for_status()
            token = response.json()["token"]
        except (OSError, jwt.PyJWTError, httpx.HTTPError, ValueError, KeyError):
            raise GitHubError("GitHub authorization is unavailable. An administrator can check the connection.") from None
        _token_cache.update(key=cache_key, token=token, expires=time.time() + 3000)
        return token
    token = config.env("ASTRACORE_GITHUB_TOKEN")
    if not token:
        raise GitHubError("GitHub is not connected yet. Your report is saved here until it is connected.")
    return token


async def github_request(client: httpx.AsyncClient, method: str, path: str, *, payload: Optional[dict] = None,
                         params: Optional[dict] = None) -> httpx.Response:
    headers = {}
    if configured() or method != "GET":
        token = await access_token(client)
        headers["Authorization"] = f"Bearer {token}"
    try:
        response = await client.request(method, f"https://api.github.com{path}", json=payload, params=params,
                                        headers=headers)
    except httpx.HTTPError:
        if method == "POST":
            raise AmbiguousCreate("GitHub may have received this report. Checking before another delivery.") from None
        raise GitHubError("GitHub could not be reached. Your saved report will be retried.") from None
    if response.status_code >= 500 and method == "POST":
        raise AmbiguousCreate("GitHub may have received this report. Checking before another delivery.")
    if not 200 <= response.status_code < 300:
        if response.status_code in (403, 429):
            raise GitHubError("GitHub is limiting requests or the connection needs permission. Your report is saved.")
        raise GitHubError("GitHub did not accept the request. An administrator can retry after checking the connection.")
    return response


def marker(feedback_id: str) -> str:
    return f"<!-- astracore-feedback:{feedback_id} -->"


def _roadmap_slug(body: str) -> Optional[str]:
    found = re.search(r"<!-- astracore-roadmap:([a-z0-9-]+) -->", body)
    return found.group(1) if found else None


def cache_issue(issue: dict) -> None:
    if not isinstance(issue, dict) or issue.get("pull_request") or not isinstance(issue.get("number"), int):
        return
    raw_labels = issue.get("labels")
    labels = [x["name"] for x in raw_labels if isinstance(x, dict) and isinstance(x.get("name"), str)] if isinstance(raw_labels, list) else []
    body = str(issue.get("body") or "")
    state = "closed" if issue.get("state") == "closed" else "open"
    with db.session() as c:
        existing = c.execute("SELECT updated_at FROM community_issues WHERE number=?", (issue["number"],)).fetchone()
        updated_at = str(issue.get("updated_at") or "")
        if existing and existing["updated_at"] > updated_at:
            return
        c.execute("INSERT INTO community_issues(number,title,body,state,state_reason,labels_json,roadmap_slug,updated_at,cached_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(number) DO UPDATE SET title=excluded.title,body=excluded.body,"
                  "state=excluded.state,state_reason=excluded.state_reason,labels_json=excluded.labels_json,"
                  "roadmap_slug=excluded.roadmap_slug,updated_at=excluded.updated_at,cached_at=excluded.cached_at",
                  (issue["number"], str(issue.get("title") or "Untitled issue"), body, state,
                   issue.get("state_reason"), json.dumps(labels),
                   _roadmap_slug(body) if "roadmap" in labels and "source:platform" not in labels else None,
                   updated_at, time.time()))
        found = re.search(r"<!-- astracore-feedback:([a-f0-9]{32}) -->", body)
        if found:
            c.execute("UPDATE community_feedback SET delivery='published',issue_number=?,updated_at=?,problem='',lease_until=0 "
                      "WHERE id=? AND delivery != 'withdrawn' AND (issue_number IS NULL OR issue_number=?)",
                      (issue["number"], time.time(), found.group(1), issue["number"]))


def issue_status(issue: dict) -> str:
    labels = issue.get("labels", [])
    if "status:released" in labels:
        return "Released"
    if issue["state"] == "closed":
        return "Completed" if issue.get("state_reason") == "completed" else "Closed"
    if "status:in-progress" in labels:
        return "In progress"
    if "status:planned" in labels or "roadmap" in labels:
        return "Planned"
    return "Under review"


# The words a pilot sees, matching the roadmap lanes. `issue_status` stays the internal status.
STAGES = {"review": "Under review", "planned": "Planned", "building": "Being built",
          "soon": "Going live soon", "live": "Live", "declined": "Not planned for now"}
SHAPED_STAGES = ("planned", "building", "soon", "live")


def issue_stage(issue: dict) -> str:
    return {"Released": "live", "Completed": "soon", "Closed": "declined", "In progress": "building",
            "Planned": "planned"}.get(issue_status(issue), "review")


def _issue_row(row) -> dict:
    value = dict(row)
    value["labels"] = json.loads(value.pop("labels_json"))
    value["url"] = f"{repository_url()}/issues/{value['number']}"
    value["status"] = issue_status(value)
    value["stage"] = issue_stage(value)
    value["stage_label"] = STAGES[value["stage"]]
    return value


def public_issues() -> list:
    with db.session() as c:
        rows = c.execute("SELECT * FROM community_issues ORDER BY number DESC").fetchall()
    return [_issue_row(r) for r in rows if "platform:hidden" not in json.loads(r["labels_json"])]


def feedback_for(profile_id: int, *, all_profiles: bool = False) -> list:
    with db.session() as c:
        if all_profiles:
            rows = c.execute("SELECT * FROM community_feedback ORDER BY created_at DESC LIMIT 100").fetchall()
        else:
            rows = c.execute("SELECT * FROM community_feedback WHERE profile_id=? ORDER BY created_at DESC LIMIT 100",
                             (profile_id,)).fetchall()
    return [dict(r) for r in rows]


def validate_fields(form) -> dict:
    data = {field: str(form.get(field) or "").strip() for field in FIELDS}
    if data["kind"] not in ("bug", "idea"):
        raise ValueError("Choose a bug report or an idea.")
    if not 8 <= len(data["title"]) <= 160:
        raise ValueError("Use a title between 8 and 160 characters.")
    if not 20 <= len(data["description"]) <= 6000:
        raise ValueError("Describe the problem or idea in 20 to 6,000 characters.")
    for field in ("steps", "expected", "actual"):
        if len(data[field]) > 3000:
            raise ValueError("Keep each detail field below 3,000 characters.")
    if data["kind"] == "bug" and not all(data[field] for field in ("steps", "expected", "actual")):
        raise ValueError("A bug report needs steps to reproduce, the expected result and what actually happened.")
    if any("\x00" in value for value in data.values()):
        raise ValueError("Remove invalid characters before continuing.")
    if any(re.search(r"<!--\s*astracore-(?:feedback|roadmap):", value, re.I) for value in data.values()):
        raise ValueError("Remove internal AstraCore tracking markers from your report text.")
    return data


def public_body(data: dict, version: str) -> str:
    sections = ["Submitted through AstraCore. No character identity or private EVE data was automatically included.",
                f"App version: {version}", "## Problem or idea\n\n" + data["description"]]
    if data["kind"] == "bug":
        sections += ["## Steps to reproduce\n\n" + data["steps"], "## Expected result\n\n" + data["expected"],
                     "## Actual result\n\n" + data["actual"]]
    return "\n\n".join(sections)


def preview_signature(data: dict, version: str, nonce: str, timestamp: int, profile_id: int) -> str:
    payload = json.dumps([data, version, nonce, timestamp, profile_id], sort_keys=True, separators=(",", ":"))
    return hmac.new(config.session_secret().encode(), payload.encode(), hashlib.sha256).hexdigest()


def verify_preview(form, data: dict, profile_id: int) -> tuple:
    nonce, version = str(form.get("submission_key") or ""), str(form.get("version") or "")
    try:
        timestamp = int(form.get("preview_at") or 0)
    except (ValueError, TypeError):
        timestamp = 0
    signature = str(form.get("preview_signature") or "")
    if (not re.fullmatch(r"[a-f0-9]{32}", nonce) or not version or len(version) > 80
            or not 0 <= time.time() - timestamp <= 3600
            or not hmac.compare_digest(signature, preview_signature(data, version, nonce, timestamp, profile_id))):
        raise ValueError("The preview expired or changed. Preview your report again before publishing.")
    if form.get("public_confirm") != "yes":
        raise ValueError("Confirm that you want the previewed content published publicly.")
    return nonce, version


def save_feedback(profile_id: int, data: dict, nonce: str, version: str) -> str:
    now = time.time()
    with db.session() as c:
        c.execute("BEGIN IMMEDIATE")
        existing = c.execute("SELECT id FROM community_feedback WHERE profile_id=? AND submission_key=?",
                             (profile_id, nonce)).fetchone()
        if existing:
            return existing["id"]
        count = c.execute("SELECT COUNT(*) FROM community_feedback WHERE profile_id=? AND created_at>?",
                          (profile_id, now - 3600)).fetchone()[0]
        if count >= 5:
            raise ValueError("You have submitted five reports in the last hour. Please try again later.")
        feedback_id = secrets.token_hex(16)
        c.execute("INSERT INTO community_feedback(id,profile_id,submission_key,kind,title,body,version,created_at,updated_at) "
                  "VALUES(?,?,?,?,?,?,?,?,?)", (feedback_id, profile_id, nonce, data["kind"], data["title"],
                                                public_body(data, version), version, now, now))
    return feedback_id


async def find_published(client: httpx.AsyncClient, row: dict) -> Optional[dict]:
    # Stop only after covering the report's creation time. A bounded incomplete read
    # never authorizes another create, so very busy repositories fail safely.
    for page in range(1, 21):
        response = await github_request(client, "GET", f"/repos/{repository()}/issues", params={
            "state": "all", "sort": "created", "direction": "desc", "per_page": 100, "page": page})
        issues = response.json()
        if not isinstance(issues, list):
            raise GitHubError("GitHub returned an unexpected response. No duplicate report was sent.")
        for issue in issues:
            if not isinstance(issue, dict):
                raise GitHubError("GitHub returned an unexpected issue. No duplicate report was sent.")
            if marker(row["id"]) in str(issue.get("body") or ""):
                return issue
        if len(issues) < 100:
            return None
        from datetime import datetime
        try:
            oldest = datetime.fromisoformat(issues[-1]["created_at"].replace("Z", "+00:00")).timestamp()
        except (KeyError, ValueError, TypeError):
            continue
        if oldest < row["created_at"] - 60:
            return None
    raise GitHubError("The delivery check could not cover all recent issues. An administrator can review it.")


def delivery_problem(feedback_id: str, problem: str, *, ambiguous: bool = False) -> None:
    with db.session() as c:
        row = c.execute("SELECT attempts,delivery FROM community_feedback WHERE id=?", (feedback_id,)).fetchone()
        if not row or row["delivery"] == "withdrawn":
            return
        delay = min(3600, 60 * 2 ** min(6, row["attempts"]))
        c.execute("UPDATE community_feedback SET delivery=?,problem=?,next_attempt_at=?,lease_until=0,updated_at=? WHERE id=?",
                  ("ambiguous" if ambiguous or row["delivery"] == "ambiguous" else "queued", problem,
                   time.time() + delay, time.time(), feedback_id))


async def deliver(client: httpx.AsyncClient, row: dict) -> None:
    was_ambiguous = row["delivery"] == "ambiguous"
    if not configured() and not was_ambiguous:
        delivery_problem(row["id"], "GitHub is not connected yet. Your report is saved here until it is connected.")
        return
    try:
        found = await find_published(client, row)
        if found:
            cache_issue(found)
            return
        if was_ambiguous:
            delivery_problem(row["id"], "Delivery is unconfirmed. No matching GitHub issue was found; an administrator must review before retrying.", ambiguous=True)
            return
        with db.session() as c:
            current = c.execute("SELECT delivery FROM community_feedback WHERE id=?", (row["id"],)).fetchone()
        if not current or current["delivery"] != "processing":
            return
        response = await github_request(client, "POST", f"/repos/{repository()}/issues", payload={
            "title": row["title"], "body": row["body"] + "\n\n" + marker(row["id"]),
            "labels": [f"type:{row['kind']}", "status:under-review", "source:platform"]})
        try:
            issue = response.json()
            if not isinstance(issue.get("number"), int):
                raise ValueError
        except (ValueError, AttributeError):
            raise AmbiguousCreate("GitHub returned an incomplete confirmation. Checking before another delivery.") from None
        cache_issue(issue)
    except AmbiguousCreate as exc:
        delivery_problem(row["id"], str(exc), ambiguous=True)
    except (GitHubError, ValueError) as exc:
        problem = str(exc) if isinstance(exc, GitHubError) else "GitHub returned unreadable data. Your report remains saved."
        delivery_problem(row["id"], problem, ambiguous=was_ambiguous)


async def poll_issues(client: httpx.AsyncClient) -> None:
    # A full snapshot also removes deleted/transferred issues from the projection.
    numbers = []
    for page in range(1, 101):
        response = await github_request(client, "GET", f"/repos/{repository()}/issues",
                                        params={"state": "all", "per_page": 100, "page": page})
        batch = response.json()
        if not isinstance(batch, list):
            raise GitHubError("GitHub returned an unexpected issue listing.")
        for issue in batch:
            if not isinstance(issue, dict) or not isinstance(issue.get("number"), int):
                raise GitHubError("GitHub returned an incomplete issue listing.")
            if not issue.get("pull_request"):
                cache_issue(issue)
                numbers.append(issue["number"])
        if len(batch) < 100:
            break
    else:
        raise GitHubError("The issue listing was incomplete. Existing cached issues were preserved.")
    with db.session() as c:
        for row in c.execute("SELECT number FROM community_issues").fetchall():
            if row["number"] not in numbers:
                c.execute("DELETE FROM community_issues WHERE number=?", (row["number"],))
        c.execute("UPDATE community_sync SET last_success=?,problem='' WHERE id=1", (time.time(),))


async def sync_once(*, force: bool = False, transport=None) -> None:
    if _sync_lock.locked():
        return
    async with _sync_lock:
        now = time.time()
        with db.session() as c:
            c.execute("UPDATE community_feedback SET delivery='ambiguous',lease_until=0,next_attempt_at=0 "
                      "WHERE delivery='processing' AND lease_until<?", (now,))
            due = c.execute("SELECT * FROM community_feedback WHERE delivery IN ('queued','ambiguous') "
                            "AND next_attempt_at<=? ORDER BY created_at LIMIT 10", (now,)).fetchall()
            sync = c.execute("SELECT * FROM community_sync WHERE id=1").fetchone()
        headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
                   "User-Agent": user_agent()}
        async with httpx.AsyncClient(timeout=15, headers=headers, transport=transport) as client:
            for saved in due:
                row = dict(saved)
                with db.session() as c:
                    claim = c.execute("UPDATE community_feedback SET delivery='processing',lease_until=?,attempts=attempts+1 "
                                      "WHERE id=? AND delivery IN ('queued','ambiguous') AND next_attempt_at<=?",
                                      (time.time() + 300, row["id"], now))
                    claimed = claim.rowcount == 1
                if claimed:
                    await deliver(client, row)
            if sync and (force or sync["next_poll_at"] <= now):
                try:
                    interval = max(60, int(config.env("ASTRACORE_COMMUNITY_POLL_SECONDS", "300")))
                except ValueError:
                    interval = 300
                # Unauthenticated public API reads share a 60-request/hour IP quota.
                # One page every five minutes uses 12 requests/hour; each extra page counts.
                if not configured():
                    interval = max(300, interval)
                with db.session() as c:
                    c.execute("UPDATE community_sync SET next_poll_at=? WHERE id=1", (now + interval,))
                try:
                    await poll_issues(client)
                except (GitHubError, ValueError, KeyError):
                    with db.session() as c:
                        c.execute("UPDATE community_sync SET problem=? WHERE id=1",
                                  ("GitHub updates are temporarily unavailable. Showing the last confirmed information.",))


async def run_sync_loop() -> None:
    from . import contributors

    while True:
        try:
            await sync_once()
        except Exception:  # noqa: BLE001 - keep the delivery worker alive after an unexpected failure
            # Log only the failure category, never exception bodies or private report text.
            log.warning("Community synchronization failed; queued reports will be checked again.")
        try:
            await contributors.sync_once()
        except Exception:  # noqa: BLE001 - contributor credits must not stop report delivery
            log.warning("Contributor synchronization failed; cached credits remain available.")
        await asyncio.sleep(30)


def sync_state() -> dict:
    with db.session() as c:
        row = c.execute("SELECT * FROM community_sync WHERE id=1").fetchone()
    return dict(row) if row else {"last_success": 0, "problem": "GitHub has not been connected yet."}


def _lane(status: str) -> str:
    return {"In progress": "now", "Completed": "now", "Planned": "next",
            "Released": "released", "Closed": "closed"}.get(status, "review")


def roadmap_board(issues: list) -> dict:
    """Group curated directions and labelled issues into Now / Next / Exploring, plus released work.

    A curated item follows its linked roadmap issue; without one it is still being explored.
    Issues under review stay in the issue list instead of the board: they aren't decided yet.
    """
    by_slug = {i["roadmap_slug"]: i for i in issues if i["roadmap_slug"]}
    board = {"now": [], "next": [], "exploring": [], "released": [], "closed": []}
    linked = set()
    for item in ROADMAP:
        issue = by_slug.get(item["slug"])
        lane = _lane(issue["status"]) if issue else "exploring"
        if issue:
            linked.add(issue["number"])
        board["next" if lane == "review" else lane].append({**item, "issue": issue})
    for issue in issues:
        lane = _lane(issue["status"])
        if issue["number"] not in linked and lane != "review":
            board[lane].append({"title": issue["title"], "issue": issue,
                                "area": "Bug fix" if "type:bug" in issue["labels"] else "Improvement"})
    board["open"] = [i for i in issues if i["state"] == "open"]
    board["under_review"] = sum(1 for i in board["open"] if i["status"] == "Under review")
    return board


# --------------------------------------------------------------------------- your reports: stage, notices, credit
def _issues_by_number(c, numbers) -> dict:
    numbers = sorted({n for n in numbers if n})
    if not numbers:
        return {}
    rows = c.execute(f"SELECT * FROM community_issues WHERE number IN ({','.join('?' * len(numbers))})", numbers)
    return {r["number"]: _issue_row(r) for r in rows}


def _credit_names(c, where: str, args: tuple) -> dict:
    """feedback id -> credited character. A credit only shows while the character still belongs to the
    reporter's profile; removing the character (or the profile) ends it without a trace."""
    rows = c.execute("SELECT cr.feedback_id, ch.character_id, ch.name FROM community_credit cr "
                     "JOIN community_feedback f ON f.id=cr.feedback_id "
                     "JOIN characters ch ON ch.character_id=cr.character_id AND ch.profile_id=f.profile_id "
                     f"WHERE {where}", args)
    return {r["feedback_id"]: {"character_id": r["character_id"], "name": r["name"]} for r in rows}


def my_reports(profile_id: int) -> list:
    """The pilot's reports with their roadmap stage, whether it moved since they last looked, and credit."""
    reports = feedback_for(profile_id)
    with db.session() as c:
        issues = _issues_by_number(c, [r["issue_number"] for r in reports])
        seen = {r["feedback_id"]: r["stage"] for r in c.execute(
            "SELECT s.feedback_id, s.stage FROM community_report_seen s "
            "JOIN community_feedback f ON f.id=s.feedback_id WHERE f.profile_id=?", (profile_id,))}
        credits = _credit_names(c, "f.profile_id=?", (profile_id,))
    for report in reports:
        issue = issues.get(report["issue_number"]) if report["delivery"] == "published" else None
        report["issue"] = issue
        report["stage"] = issue["stage"] if issue else None
        report["stage_label"] = issue["stage_label"] if issue else None
        report["moved"] = bool(issue) and issue["stage"] != seen.get(report["id"], "review")
        report["credit"] = credits.get(report["id"])
    return reports


def mark_seen(reports: list) -> None:
    now = time.time()
    with db.session() as c:
        for report in reports:
            if report.get("stage"):
                c.execute("INSERT INTO community_report_seen(feedback_id,stage,seen_at) VALUES(?,?,?) "
                          "ON CONFLICT(feedback_id) DO UPDATE SET stage=excluded.stage,seen_at=excluded.seen_at",
                          (report["id"], report["stage"], now))


def moved_count(user: Optional[dict]) -> int:
    """How many of the pilot's published reports changed stage since they last looked (menu and hub).

    One small query per signed-in page view; it never contacts GitHub."""
    if not user:
        return 0
    try:
        with db.session() as c:
            rows = c.execute("SELECT i.state, i.state_reason, i.labels_json, s.stage AS seen FROM community_feedback f "
                             "JOIN community_issues i ON i.number=f.issue_number "
                             "LEFT JOIN community_report_seen s ON s.feedback_id=f.id "
                             "WHERE f.profile_id=? AND f.delivery='published'", (user["id"],)).fetchall()
    except sqlite3.Error:
        return 0
    return sum(1 for r in rows if issue_stage({"state": r["state"], "state_reason": r["state_reason"],
                                               "labels": json.loads(r["labels_json"])}) != (r["seen"] or "review"))


def own_characters(profile_id: int) -> list:
    with db.session() as c:
        return [dict(r) for r in c.execute("SELECT character_id, name FROM characters WHERE profile_id=? "
                                            "ORDER BY name COLLATE NOCASE", (profile_id,))]


def set_credit(profile_id: int, feedback_id: str, character_id: Optional[int]) -> bool:
    """Opt-in "Reported by" credit for one report; None withdraws it. Only the reporter's own characters."""
    with db.session() as c:
        row = c.execute("SELECT profile_id FROM community_feedback WHERE id=?", (feedback_id,)).fetchone()
        if not row or row["profile_id"] != profile_id:
            return False
        if character_id is None:
            c.execute("DELETE FROM community_credit WHERE feedback_id=?", (feedback_id,))
            return True
        owned = c.execute("SELECT 1 FROM characters WHERE character_id=? AND profile_id=?",
                          (character_id, profile_id)).fetchone()
        if not owned:
            return False
        c.execute("INSERT INTO community_credit(feedback_id,character_id,created_at) VALUES(?,?,?) "
                  "ON CONFLICT(feedback_id) DO UPDATE SET character_id=excluded.character_id,created_at=excluded.created_at",
                  (feedback_id, character_id, time.time()))
    return True


def _credit_choice(value) -> Optional[int]:
    value = str(value or "").strip()
    return int(value) if value.isdigit() and len(value) < 16 else None


def _public_credits() -> list:
    """(name, issue) for every opted-in, published report whose issue is visible on the platform."""
    with db.session() as c:
        credits = _credit_names(c, "f.delivery='published'", ())
        if not credits:
            return []
        numbers = {r["id"]: r["issue_number"] for r in c.execute(
            f"SELECT id, issue_number FROM community_feedback WHERE id IN ({','.join('?' * len(credits))})",
            list(credits))}
        issues = _issues_by_number(c, numbers.values())
    out = []
    for feedback_id, credit in credits.items():
        issue = issues.get(numbers.get(feedback_id))
        if issue and "platform:hidden" not in issue["labels"]:
            out.append((credit["name"], issue))
    return out


def credited_pilots() -> list:
    """Names of pilots who opted in and whose report was accepted (planned, being built or live)."""
    try:
        names = {name for name, issue in _public_credits() if issue["stage"] in SHAPED_STAGES}
    except sqlite3.Error:
        return []
    return sorted(names, key=str.casefold)


def release_issue_numbers(release: dict) -> list:
    """Issues a release lists in its `references` (links to /issues/<n> in this repository)."""
    numbers = []
    for reference in release.get("references") or []:
        found = re.fullmatch(re.escape(REPOSITORY_URL) + r"/issues/([0-9]+)/?", str(reference.get("url") or ""))
        if found and int(found.group(1)) not in numbers:
            numbers.append(int(found.group(1)))
    return numbers


def release_credits(release: dict) -> list:
    """[{number, url, title, names}] for the issues a release lists that have opt-in "Reported by" names."""
    numbers = release_issue_numbers(release)
    if not numbers:
        return []
    try:
        credits = _public_credits()
    except sqlite3.Error:
        return []
    out = []
    for number in numbers:
        matches = [(name, issue) for name, issue in credits if issue["number"] == number]
        if matches:
            out.append({"number": number, "url": f"{REPOSITORY_URL}/issues/{number}", "title": matches[0][1]["title"],
                        "names": sorted({name for name, _ in matches}, key=str.casefold)})
    return out


# --------------------------------------------------------------------------- "this would help me"
def votable(issue: dict) -> bool:
    return (issue["state"] == "open" and "platform:hidden" not in issue["labels"]
            and "type:bug" not in issue["labels"])


def vote_anchor(target: str) -> Optional[str]:
    """The hub anchor of a valid mark target: a curated direction, or an open idea shown on the platform."""
    found = re.fullmatch(r"direction:([a-z0-9-]{1,80})", target or "")
    if found:
        return f"direction-{found.group(1)}" if found.group(1) in ROADMAP_BY_SLUG else None
    found = re.fullmatch(r"issue:([1-9][0-9]{0,8})", target or "")
    if not found:
        return None
    with db.session() as c:
        row = c.execute("SELECT * FROM community_issues WHERE number=?", (int(found.group(1)),)).fetchone()
    issue = _issue_row(row) if row else None
    return f"issue-{issue['number']}" if issue and votable(issue) else None


def toggle_vote(profile_id: int, target: str) -> bool:
    """One mark per pilot and item; a second press takes it back. Returns whether it is now set."""
    with db.session() as c:
        removed = c.execute("DELETE FROM community_votes WHERE profile_id=? AND target=?", (profile_id, target))
        if removed.rowcount:
            c.execute("DELETE FROM community_vote_seen WHERE profile_id=? AND target=?", (profile_id, target))
            return False
        c.execute("INSERT INTO community_votes(profile_id,target,created_at) VALUES(?,?,?)",
                  (profile_id, target, time.time()))
    return True


def vote_counts() -> dict:
    with db.session() as c:
        return {r["target"]: r["n"] for r in c.execute(
            "SELECT target, COUNT(*) AS n FROM community_votes GROUP BY target")}


def my_votes(profile_id: int) -> set:
    with db.session() as c:
        return {r["target"] for r in c.execute("SELECT target FROM community_votes WHERE profile_id=?", (profile_id,))}


# A marked item's issue: the issue itself, or the roadmap issue linked to a direction. Both lookups use
# an index (the issue number, community_issues_roadmap). Only a closed issue can be live; a direction reads
# all its issues so it follows the same (lowest-numbered, visible) issue as the roadmap board.
_MARKS_LIVE_SQL = (
    "SELECT v.target, s.stage AS seen, i.* FROM community_votes v "
    "JOIN community_issues i ON i.number = CAST(substr(v.target, 7) AS INTEGER) "
    "LEFT JOIN community_vote_seen s ON s.profile_id=v.profile_id AND s.target=v.target "
    "WHERE v.profile_id=? AND v.target LIKE 'issue:%' AND i.state='closed' "
    "UNION ALL "
    "SELECT v.target, s.stage AS seen, i.* FROM community_votes v "
    "JOIN community_issues i ON i.roadmap_slug = substr(v.target, 11) "
    "LEFT JOIN community_vote_seen s ON s.profile_id=v.profile_id AND s.target=v.target "
    "WHERE v.profile_id=? AND v.target LIKE 'direction:%' "
    "ORDER BY number")


def marks_live(profile_id: int) -> list:
    """Marked items that reached Live since the pilot was last told: [{target, title, number, url}].

    Same stage words as reports (closed with status:released is Live). A direction follows its linked
    roadmap issue, the lowest-numbered one as on the roadmap board. Hidden issues never notify."""
    with db.session() as c:
        rows = c.execute(_MARKS_LIVE_SQL, (profile_id, profile_id)).fetchall()
    out, done = [], set()
    for row in rows:
        target = row["target"]
        if target in done or "platform:hidden" in json.loads(row["labels_json"]):
            continue
        done.add(target)
        issue = _issue_row({k: row[k] for k in row.keys() if k not in ("target", "seen")})
        if issue["stage"] != "live" or row["seen"] == "live":
            continue
        direction = ROADMAP_BY_SLUG.get(target.split(":", 1)[1]) if target.startswith("direction:") else None
        out.append({"target": target, "title": direction["title"] if direction else issue["title"],
                    "number": issue["number"], "url": issue["url"]})
    return out


def mark_marks_seen(profile_id: int, items: list) -> None:
    now = time.time()
    with db.session() as c:
        for item in items:
            c.execute("INSERT INTO community_vote_seen(profile_id,target,stage,seen_at) VALUES(?,?,'live',?) "
                      "ON CONFLICT(profile_id,target) DO UPDATE SET stage=excluded.stage,seen_at=excluded.seen_at",
                      (profile_id, item["target"], now))


def marks_live_count(user: Optional[dict]) -> int:
    """For the menu: one indexed query per signed-in page view; it never contacts GitHub."""
    if not user:
        return 0
    try:
        return len(marks_live(user["id"]))
    except sqlite3.Error:
        return 0


# --------------------------------------------------------------------------- quick notes (private, in context)
NOTE_KINDS = {"confusing": "Confusing", "idea": "Idea", "bug": "Bug", "clear": "Clear", "unclear": "Not clear"}
RATING_KINDS = ("clear", "unclear")
RATING_SURFACES = {"plan-result": "Plan result", "operate": "Operate"}
NOTES_PER_HOUR = 20
NOTE_MAX = 2000
NOTE_THANKS = "Thanks, pilot. Your note is in, privately. Only the maintainer reads it."


def _one_line(value, limit: int) -> str:
    return " ".join(str(value or "").split())[:limit]


def _private_names(profile_id: int) -> list:
    """The pilot's own character, corporation and alliance names: never kept in a quick note."""
    with db.session() as c:
        rows = c.execute("SELECT name, corporation_name, alliance_name FROM characters WHERE profile_id=?",
                         (profile_id,)).fetchall()
    names = {str(v).strip() for r in rows for v in r if v and len(str(v).strip()) >= 3}
    return sorted(names, key=len, reverse=True)


def _redact(text: str, names: list) -> str:
    for name in names:
        text = re.sub(re.escape(name), "[name]", text, flags=re.I)
    return text


def clean_context(raw, version: str, names: list = ()) -> dict:
    """Keep only the small, harmless context the panel shows the pilot; everything else is dropped.

    Paths lose their query string and any numeric segment, labels lose digits (no ISK amounts or IDs),
    and the pilot's own character, corporation and alliance names are replaced."""
    raw = raw if isinstance(raw, dict) else {}
    context = {"version": _one_line(version, 40)}
    path = str(raw.get("path") or "").split("?", 1)[0].split("#", 1)[0]
    if re.fullmatch(r"/[A-Za-z0-9/_.-]{0,199}", path):
        context["path"] = "/".join(":n" if segment.isdigit() else segment for segment in path.split("/"))
    step = re.sub(r"\d", "#", _one_line(raw.get("step"), 80))
    if step:
        context["step"] = _redact(step, names)
    viewport = re.fullmatch(r"(\d{2,5})x(\d{2,5})", str(raw.get("viewport") or ""))
    if viewport:
        context["viewport"] = f"{viewport.group(1)}x{viewport.group(2)}"
    if raw.get("theme") in ("light", "dark"):
        context["theme"] = raw["theme"]
    if raw.get("surface") in RATING_SURFACES:
        context["surface"] = raw["surface"]
    target = raw.get("target") if isinstance(raw.get("target"), dict) else {}
    selector = _one_line(target.get("selector"), 200)
    if selector and re.fullmatch(r"[A-Za-z0-9 >.#_:()-]+", selector):
        context["target"] = {"selector": selector,
                             "label": _redact(re.sub(r"\d", "#", _one_line(target.get("label"), 80)), names)}
    return context


def save_note(profile_id: int, kind: str, body, raw_context, version: Optional[str] = None) -> str:
    """Store one private quick note or "Was this clear?" answer. Raises ValueError with a pilot-facing message."""
    kind = str(kind or "")
    if kind not in NOTE_KINDS:
        raise ValueError("Choose confusing, idea or bug.")
    body = str(body or "").strip()
    if "\x00" in body:
        raise ValueError("Remove invalid characters before sending.")
    if len(body) > NOTE_MAX:
        raise ValueError("Keep a quick note under 2,000 characters, or use the full form.")
    if kind not in RATING_KINDS and len(body) < 3:
        raise ValueError("Write a few words first.")
    names = _private_names(profile_id)
    context = clean_context(raw_context, version or current_version(), names)
    if kind in RATING_KINDS and "surface" not in context:
        raise ValueError("This page can't take a rating.")
    now = time.time()
    with db.session() as c:
        c.execute("BEGIN IMMEDIATE")
        count = c.execute("SELECT COUNT(*) FROM community_notes WHERE profile_id=? AND created_at>?",
                          (profile_id, now - 3600)).fetchone()[0]
        if count >= NOTES_PER_HOUR:
            raise ValueError("You've sent a lot of notes this hour. Thank you! Please try again a bit later.")
        if kind in RATING_KINDS:
            # Changing your mind replaces the answer you gave a moment ago instead of counting twice.
            c.execute("DELETE FROM community_notes WHERE profile_id=? AND kind IN ('clear','unclear') AND body='' "
                      "AND json_extract(context_json, '$.surface')=? AND created_at>?",
                      (profile_id, context["surface"], now - 600))
        note_id = secrets.token_hex(16)
        c.execute("INSERT INTO community_notes(id,profile_id,kind,body,context_json,created_at) VALUES(?,?,?,?,?,?)",
                  (note_id, profile_id, kind, _redact(body, names), json.dumps(context, sort_keys=True), now))
    return note_id


def _note_row(row) -> dict:
    note = dict(row)
    note.pop("profile_id", None)   # the admin list never shows who sent a note
    try:
        note["context"] = json.loads(note.pop("context_json") or "{}")
    except ValueError:
        note["context"] = {}
    note["kind_label"] = NOTE_KINDS.get(note["kind"], note["kind"])
    note["surface_label"] = RATING_SURFACES.get(note["context"].get("surface", ""), "")
    return note


def quick_notes(state: str = "new", limit: int = 200) -> list:
    """Written notes for the admin list (ratings without words are counted in rating_tally instead)."""
    with db.session() as c:
        rows = c.execute("SELECT * FROM community_notes WHERE state=? AND body != '' ORDER BY created_at DESC LIMIT ?",
                         (state, limit)).fetchall()
    return [_note_row(r) for r in rows]


def quick_note(note_id: str) -> Optional[dict]:
    with db.session() as c:
        row = c.execute("SELECT * FROM community_notes WHERE id=?", (str(note_id or ""),)).fetchone()
    return _note_row(row) if row else None


def rating_tally(days: int = 30) -> list:
    """[{surface, label, up, down}] over the last `days` days ("up" and "down", not "clear": a dict's .clear()
    would win in a template)."""
    with db.session() as c:
        rows = c.execute("SELECT json_extract(context_json, '$.surface') AS surface, kind, COUNT(*) AS n "
                         "FROM community_notes WHERE kind IN ('clear','unclear') AND created_at>? GROUP BY surface, kind",
                         (time.time() - days * 86400,)).fetchall()
    tally = {slug: {"surface": slug, "label": label, "up": 0, "down": 0} for slug, label in RATING_SURFACES.items()}
    for row in rows:
        if row["surface"] in tally:
            tally[row["surface"]]["up" if row["kind"] == "clear" else "down"] = row["n"]
    return list(tally.values())


def note_counts() -> dict:
    with db.session() as c:
        return {r["state"]: r["n"] for r in c.execute(
            "SELECT state, COUNT(*) AS n FROM community_notes WHERE body != '' GROUP BY state")}


def note_prefill(note: dict) -> dict:
    """The full form, prefilled from a quick note for an administrator. Only the note text: its page context,
    which the pilot was told stays private, is left out. The administrator rewrites it before previewing."""
    first = note["body"].strip().splitlines()[0] if note["body"].strip() else ""
    title = _one_line(first, 100)
    return {"kind": "bug" if note["kind"] == "bug" else "idea", "title": title, "description": note["body"].strip()}


def _promotable(user: Optional[dict], note_id) -> Optional[dict]:
    if not user or not user.get("is_admin") or not note_id:
        return None
    return quick_note(str(note_id))


def link_promoted(note_id: str, feedback_id: str) -> None:
    with db.session() as c:
        c.execute("UPDATE community_notes SET state='promoted',feedback_id=? WHERE id=?", (feedback_id, note_id))


def _back_path(value) -> str:
    """Where a no-JavaScript note returns to: a local path on this site only."""
    path = str(value or "")
    return path if re.fullmatch(r"/[A-Za-z0-9/_.-]{0,199}", path) and not path.startswith("//") else "/"


templates.env.globals.update(note_kinds=NOTE_KINDS, community_moved=moved_count, community_marks_live=marks_live_count, community_credits=credited_pilots,
                             release_credits=release_credits)


def my_notes(profile_id: int) -> dict:
    """What happened to the pilot's own written quick notes (ratings without words aren't listed)."""
    with db.session() as c:
        rows = dict(c.execute("SELECT state, COUNT(*) FROM community_notes WHERE profile_id=? AND body != '' "
                              "GROUP BY state", (profile_id,)).fetchall())
    sent = sum(rows.values())
    return {"sent": sent, "read": sent - rows.get("new", 0), "promoted": rows.get("promoted", 0)}


def _tab(request: Request, tab: str, mine: Optional[list] = None, marked_live: Optional[list] = None, **ctx):
    """One Community tab (#314): Roadmap, Your feedback or About & credits, under one header."""
    user = request.state.user
    mine = (my_reports(user["id"]) if user else []) if mine is None else mine
    marked_live = (marks_live(user["id"]) if user else []) if marked_live is None else marked_live
    news = sum(1 for r in mine if r["moved"]) + len(marked_live)
    titles = {"roadmap": "Roadmap", "feedback": "Your feedback", "about": "About & credits"}
    return render(request, {"roadmap": "community.html", "feedback": "community_feedback.html",
                            "about": "community_about.html"}[tab],
                  page="community", page_title=f"{titles[tab]} · Community", tab=tab, news=news,
                  mine=mine, marked_live=marked_live, **ctx)


@router.get("/community")
async def community_page(request: Request):
    """The Community destination: Your feedback when something of yours moved, otherwise the Roadmap."""
    user = request.state.user
    if user and (any(r["moved"] for r in my_reports(user["id"])) or marks_live(user["id"])):
        return RedirectResponse("/community/feedback", status_code=303)
    return RedirectResponse("/roadmap", status_code=303)


@router.get("/roadmap")
async def roadmap_page(request: Request):
    user = request.state.user
    return _tab(request, "roadmap", board=roadmap_board(public_issues()),
                votes=vote_counts(), voted=my_votes(user["id"]) if user else set(),
                sync=sync_state(), github_url=repository_url(), research_url=RESEARCH_URL)


@router.get("/community/feedback")
async def my_feedback_page(request: Request):
    user = request.state.user
    mine = my_reports(user["id"]) if user else []
    marked_live = marks_live(user["id"]) if user else []
    response = _tab(request, "feedback", mine=mine, marked_live=marked_live, moved=sum(r["moved"] for r in mine),
                    live_now=[r for r in mine if r["moved"] and r["stage"] == "live"],
                    notes=my_notes(user["id"]) if user else {})
    mark_seen(mine)   # after rendering: this visit shows what moved, the next one starts fresh
    if marked_live:
        mark_marks_seen(user["id"], marked_live)
    return response


@router.get("/community/about")
async def community_about_page(request: Request):
    from . import contributors
    from .releases import history

    latest = history()[0]
    return _tab(request, "about", latest_release=latest, latest_credits=release_credits(latest),
                shaped=credited_pilots(), contributor_credits=contributors.snapshot(), tools=COMMUNITY_TOOLS,
                github_url=repository_url())


@router.post("/community/votes")
async def community_vote(request: Request):
    user = sessions.require_user(request)
    form = await request.form()
    target = str(form.get("target") or "")
    anchor = vote_anchor(target)
    if not anchor:
        return redirect("/roadmap#roadmap-title", "This item can't take a mark right now. It may have closed.", "warn")
    added = toggle_vote(user["id"], target)
    return redirect(f"/roadmap#{anchor}", "Thanks. You're counted as a pilot who would use this." if added
                    else "Your mark is removed. Add it again any time.", "ok")


def _feedback_context(request: Request, data: Optional[dict] = None, error: str = "",
                      direction: Optional[dict] = None, note: Optional[dict] = None) -> dict:
    return dict(page="feedback", page_title="Share an idea or report a bug", data=data or {}, error=error,
                github_url=repository_url(), connected=configured(), feedback_login_url="/auth/community",
                direction=direction, note=note)


def direction_prefill(slug: str) -> Optional[dict]:
    """"Shape this direction": an idea form that names the direction and links back to it."""
    item = ROADMAP_BY_SLUG.get(slug or "")
    if not item:
        return None
    return {"kind": "idea", "title": f"{item['title']}: ",
            "description": f"About the roadmap direction “{item['title']}” "
                           f"({SITE_URL}/roadmap#direction-{item['slug']}).\n\n"}


@router.get("/feedback")
@router.get("/community/report")
async def feedback_page(request: Request, kind: str = "idea", direction: str = "", note: str = ""):
    promoted = _promotable(request.state.user, note)
    if promoted:
        return render(request, "feedback.html", **_feedback_context(request, note_prefill(promoted), note=promoted))
    prefill = direction_prefill(direction)
    if prefill:
        return render(request, "feedback.html",
                      **_feedback_context(request, prefill, direction=ROADMAP_BY_SLUG[direction]))
    return render(request, "feedback.html", **_feedback_context(request, {"kind": "bug" if kind == "bug" else "idea"}))


@router.post("/feedback/preview")
async def feedback_preview(request: Request):
    user = sessions.require_user(request)
    form = await request.form()
    note = _promotable(user, form.get("note_id"))
    try:
        data = validate_fields(form)
    except ValueError as exc:
        return render(request, "feedback.html", status_code=400,
                      **_feedback_context(request, {f: str(form.get(f) or "") for f in FIELDS}, str(exc), note=note))
    version, nonce, timestamp = current_version(), secrets.token_hex(16), int(time.time())
    signature = preview_signature(data, version, nonce, timestamp, user["id"])
    return render(request, "feedback_preview.html", page="feedback", page_title="Preview your public report", data=data,
                  body=public_body(data, version), version=version, submission_key=nonce, preview_at=timestamp,
                  preview_signature=signature, github_url=repository_url(), connected=configured(), error="",
                  characters=own_characters(user["id"]), note=note)


@router.post("/feedback/edit")
async def feedback_edit(request: Request):
    user = sessions.require_user(request)
    form = await request.form()
    return render(request, "feedback.html", **_feedback_context(request, {f: str(form.get(f) or "") for f in FIELDS},
                                                                note=_promotable(user, form.get("note_id"))))


@router.post("/feedback")
async def feedback_submit(request: Request):
    user = sessions.require_user(request)
    form = await request.form()
    note = _promotable(user, form.get("note_id"))
    try:
        data = validate_fields(form)
        nonce, version = verify_preview(form, data, user["id"])
        feedback_id = save_feedback(user["id"], data, nonce, version)
    except ValueError as exc:
        return render(request, "feedback.html", status_code=400,
                      **_feedback_context(request, {f: str(form.get(f) or "") for f in FIELDS}, str(exc), note=note))
    credit = _credit_choice(form.get("credit_character"))
    if credit is not None:
        set_credit(user["id"], feedback_id, credit)
    if note:
        link_promoted(note["id"], feedback_id)
    return redirect(f"/community/reports/{feedback_id}", THANKS, "ok")


THANKS = "Thanks, pilot. Your report is in. We read every one; you'll see its status under Your bug reports & ideas."


@router.get("/community/reports/{feedback_id}")
async def feedback_detail(request: Request, feedback_id: str):
    user = sessions.require_user(request)
    with db.session() as c:
        row = c.execute("SELECT * FROM community_feedback WHERE id=?", (feedback_id,)).fetchone()
    if not row or (row["profile_id"] != user["id"] and not user.get("is_admin")):
        raise HTTPException(status_code=404, detail="Report not found.")
    own = row["profile_id"] == user["id"]
    with db.session() as c:
        issue = c.execute("SELECT * FROM community_issues WHERE number=?", (row["issue_number"],)).fetchone()
        credit = _credit_names(c, "f.id=?", (feedback_id,)).get(feedback_id)
    issue = _issue_row(issue) if issue else None
    response = render(request, "feedback_detail.html", page="feedback", page_title="Your report", report=dict(row),
                      issue=issue, github_url=repository_url(), credit=credit, own=own,
                      characters=own_characters(user["id"]) if own else [])
    if own and issue and row["delivery"] == "published":
        mark_seen([{"id": feedback_id, "stage": issue["stage"]}])
    return response


@router.post("/community/reports/{feedback_id}/credit")
async def feedback_credit(request: Request, feedback_id: str):
    user = sessions.require_user(request)
    form = await request.form()
    character_id = _credit_choice(form.get("credit_character"))
    if not set_credit(user["id"], feedback_id, character_id):
        raise HTTPException(status_code=404, detail="Report not found.")
    return redirect(f"/community/reports/{feedback_id}",
                    "Credit saved. Your character name can appear as “Reported by” once this is accepted."
                    if character_id else "Credit removed. This report stays anonymous.", "ok")


@router.post("/community/reports/{feedback_id}/withdraw")
async def feedback_withdraw(request: Request, feedback_id: str):
    user = sessions.require_user(request)
    with db.session() as c:
        row = c.execute("SELECT profile_id,delivery FROM community_feedback WHERE id=?", (feedback_id,)).fetchone()
        if not row or (row["profile_id"] != user["id"] and not user.get("is_admin")):
            raise HTTPException(status_code=404, detail="Report not found.")
        withdrawn = c.execute("UPDATE community_feedback SET delivery='withdrawn',updated_at=? "
                              "WHERE id=? AND delivery='queued'", (time.time(), feedback_id))
        if withdrawn.rowcount != 1:
            return redirect(f"/community/reports/{feedback_id}", "This report is already published or its delivery is being checked. Contact the maintainer for removal.", "warn")
    return redirect(f"/community/reports/{feedback_id}", "Report withdrawn before publication.", "ok")


def require_admin(request: Request) -> dict:
    user = sessions.require_user(request)
    if not user.get("is_admin"):
        raise HTTPException(status_code=403, detail="Administrator access is required.")
    return user


@router.post("/community/notes")
async def community_note(request: Request):
    """The Feedback panel and "Was this clear?". JSON from the page script; a plain form without JavaScript."""
    user = sessions.require_user(request)
    if request.headers.get("content-type", "").startswith("application/json"):
        try:
            payload = await request.json()
        except ValueError:
            payload = None
        if not isinstance(payload, dict):
            return JSONResponse({"error": "Something went wrong reading your note. Try again."}, status_code=400)
        try:
            save_note(user["id"], payload.get("kind"), payload.get("body"), payload.get("context"))
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)
        return JSONResponse({"ok": True, "message": NOTE_THANKS})
    form = await request.form()
    back = _back_path(form.get("path"))
    try:
        save_note(user["id"], form.get("kind"), form.get("body"), {"path": back})
    except ValueError as exc:
        return redirect(back, str(exc), "warn")
    return redirect(back, NOTE_THANKS, "ok")


@router.get("/community/admin")
async def community_admin(request: Request, notes: str = "new"):
    user = require_admin(request)
    notes = notes if notes in ("new", "archived", "promoted") else "new"
    return render(request, "feedback_admin.html", page="community", page_title="Community administration",
                  reports=feedback_for(user["id"], all_profiles=True), sync=sync_state(), connected=configured(),
                  github_url=repository_url(), notes=quick_notes(notes), notes_state=notes,
                  note_counts=note_counts(), ratings=rating_tally())


@router.post("/community/admin/notes/{note_id}/state")
async def community_note_state(request: Request, note_id: str):
    require_admin(request)
    form = await request.form()
    state = "archived" if form.get("state") == "archived" else "new"
    with db.session() as c:
        changed = c.execute("UPDATE community_notes SET state=? WHERE id=? AND state != 'promoted'", (state, note_id))
    if changed.rowcount != 1:
        raise HTTPException(status_code=404, detail="Note not found.")
    return redirect("/community/admin#quick-notes-title",
                    "Note archived." if state == "archived" else "Note moved back to new.", "ok")


@router.post("/community/admin/sync")
async def community_sync(request: Request):
    require_admin(request)
    await sync_once(force=True)
    return redirect("/community/admin", "GitHub synchronization checked. Review the delivery status below.")


@router.post("/community/admin/{feedback_id}/retry")
async def community_retry(request: Request, feedback_id: str):
    require_admin(request)
    form = await request.form()
    with db.session() as c:
        row = c.execute("SELECT * FROM community_feedback WHERE id=?", (feedback_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Report not found.")
        if row["delivery"] == "ambiguous" and form.get("checked_missing") != "yes":
            return redirect("/community/admin", "Check that no matching issue exists before retrying an unconfirmed delivery.", "warn")
        if row["delivery"] not in ("queued", "ambiguous"):
            return redirect("/community/admin", "This report is not waiting for a retry.", "warn")
        retried = c.execute("UPDATE community_feedback SET delivery='queued',next_attempt_at=0,problem='',updated_at=? "
                            "WHERE id=? AND delivery=?", (time.time(), feedback_id, row["delivery"]))
        if retried.rowcount != 1:
            return redirect("/community/admin", "Delivery changed while this report was being checked. Refresh before retrying.", "warn")
    await sync_once()
    return redirect("/community/admin", "Delivery checked and retried where safe.")


@router.post("/community/admin/issues/{issue_number}/visibility")
async def community_visibility(request: Request, issue_number: int):
    require_admin(request)
    form = await request.form()
    hidden = form.get("hidden") == "yes"
    with db.session() as c:
        row = c.execute("SELECT * FROM community_issues WHERE number=?", (issue_number,)).fetchone()
    if not row:
        raise HTTPException(status_code=404, detail="Issue not found.")
    labels = json.loads(row["labels_json"])
    labels = [label for label in labels if label != "platform:hidden"]
    if hidden:
        labels.append("platform:hidden")
    headers = {"Accept": "application/vnd.github+json", "X-GitHub-Api-Version": "2026-03-10",
               "User-Agent": user_agent()}
    try:
        async with httpx.AsyncClient(timeout=15, headers=headers) as client:
            response = await github_request(client, "PATCH", f"/repos/{repository()}/issues/{issue_number}", payload={"labels": labels})
        cache_issue(response.json())
    except (GitHubError, ValueError):
        return redirect("/community/admin", "GitHub did not confirm this visibility change. Try again later.", "warn")
    return redirect("/community/admin", "Platform visibility updated. The issue itself remains public on GitHub.")


@router.post("/api/community/github/webhook")
async def github_webhook(request: Request):
    secret = config.env("ASTRACORE_GITHUB_WEBHOOK_SECRET")
    if not secret:
        raise HTTPException(status_code=503, detail="Webhook is not configured.")
    chunks = []
    size = 0
    async for chunk in request.stream():
        size += len(chunk)
        if size > 2_000_000:
            raise HTTPException(status_code=413, detail="Payload too large.")
        chunks.append(chunk)
    body = b"".join(chunks)
    expected = "sha256=" + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
    if not hmac.compare_digest(request.headers.get("x-hub-signature-256", ""), expected):
        raise HTTPException(status_code=403, detail="Invalid webhook signature.")
    delivery_id = request.headers.get("x-github-delivery", "")
    if not delivery_id or len(delivery_id) > 100:
        raise HTTPException(status_code=400, detail="Missing delivery identifier.")
    try:
        payload = json.loads(body)
    except (ValueError, UnicodeDecodeError):
        raise HTTPException(status_code=400, detail="Invalid webhook payload.") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload.")
    event = request.headers.get("x-github-event", "")
    if event == "ping":
        return {"accepted": True, "ping": True}
    if not isinstance(payload.get("repository"), dict):
        raise HTTPException(status_code=400, detail="Invalid webhook payload.")
    repo_name = payload["repository"].get("full_name")
    if not isinstance(repo_name, str) or repo_name.lower() != repository().lower():
        raise HTTPException(status_code=403, detail="Unexpected repository.")
    with db.session() as c:
        if c.execute("SELECT 1 FROM community_webhooks WHERE delivery_id=?", (delivery_id,)).fetchone():
            return {"accepted": True, "duplicate": True}
    if event == "issues" and isinstance(payload.get("issue"), dict):
        if payload.get("action") in ("deleted", "transferred"):
            with db.session() as c:
                c.execute("DELETE FROM community_issues WHERE number=?", (payload["issue"].get("number"),))
        else:
            cache_issue(payload["issue"])
    elif event in ("issue_comment", "label"):
        with db.session() as c:
            c.execute("UPDATE community_sync SET next_poll_at=0 WHERE id=1")
    with db.session() as c:
        c.execute("INSERT OR IGNORE INTO community_webhooks(delivery_id,received_at) VALUES(?,?)", (delivery_id, time.time()))
        c.execute("DELETE FROM community_webhooks WHERE received_at<?", (time.time() - 30 * 86400,))
    return {"accepted": True}
