"""Navigation groups stay consistent across canonical pages and planner views."""
import pytest

from astracore import db
from astracore.core import registry
from astracore.modules.pi import service, store
from test_core import browser, eve, me, new_id, sso_login  # noqa: F401
from test_experience import OutboundLinks
from test_planner import pi  # noqa: F401


@pytest.fixture()
def navigator(browser, eve, monkeypatch, pi):
    client = browser()
    sso_login(client, eve, new_id(), "Navigation pilot")
    db.update_profile(me(client), onboarded=1)

    async def no_space(chars, settings, **kw):
        return None

    async def context(profile_id, **kwargs):
        return {"chars": service.planning_characters(profile_id), "s": store.load_settings(profile_id),
                "pi": pi, "books": {}, "area": None, "systems": {}, "tpl": [],
                "calibrated": False, "head_yield": 9000, "dropoff": "", "seller": {}}

    async def tile(profile):
        return {"state": "plan", "href": "/pi/plan", "cta": "Build a plan"}

    monkeypatch.setattr(service, "load_space", no_space)
    monkeypatch.setattr(service, "planning_context", context)
    monkeypatch.setattr(registry.get("pi"), "dashboard_tile", tile)
    return client


def _links(html, marker, end="</nav>"):
    return OutboundLinks.parse(html.split(marker, 1)[1].split(end, 1)[0])


FOUR = ["/pi/plan", "/pi/operate", "/profile", "/community"]


@pytest.mark.parametrize("path,selected,current", [
    ("/", None, None),
    ("/pi/plan", "/pi/plan", "page"),
    ("/pi/plan?view=advanced", "/pi/plan", "page"),
    ("/pi/plan/area", "/pi/plan", "true"),
    ("/pi/plan/assumptions", "/pi/plan", "true"),
    ("/pi/operate", "/pi/operate", "page"),
    ("/profile", "/profile", "page"),
    ("/about", None, None),
])
def test_four_places_and_current_section(navigator, path, selected, current):
    """#315: the header and the narrow-screen menu show the same four places; Home is the wordmark."""
    response = navigator.get(path)
    assert response.status_code == 200, response.text
    shortcuts = _links(response.text, '<nav class="header-shortcuts"')
    assert [(link["text"].strip(), link["attrs"]["href"]) for link in shortcuts] == [
        ("Plan", "/pi/plan"), ("Operate", "/pi/operate"), ("Characters", "/profile"), ("Community", "/community")]
    expected = [(selected, current)] if selected else []
    assert [(link["attrs"]["href"], link["attrs"]["aria-current"]) for link in shortcuts
            if "aria-current" in link["attrs"]] == expected
    assert '<section class="menu-group menu-primary" aria-labelledby="menu-operation-title">' in response.text
    operation = _links(response.text, '<h2 id="menu-operation-title">', "</section>")
    assert [link["attrs"]["href"] for link in operation] == FOUR
    assert [(link["attrs"]["href"], link["attrs"]["aria-current"]) for link in operation
            if "aria-current" in link["attrs"]] == expected
    assert 'class="brand" href="/" aria-label="AstraCore home"' in response.text


def test_signed_in_menu_adds_only_what_the_header_lacks(navigator):
    """Besides the four places (hidden above 860px by nav-menu.css) the menu holds help links and sign out;
    information pages live in the footer."""
    html = navigator.get("/pi/operate").text
    menu = html.split('<div class="menu-panel" id="site-navigation">', 1)[1].split("</details>", 1)[0]
    hrefs = [link["attrs"]["href"] for link in OutboundLinks.parse(menu)]
    assert hrefs == FOUR + ["/feedback?kind=bug", "/feedback?kind=idea"]
    assert 'action="/auth/logout"' in menu and "css/nav-menu.css" in html


