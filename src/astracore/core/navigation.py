"""Canonical destinations for the operation and its supporting pages.

Area and Assumptions are Plan sub-views (/pi/plan/area, /pi/plan/assumptions), reached from the Plan page (#312).
"""

# The four places for signed-in pilots (#315). Home is the AstraCore wordmark: a summary that hands off to Operate.
PRIMARY_NAV = [
    ("Plan", "/pi/plan", "layers", "Build a plan around your playtime"),
    ("Operate", "/pi/operate", "timer", "Run your current operation"),
    ("Characters", "/profile", "users", "Manage your connected alts"),
    ("Community", "/community", "orbit", "Roadmap, your feedback and credits"),
]

COMMUNITY_PATHS = (
    "/project", "/credits", "/releases", "/roadmap", "/community",
    "/feedback", "/what-we-read", "/privacy",
)


def section_for(path: str) -> str:
    """Keep the parent destination selected on its supporting pages."""
    if path in ("/", "/about", "/welcome"):
        return "/"
    if path == "/profile" or path.startswith("/profile/") or path == "/pi/reset":
        return "/profile"
    if path == "/pi/glossary":
        return ""   # a help page linked from the "?" answers, not a plan setup step
    if path == "/pi/operate" or path.startswith("/pi/operate/"):
        return "/pi/operate"
    if path == "/pi" or path.startswith("/pi/"):
        return "/pi/plan"
    if any(path == prefix or path.startswith(prefix + "/") for prefix in COMMUNITY_PATHS):
        return "/community"
    return ""
