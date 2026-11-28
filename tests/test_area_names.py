"""Area name feedback and explicit selection of added space, using fictional ESI data."""
from astracore.modules.pi.intel import area, space
from astracore.modules.pi import service, store
from test_core import browser, eve, csrf  # noqa: F401
from test_next_up import _pilot
from test_space_change import _system, _run


class FakeESI:
    async def post(self, path, names, **kwargs):
        assert path == "/universe/ids/"
        return {"systems": [{"id": 101, "name": "Test-A"}]} if "Test-A" in names else {}

    async def get(self, path, **kwargs):
        assert path == "/alliances/99000001/"
        return {"name": "Test Alliance.", "ticker": "TST"}


def test_ticker_and_missing_names_are_reported_per_input(monkeypatch):
    async def sov(*args, **kwargs):
        return {201: 99000001, 202: 99000001}

    monkeypatch.setattr(area.public, "sov_systems", sov)
    ids, found, matches = _run(area._system_ids_for(FakeESI(), "tst, Test-A, Unknown Coalition", False))
    assert ids == [101, 201, 202]
    assert matches == [
        {"input": "tst", "name": "Test Alliance.", "kind": "alliances", "system_ids": [201, 202]},
        {"input": "Test-A", "name": "Test-A", "kind": "systems", "system_ids": [101]},
        {"input": "Unknown Coalition", "name": "", "kind": "missing", "system_ids": []},
    ]
    assert "not found: Unknown Coalition" in found


def test_full_alliance_name_with_no_sovereignty_is_a_match(monkeypatch):
    class Named(FakeESI):
        async def post(self, *args, **kwargs):
            return {"alliances": [{"id": 99000003, "name": "Empty Alliance"}]}

    async def sov(*args, **kwargs):
        return {}

    monkeypatch.setattr(area.public, "sov_systems", sov)
    ids, _, matches = _run(area._system_ids_for(Named(), "Empty Alliance", False))
    assert ids == [] and matches[0]["kind"] == "alliances"


def _matched_area():
    systems = [_system(101, "Test-A", 1), _system(201, "Test-B", 2), _system(202, "Test-C", 3)]
    return {"query": "Test-A, TST", "found": [], "systems": {str(s["system_id"]): s for s in systems},
            "sources": {"alliances": [], "colony_constellations": [], "extra": ["TST"]},
            "matches": [{"input": "TST", "name": "Test Alliance.", "kind": "alliances", "system_ids": [201, 202]},
                        {"input": "Unknown Coalition", "name": "", "kind": "missing", "system_ids": []}]}


def test_select_added_preserves_existing_selection_and_api_reports_matches(browser, eve, monkeypatch):
    c = browser()
    _, pid = _pilot(c, eve, "Area Tester")
    s = store.load_settings(pid)
    s.extra_area = "TST"
    s.selected_constellations = [1]
    store.save_settings(pid, s)

    async def load(*args, **kwargs):
        return _matched_area()

    monkeypatch.setattr(service, "load_space", load)
    page = c.get("/pi/plan/area")
    assert "Test Alliance." in page.text and "Unknown Coalition" in page.text and "not found" in page.text
    assert "Select all added space (2 constellations)" in page.text
    c.post("/pi/plan/area", data={"csrf_token": csrf(c), "extra_area": "TST", "con": "1", "select_added": "1"})
    assert store.load_settings(pid).selected_constellations == [1, 2, 3]
    payload = c.get("/pi/api/area").json()
    assert payload["added_constellations"] == [2, 3] and payload["matches"][0]["input"] == "TST"


def test_unresolved_area_still_renders_feedback(browser, eve, monkeypatch):
    c = browser()
    _pilot(c, eve, "Missing Area Tester")

    async def load(*args, **kwargs):
        return {**_matched_area(), "systems": {}}

    monkeypatch.setattr(service, "load_space", load)
    page = c.get("/pi/plan/area")
    assert page.status_code == 200 and "Unknown Coalition" in page.text and "not found" in page.text


def test_ticker_index_is_reused_and_partial_outage_keeps_valid_matches(monkeypatch):
    from astracore import db
    from astracore.esi.client import ESIUnavailable

    db.kv_set("area_alliance_tickers", None)

    async def sov(*args, **kwargs):
        return {201: 99000001, 202: 99000002}

    class Partial(FakeESI):
        calls = 0
        down = False

        async def get(self, path, **kwargs):
            self.calls += 1
            if path == "/alliances/99000002/":
                if self.down:
                    raise ESIUnavailable("unreachable", "unreachable")
                return {"name": "Other Test Alliance", "ticker": "OTH"}
            return await super().get(path, **kwargs)

    monkeypatch.setattr(area.public, "sov_systems", sov)
    esi = Partial()
    _run(area._system_ids_for(esi, "tst", False))
    assert esi.calls == 2
    _run(area._system_ids_for(esi, "Unknown", False))
    assert esi.calls == 2
    esi.down = True
    ids, _, matches = _run(area._system_ids_for(esi, "Test-A, tst, Unknown", True))
    assert ids == [101, 201]
    assert matches[-1]["incomplete"] is True


def test_select_added_resolves_edited_names_before_selecting_constellations(browser, eve, monkeypatch):
    c = browser()
    _, pid = _pilot(c, eve, "Edited Area Tester")
    settings = store.load_settings(pid)
    settings.extra_area = "Test-A"
    settings.selected_constellations = [1]
    store.save_settings(pid, settings)
    queries = []

    async def load(chars, settings, **kwargs):
        queries.append(settings.extra_area)
        if settings.extra_area == "TST":
            return _matched_area()
        return {**_matched_area(), "matches": [], "systems": {"101": _system(101, "Test-A", 1)}}

    monkeypatch.setattr(service, "load_space", load)
    response = c.post("/pi/plan/area", data={"csrf_token": csrf(c), "extra_area": "TST",
                                           "con": "1", "select_added": "1"})
    assert response.status_code == 200
    assert queries and all(query == "TST" for query in queries)
    saved = store.load_settings(pid)
    assert saved.extra_area == "TST" and saved.selected_constellations == [1, 2, 3]
