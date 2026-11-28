"""Page layouts (#318): Characters explains the optional permissions once, and labels built around a
character name keep the possessive attached to it."""
import re
from pathlib import Path

from astracore import db
from test_core import browser, eve, me, new_id, sso_login  # noqa: F401

ROOT = Path(__file__).resolve().parents[1] / "src" / "astracore"


def test_profile_explains_each_optional_permission_once_and_keeps_a_switch_per_character(browser, eve):
    client = browser()
    sso_login(client, eve, new_id(), "Alpha Pilot")
    sso_login(client, eve, new_id(), "Bravo Pilot", path="/auth/login?intent=add")
    db.update_profile(me(client), onboarded=1)
    html = client.get("/profile").text
    guide = re.search(r'<dl class="permission-guide".*?</dl>', html, re.S)
    assert guide, "the permission guide is shown above the accounts"
    whys = re.findall(r"<dd>(.*?)</dd>", guide.group(0), re.S)
    assert whys, "each optional permission is explained"
    for why in whys:
        assert html.count(why) == 1, f"explained once, not per card: {why[:40]}"
    assert html.count('role="switch"') >= 2 * len(whys), "every character keeps its own switches"


def test_tool_pages_leave_the_station_art_to_public_pages():
    for name in ("templates/profile.html", "modules/pi/templates/pi/operate.html"):
        assert "artwork(" not in (ROOT / name).read_text(), name
    credits = (ROOT / "templates/credits.html").read_text()
    assert "artwork(" not in credits, "credits shows one banner: the contributors' own"


def test_route_button_keeps_the_possessive_on_the_name():
    operate = (ROOT / "modules/pi/templates/pi/operate.html").read_text()
    # A flex button puts its gap between every child; the whole label must be one child.
    assert "Send <span class=\"eve-name\">{{ first.name }}</span>’s pickup route to EVE{% endif %}</span>" in operate
    assert "</span>'s" not in operate
