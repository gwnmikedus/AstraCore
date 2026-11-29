"""Plausible visitor counts (#440), served from this site's own origin.

Plausible is cookieless: it keeps no identifier longer than a day and stores no IP address. The browser loads
the site's Plausible script from ``/stats/script.js`` and sends page views to ``/stats/event``; this module
fetches the script and forwards events to Plausible. That keeps the CSP at ``'self'`` and stops ad blockers
from hiding most pilots.

It is off unless ``ASTRACORE_PLAUSIBLE_SCRIPT`` is set, and never runs in local mode. Admin pilots are not
counted. Failures never get in a pilot's way: the script is then empty and an event is dropped.
"""
from __future__ import annotations

import ipaddress
import json
import logging
import time
from typing import Optional
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

import httpx
from fastapi import APIRouter, Request
from fastapi.responses import Response

from astracore import config

log = logging.getLogger("astracore.analytics")
router = APIRouter()

SCRIPT_PATH = "/stats/script.js"
EVENT_PATH = "/stats/event"
SCRIPT_TTL = 6 * 3600   # seconds a fetched script is reused
MAX_EVENT_BYTES = 4096  # a page view is a few hundred bytes
TIMEOUT = 5.0
# Request headers Plausible reads to tell visitors and bots apart. Never cookies or authorization.
FORWARD_HEADERS = ("user-agent", "accept", "accept-language", "origin", "referer")

_script: dict = {"body": b"", "at": 0.0}


def _https_url(raw: str) -> Optional[str]:
    parts = urlsplit(raw)
    return raw if parts.scheme == "https" and parts.netloc else None


def script_url() -> Optional[str]:
    """The site's Plausible script, when analytics is configured for this production site."""
    if not config.PRODUCTION:
        return None
    url = _https_url(config.PLAUSIBLE_SCRIPT)
    return url if url and urlsplit(url).path.endswith(".js") else None


def enabled() -> bool:
    return script_url() is not None


def counts(user: Optional[dict]) -> bool:
    """Whether a page for this viewer loads the counter. Admin pilots are never counted."""
    return enabled() and not (user and user.get("is_admin"))


def event_url() -> str:
    parts = urlsplit(script_url() or "")
    return urlunsplit((parts.scheme, parts.netloc, "/api/event", "", ""))


def dashboard_url() -> Optional[str]:
    """The shared-link dashboard for the admin page, set up for embedding (theme follows the browser)."""
    url = _https_url(config.PLAUSIBLE_DASHBOARD)
    if not url:
        return None
    parts = urlsplit(url)
    query = dict(parse_qsl(parts.query))
    query.setdefault("embed", "true")
    query.setdefault("theme", "system")
    return urlunsplit((parts.scheme, parts.netloc, parts.path, urlencode(query), ""))


def dashboard_origin() -> Optional[str]:
    url = dashboard_url()
    if not url:
        return None
    parts = urlsplit(url)
    return f"{parts.scheme}://{parts.netloc}"


def visitor_ip(request: Request) -> Optional[str]:
    """The visitor's address for Plausible's daily visitor hash. In production the Cloudflare tunnel is the
    only way in and sets CF-Connecting-IP; without it there is no real address, and Plausible would drop an
    event sent with ours anyway."""
    values = request.headers.getlist("cf-connecting-ip")
    if len(values) != 1:
        return None
    try:
        return str(ipaddress.ip_address(values[0].strip()))
    except ValueError:
        return None


def _ours(body: bytes) -> bool:
    """Only page views of this site are passed on, so the endpoint can't relay events for other sites."""
    try:
        data = json.loads(body)
    except ValueError:
        return False
    url = data.get("u") or data.get("url") if isinstance(data, dict) else None
    return isinstance(url, str) and urlsplit(url).netloc == urlsplit(config.PUBLIC_URL).netloc


async def _fetch(method: str, url: str, **kw) -> httpx.Response:
    async with httpx.AsyncClient(timeout=TIMEOUT) as client:
        return await client.request(method, url, **kw)


@router.get(SCRIPT_PATH, include_in_schema=False)
async def script(request: Request):
    if not enabled():
        return Response(status_code=404)
    now = time.time()
    if not _script["body"] or now - _script["at"] > SCRIPT_TTL:
        try:
            r = await _fetch("GET", script_url())
            r.raise_for_status()
            _script.update(body=r.content, at=now)
        except Exception as exc:  # noqa: BLE001 - counting must never break a page
            log.warning("plausible script unavailable: %s", type(exc).__name__)
            _script["at"] = now - SCRIPT_TTL + 300   # keep serving what we have; retry in 5 minutes
    return Response(_script["body"], media_type="application/javascript",
                    headers={"cache-control": "public, max-age=3600"})


@router.post(EVENT_PATH, include_in_schema=False)
async def event(request: Request):
    if not enabled():
        return Response(status_code=404)
    body = await request.body()
    ip = visitor_ip(request)
    user = getattr(request.state, "user", None)
    if not body or len(body) > MAX_EVENT_BYTES or not ip or (user and user.get("is_admin")) or not _ours(body):
        return Response(status_code=202)
    headers = {k: request.headers[k] for k in FORWARD_HEADERS if k in request.headers}
    headers.update({"content-type": "application/json", "x-forwarded-for": ip})
    try:
        r = await _fetch("POST", event_url(), content=body, headers=headers)
        status = r.status_code
    except Exception as exc:  # noqa: BLE001
        log.warning("plausible event not delivered: %s", type(exc).__name__)
        status = 202
    return Response(status_code=status if status < 500 else 202)
