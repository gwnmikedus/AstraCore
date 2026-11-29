import asyncio
import os
import tempfile

import pytest

# Isolated data and env for tests - never touch the real data/ directory or the real .env files.
_tmp = tempfile.mkdtemp(prefix="astracore_test_")
os.environ["ASTRACORE_MODE"] = "local"
os.environ["ASTRACORE_DATA"] = _tmp
os.environ["ASTRACORE_ENV_FILE"] = os.path.join(_tmp, ".env.test")
os.environ["ASTRACORE_STATIC_DATA"] = os.path.join(_tmp, "static")
os.environ["ASTRACORE_PUBLIC_URL"] = "http://testserver"
os.environ["EVE_CLIENT_ID"] = "test-client"
os.environ["EVE_CLIENT_SECRET"] = "test-secret"
os.environ["ASTRACORE_TOKEN_KEY"] = "LzXbW8vH3sYv0vY3t0X8m3N2yQ0Zq1b8m7k6l5j4h3g="
os.environ["ASTRACORE_SESSION_SECRET"] = "test-session-secret"
os.environ["ASTRACORE_ADMIN_CHARACTER_IDS"] = "90000001"

from astracore import db  # noqa: E402

db.init()

import astracore.modules.pi.module  # noqa: E402,F401  (registers AstracorePI)


@pytest.fixture(autouse=True)
def isolated_request_limits():
    from astracore.core.ratelimit import LIMITER

    LIMITER.clear()
    yield
    LIMITER.clear()


@pytest.fixture(autouse=True)
def isolated_community_worker(monkeypatch):
    from astracore.core import community

    async def idle():
        await asyncio.Event().wait()

    # API behavior is exercised explicitly with mocked transports, never a live repository.
    monkeypatch.setattr(community, "run_sync_loop", idle)
    for field in ("APP_ID", "INSTALLATION_ID", "PRIVATE_KEY_PATH", "WEBHOOK_SECRET", "TOKEN"):
        monkeypatch.setenv(f"ASTRACORE_GITHUB_{field}", "")


@pytest.fixture(autouse=True)
def isolated_market_history(monkeypatch):
    from astracore.modules.pi import service

    async def idle():
        return None

    # The startup warm-up of regional trade history calls ESI; tests never reach the network.
    monkeypatch.setattr(service, "warm_history", idle)


@pytest.fixture(autouse=True)
def all_courier_providers(monkeypatch):
    """Planner tests run with every courier provider active (including VOC's Delve routes) and VOC's built-in buyback
    offered, so they don't depend on which provider a deployment uses. Tests of the defaults set `config.COURIERS` /
    `config.BUYBACKS` themselves."""
    from astracore import config

    monkeypatch.setattr(config, "COURIERS", ["humpback", "voc"])
    monkeypatch.setattr(config, "BUYBACKS", ["voc"])


@pytest.fixture(autouse=True)
def offline_courier_tariffs(monkeypatch):
    """Courier tariffs are never read from the providers' sites in tests: every request fails, so the cached or
    fallback routes stay in use. Tests of the refresh itself install their own mock transport."""
    import httpx

    from astracore.modules.pi.static_data import carrier

    def unreachable(request):
        raise httpx.ConnectError("tests never reach courier sites", request=request)

    monkeypatch.setattr(carrier, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(unreachable)))


@pytest.fixture(autouse=True)
def home_regions_include_delve(monkeypatch):
    """Planner tests use Delve systems (VOC's pickups) as a local drop-off: count Delve as a home region too.
    Tests of the default home regions set `config.HOME_REGIONS` themselves."""
    from astracore import config

    monkeypatch.setattr(config, "HOME_REGIONS", ["Paragon Soul", "Esoteria", "Delve"])


@pytest.fixture(autouse=True)
def offline_affiliations(monkeypatch):
    """Area loads and profile refreshes read every character's alliance from ESI (#298); tests never reach it.
    Tests of that refresh put `REAL_REFRESH_AFFILIATIONS` back and answer it with a fake ESI."""
    from astracore.esi import character

    async def unchanged(esi, characters):
        return []

    monkeypatch.setattr(character, "refresh_affiliations", unchanged)


from astracore.esi.character import refresh_affiliations as REAL_REFRESH_AFFILIATIONS  # noqa: E402,F401


@pytest.fixture(autouse=True)
def offline_courier_reach(monkeypatch):
    """The gate distance to a courier pickup outside the area comes from ESI's route endpoint (#376); tests never
    reach it. They read what's cached; tests of the lookup call `REAL_COURIER_REACH` with a fake ESI."""
    from astracore.modules.pi.planner import courier_reach

    async def cached_only(esi, dropoff, area=None):
        return courier_reach.cached(dropoff)

    monkeypatch.setattr(courier_reach, "ensure", cached_only)


from astracore.modules.pi.planner.courier_reach import ensure as REAL_COURIER_REACH  # noqa: E402,F401


@pytest.fixture(autouse=True)
def offline_hub_reach(monkeypatch):
    """The gate distance to Jita / Amarr for a self-haul trip comes from ESI's route endpoint (#389); tests never
    reach it. They read what's cached; tests of the lookup call `REAL_HUB_REACH` with a fake ESI."""
    from astracore.modules.pi.planner import hub_reach

    async def cached_only(esi, dropoff, area=None):
        return hub_reach.cached(dropoff)

    monkeypatch.setattr(hub_reach, "ensure", cached_only)


from astracore.modules.pi.planner.hub_reach import ensure as REAL_HUB_REACH  # noqa: E402,F401


@pytest.fixture(autouse=True)
def offline_jump_map(monkeypatch):
    """The star map, jump freighter stats and isotope prices for a jump freighter trip (#427) are never fetched
    in tests: plans read only what a test stores itself. Tests of the refresh call the real functions with
    their own fakes."""
    import httpx

    from astracore.modules.pi.static_data import jump_map

    async def nothing(esi):
        return None

    def unreachable(request):
        raise httpx.ConnectError("tests never reach Fuzzwork", request=request)

    monkeypatch.setattr(jump_map, "ensure", nothing)
    monkeypatch.setattr(jump_map, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(unreachable)))
    monkeypatch.setattr(jump_map, "_memo", None)


@pytest.fixture(autouse=True)
def offline_universe(monkeypatch):
    """The solar-system list for the Home autocomplete is never downloaded in tests: every request fails, so
    only a list a test stores itself is used. Tests of the refresh install their own mock transport."""
    import httpx

    from astracore.modules.pi.static_data import universe

    def unreachable(request):
        raise httpx.ConnectError("tests never reach Fuzzwork", request=request)

    monkeypatch.setattr(universe, "_client", lambda: httpx.AsyncClient(transport=httpx.MockTransport(unreachable)))
    monkeypatch.setattr(universe, "_memo", None)


@pytest.fixture(autouse=True)
def offline_courier_quotes(monkeypatch):
    """Public couriers quote routes in their own calculators (#429); tests never ask them. Tests of the lookup
    call `REAL_REFRESH_QUOTES` with a mock transport and saved synthetic answers (tests/fixtures/couriers)."""
    from astracore.modules.pi.static_data import carrier

    async def nothing(origins):
        return 0

    monkeypatch.setattr(carrier, "refresh_quotes", nothing)


from astracore.modules.pi.static_data.carrier import refresh_quotes as REAL_REFRESH_QUOTES  # noqa: E402,F401