@pytest.mark.parametrize("path,here", [("/pi/plan/area", "Area"), ("/pi/plan/assumptions", "Assumptions")])
def test_area_and_assumptions_are_plan_sub_views(navigator, path, here):
    """No PI sub-nav or menu "Plan setup" group (#312): Area and Assumptions link back to Plan and to each other."""
    html = navigator.get(path).text
    links = _links(html, '<nav class="eyebrow plan-subview" aria-label="Plan">')
    assert [link["attrs"]["href"] for link in links] == ["/pi/plan"] + [
        href for href in ("/pi/plan/area", "/pi/plan/assumptions") if href != path]
    assert f'<span aria-current="page">{here}</span>' in html
    for page in (html, navigator.get("/pi/plan").text, navigator.get("/pi/operate").text):
        assert 'aria-label="Plan setup"' not in page and 'class="subnav"' not in page
        assert 'menu-pi-setup-title' not in page


def test_plan_page_reaches_area_and_assumptions(navigator):
    html = navigator.get("/pi/plan").text
    for href in ('href="/pi/plan?view=advanced"', 'href="/pi/plan/area"', 'href="/pi/plan/assumptions"'):
        assert href in html
    assert 'href="/pi/plan/area"' in navigator.get("/pi/plan?view=advanced").text


