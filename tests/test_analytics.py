"""Plausible visit counts (#440): off in local mode, served from this site, admins not counted, the dashboard
on /admin. Plausible itself is never contacted: `_fetch` is replaced."""
from __future__ import annotations

import json

import httpx
import pytest

from astracore import config
from astracore.core import analytics
from test_core import browser, eve, new_id, sso_login  # noqa: F401 (fixtures)

SCRIPT = "https://plausible.io/js/pa-TEST.js"
DASHBOARD = "https://plausible.io/share/astracore.example?auth=abc"
SNIPPET = '<script async src="/stats/script.js"></script>'


@pytest.fixture()
def counting(monkeypatch):
    """Analytics on, as in production with ASTRACORE_PLAUSIBLE_SCRIPT set. Returns the forwarded requests."""
    sent = []

    async def fake_fetch(method, url, **kw):
        sent.append({"method": method, "url": url, **kw})
        if method == "GET":
            return httpx.Response(200, content=b"/* plausible */", request=httpx.Request(method, url))
        return httpx.Response(202, request=httpx.Request(method, url))

    monkeypatch.setattr(config, "PLAUSIBLE_SCRIPT", SCRIPT)
    monkeypatch.setattr(analytics, "script_url", lambda: SCRIPT)
    monkeypatch.setattr(analytics, "_fetch", fake_fetch)
    monkeypatch.setitem(analytics._script, "body", b"")
    monkeypatch.setitem(analytics._script, "at", 0.0)
    return sent


def pageview(url="http://testserver/pi"):
    return json.dumps({"n": "pageview", "u": url, "d": "testserver", "r": None})


def admin_browser(browser, eve):
    c = browser()
    sso_login(c, eve, next(iter(config.ADMIN_CHARACTER_IDS)), "Boss")
    assert c.get("/admin").status_code == 200
    return c


def test_off_in_local_mode_even_when_configured(browser, monkeypatch):
    monkeypatch.setattr(config, "PLAUSIBLE_SCRIPT", SCRIPT)
    assert not config.PRODUCTION and analytics.script_url() is None and not analytics.enabled()
    c = browser()
    assert SNIPPET not in c.get("/").text
    assert c.get("/stats/script.js").status_code == 404
    assert c.post("/stats/event", content=pageview()).status_code == 404
    assert "No advertising" in c.get("/privacy").text and "Plausible" not in c.get("/privacy").text


def test_only_an_https_script_counts(monkeypatch):
    monkeypatch.setattr(config, "PRODUCTION", True)
    for raw, ok in ((SCRIPT, True), ("http://plausible.io/js/pa-x.js", False), ("plausible.io/js/x.js", False),
                    ("https://plausible.io/share/x", False), ("", False)):
        monkeypatch.setattr(config, "PLAUSIBLE_SCRIPT", raw)
        assert (analytics.script_url() == raw) is ok, raw


def test_pages_load_the_counter_from_this_site(browser, counting):
    c = browser()
    r = c.get("/")
    assert SNIPPET in r.text and 'plausible.init({endpoint:"/stats/event"})' in r.text
    csp = r.headers["content-security-policy"]
    assert "script-src 'self' 'nonce-" in csp and "plausible.io" not in csp   # nothing third-party in the CSP
    js = c.get("/stats/script.js")
    assert js.status_code == 200 and js.content == b"/* plausible */"
    assert js.headers["content-type"].startswith("application/javascript")
    c.get("/stats/script.js")
    assert [s["url"] for s in counting] == [SCRIPT]                         # fetched once, then reused
    assert "Visit counts" in c.get("/privacy").text


def test_script_failure_serves_an_empty_script(browser, counting, monkeypatch):
    async def down(method, url, **kw):
        raise httpx.ConnectError("down")

    monkeypatch.setattr(analytics, "_fetch", down)
    r = browser().get("/stats/script.js")
    assert r.status_code == 200 and r.content == b""


def test_event_is_passed_on_with_the_visitor_address_and_without_cookies(browser, eve, counting):
    c = browser()
    sso_login(c, eve, new_id(), "Pilot")                                    # signed in: has a session cookie
    r = c.post("/stats/event", content=pageview(), headers={"cf-connecting-ip": "203.0.113.7",
               "user-agent": "Mozilla/5.0 Test", "content-type": "text/plain"})
    assert r.status_code == 202                                            # no CSRF token needed
    (sent,) = counting
    assert sent["url"] == "https://plausible.io/api/event" and sent["content"] == pageview().encode()
    headers = {k.lower(): v for k, v in sent["headers"].items()}
    assert headers["x-forwarded-for"] == "203.0.113.7" and headers["user-agent"] == "Mozilla/5.0 Test"
    assert "cookie" not in headers and "authorization" not in headers and "x-csrf-token" not in headers


@pytest.mark.parametrize("body, headers", [
    (pageview(), {}),                                                       # no real visitor address
    (pageview(), {"cf-connecting-ip": "not-an-ip"}),
    (pageview("https://elsewhere.example/x"), {"cf-connecting-ip": "203.0.113.7"}),   # not this site
    ("not json", {"cf-connecting-ip": "203.0.113.7"}),
    (json.dumps({"n": "pageview", "u": "http://testserver/" + "x" * 5000}), {"cf-connecting-ip": "203.0.113.7"}),
])
def test_events_that_are_not_ours_are_dropped(browser, counting, body, headers):
    assert browser().post("/stats/event", content=body, headers=headers).status_code == 202
    assert counting == []


def test_admin_pilots_are_not_counted(browser, eve, counting):
    c = admin_browser(browser, eve)
    assert SNIPPET not in c.get("/").text
    c.post("/stats/event", content=pageview(), headers={"cf-connecting-ip": "203.0.113.7"})
    assert counting == []


def test_admin_usage_panel_embeds_the_shared_dashboard(browser, eve, counting, monkeypatch):
    c = admin_browser(browser, eve)
    monkeypatch.setattr(config, "PLAUSIBLE_DASHBOARD", "")
    r = c.get("/admin")
    assert "Counting visits" in r.text and "ASTRACORE_PLAUSIBLE_DASHBOARD" in r.text and "<iframe" not in r.text
    assert "frame-src" not in r.headers["content-security-policy"]

    monkeypatch.setattr(config, "PLAUSIBLE_DASHBOARD", DASHBOARD)
    r = c.get("/admin")
    assert 'src="https://plausible.io/share/astracore.example?auth=abc&amp;embed=true&amp;theme=system"' in r.text
    assert "frame-src https://plausible.io;" in r.headers["content-security-policy"]
    assert "frame-src" not in c.get("/").headers["content-security-policy"]   # only the admin page may frame it


def test_admin_usage_panel_says_why_nothing_is_counted(browser, eve, monkeypatch):
    c = admin_browser(browser, eve)
    monkeypatch.setattr(config, "PLAUSIBLE_SCRIPT", "")
    assert "Set <code>ASTRACORE_PLAUSIBLE_SCRIPT</code>" in c.get("/admin").text
    monkeypatch.setattr(config, "PLAUSIBLE_SCRIPT", SCRIPT)                 # configured, but this is local mode
    assert "only counted on the production site" in c.get("/admin").text
