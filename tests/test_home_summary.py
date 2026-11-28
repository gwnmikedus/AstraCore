"""Home summarises each module and hands off (#313): stale characters get one line, not one each."""
import time

from astracore import db
from astracore.core import pages


def test_stale_characters_share_one_refresh_line(monkeypatch):
    old = time.time() - 9 * 86400
    chars = [{"character_id": i, "name": f"Pilot {i}", "status": "ok", "has_token": True,
              "enabled_modules": [], "synced_at": old + i * 86400} for i in (1, 2, 3)]
    monkeypatch.setattr(db, "pop_notices", lambda pid: [])
    monkeypatch.setattr(pages, "missing_required", lambda ch, module_id: False)
    monkeypatch.setattr(db, "list_characters", lambda pid: chars)
    alerts = pages._alerts(1)
    assert alerts == [{"kind": "info", "text": "3 characters: last ESI refresh 8 days ago.",
                       "form": "/profile/refresh", "action": "Refresh now"}]
    monkeypatch.setattr(db, "list_characters", lambda pid: chars[:1])
    assert pages._alerts(1)[0]["text"] == "Pilot 1: last ESI refresh 8 days ago."