@pytest.mark.parametrize("old,new", [
    ("/pi/area", "/pi/plan/area"), ("/pi/settings", "/pi/plan/assumptions"),
    ("/pi/settings?expert=1", "/pi/plan/assumptions?expert=1"),
    ("/space", "/pi/plan/area"), ("/settings", "/pi/plan/assumptions"),
])
def test_area_and_settings_urls_redirect_into_plan(browser, old, new):
    r = browser().get(old, follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == new


def test_plan_page_reaches_area_and_assumptions(navigator):
    html = navigator.get("/pi/plan").text
    for href in ('href="/pi/plan?view=advanced"', 'href="/pi/plan/area"', 'href="/pi/plan/assumptions"'):
        assert href in html
    assert 'href="/pi/plan/area"' in navigator.get("/pi/plan?view=advanced").text


@pytest.mark.parametrize("old,new", [
    ("/pi/area", "/pi/plan/area"), ("/pi/settings", "/pi/plan/assumptions"),
    ("/pi/settings?expert=1", "/pi/plan/assumptions?expert=1"),
    ("/space", "/pi/plan/area"), ("/settings", "/pi/plan/assumptions"),
])
def test_area_and_settings_urls_redirect_into_plan(browser, old, new):
    r = browser().get(old, follow_redirects=False)
    assert r.status_code == 301 and r.headers["location"] == new


@pytest.mark.parametrize("path", ["/project", "/credits", "/releases", "/roadmap", "/community/feedback",
                                  "/community/about", "/feedback?kind=bug", "/privacy", "/what-we-read"])
def test_information_pages_share_one_community_destination(navigator, path):
    response = navigator.get(path)
    assert response.status_code == 200
    header = _links(response.text, '<nav class="header-shortcuts"')
    community = [link for link in header if link["attrs"]["href"] == "/community"]
    assert len(community) == 1
    assert community[0]["attrs"]["aria-current"] == ("page" if path == "/community" else "true")


@pytest.mark.parametrize("path,tab", [("/roadmap", "/roadmap"), ("/community/feedback", "/community/feedback"),
                                      ("/community/about", "/community/about"), ("/community", "/roadmap")])
def test_community_has_three_tabs_with_their_own_urls(browser, path, tab):
    """#314: one tab row instead of two chip rows; /community opens the Roadmap unless something of yours moved."""
    html = browser().get(path).text
    links = _links(html, '<nav class="community-page-nav community-tabs" aria-label="Community">')
    assert [link["attrs"]["href"] for link in links] == ["/roadmap", "/community/feedback", "/community/about"]
    assert [link["attrs"]["href"] for link in links if link["attrs"].get("aria-current") == "page"] == [tab]
    assert 'aria-label="On this page"' not in html and 'aria-label="About AstraCore"' not in html
    assert 'href="/feedback?kind=idea"' in html and 'href="/feedback?kind=bug"' in html


@pytest.mark.parametrize("path,selected,current", [
    ("/", None, None), ("/about", None, None),
    ("/community", "/community", "true"), ("/roadmap", "/community", "true"),
    ("/project", "/community", "true"), ("/credits", "/community", "true"),
    ("/releases", "/community", "true"), ("/feedback?kind=bug", "/community", "true"),
    ("/privacy", "/community", "true"), ("/what-we-read", "/community", "true"),
])
def test_signed_out_shortcuts_have_one_current_destination(browser, path, selected, current):
    response = browser().get(path)
    assert response.status_code == 200
    links = _links(response.text, '<nav class="header-shortcuts"')
    assert [link["attrs"]["href"] for link in links] == ["/community"]   # #329: the logo is Home
    active = [(link["attrs"]["href"], link["attrs"]["aria-current"]) for link in links
              if "aria-current" in link["attrs"]]
    assert active == ([(selected, current)] if selected else [])


@pytest.mark.parametrize("admin", [False, True])
def test_admin_navigation_is_visible_only_to_admins(navigator, monkeypatch, admin):
    monkeypatch.setattr(db, "is_admin", lambda profile_id: admin)
    html = navigator.get("/about").text
    header = html.split('<header class="topbar site-header">', 1)[1].split('</header>', 1)[0]
    assert ('href="/admin"' in header) == admin


def test_signed_out_navigation_never_exposes_admin(browser):
    html = browser().get("/about").text
    header = html.split('<header class="topbar site-header">', 1)[1].split('</header>', 1)[0]
    assert 'href="/admin"' not in header


def test_menu_feedback_links_and_single_footer_community_destination(navigator):
    html = navigator.get("/about").text
    help_links = _links(html, 'aria-label="Help improve AstraCore"')
    assert [(link["text"].strip(), link["attrs"]["href"]) for link in help_links] == [
        ("Report a bug", "/feedback?kind=bug"), ("Suggest an idea", "/feedback?kind=idea")]
    footer = _links(html, '<footer class="site-footer">', '</footer>')
    assert [link["attrs"]["href"] for link in footer if link["attrs"]["href"] in ("/community", "/roadmap")] == ["/community"]


@pytest.mark.parametrize("path,selected", [("/pi/reset", "/profile"), ("/pi/glossary", None)])
def test_reset_and_glossary_keep_their_own_section(navigator, path, selected):
    response = navigator.get(path)
    assert response.status_code == 200
    assert 'aria-label="Plan setup"' not in response.text
    shortcuts = _links(response.text, '<nav class="header-shortcuts"')
    assert [link["attrs"]["href"] for link in shortcuts if "aria-current" in link["attrs"]] == (
        [selected] if selected else [])


def test_footer_carries_the_data_credit_line(browser):
    html = browser().get("/about").text
    footer = html.split('<footer class="site-footer">', 1)[1].split("</footer>", 1)[0]
    credit = footer.split('class="legal data-credit">', 1)[1].split("</p>", 1)[0]
    for source in ("ESI (Fenris Creations)", "SDE", "DalShooth", "Courier rates"):
        assert source in credit
    assert 'href="/credits"' in credit


def test_old_paths_redirect_permanently(browser):
    c = browser()
    for old, new in (("/space", "/pi/plan/area"), ("/planner?view=advanced", "/pi/plan?view=advanced"),
                     ("/operate", "/pi/operate"), ("/characters", "/profile"), ("/export/plan.md", "/pi/export/plan.md")):
        r = c.get(old, follow_redirects=False)
        assert r.status_code == 301 and r.headers["location"] == new


@pytest.mark.parametrize("path", ["/", "/about", "/roadmap", "/privacy"])
def test_signed_out_menu_marks_one_place_at_most(browser, path):
    """#329: the landing page under /about no longer counts as Community, and the menu has no in-page PI anchor."""
    html = browser().get(path).text
    menu = html.split('<div class="menu-panel" id="site-navigation">', 1)[1].split("</details>", 1)[0]
    links = OutboundLinks.parse(menu)
    assert "/about#preview" not in [link["attrs"]["href"] for link in links]
    current = [link["attrs"]["href"] for link in links if "aria-current" in link["attrs"]]
    assert len(current) <= 1
    assert current == (["/"] if path in ("/", "/about") else ["/community"])   # /privacy sits under Community
