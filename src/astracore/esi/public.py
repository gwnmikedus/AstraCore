"""Public (unauthenticated) ESI lookups: names, sov, systems, planets, gates, markets."""
from __future__ import annotations

import asyncio
from typing import Any, Dict, Iterable, List, Optional

from .client import ESI_ROOT, STATIC_TTL, ESIClient, ESIError


async def resolve_names(esi: ESIClient, names: List[str]) -> Dict[str, List[dict]]:
    names = [n for n in (x.strip() for x in names) if n]
    if not names:
        return {}
    return await esi.post("/universe/ids/", names, ttl=STATIC_TTL, stale_ok=True)


async def ids_to_names(esi: ESIClient, ids: Iterable[int]) -> Dict[int, str]:
    ids = sorted(set(int(i) for i in ids))
    out: Dict[int, str] = {}
    for i in range(0, len(ids), 900):
        chunk = ids[i:i + 900]
        rows = await esi.post("/universe/names/", chunk, ttl=STATIC_TTL, stale_ok=True)
        out.update({r["id"]: r["name"] for r in rows})
    return out


async def sov_systems(esi: ESIClient, force: bool = False) -> Dict[int, Optional[int]]:
    """Alliance sovereignty by system; faction and unclaimed systems have no alliance."""
    data = await esi.get("/sovereignty/systems/", ttl=3600, force=force, stale_ok=not force, base=ESI_ROOT)
    return {row["solar_system_id"]: row["claim"].get("alliance", {}).get("alliance_id")
            for row in data["solar_systems"]}


async def system(esi: ESIClient, system_id: int) -> dict:
    return await esi.get(f"/universe/systems/{system_id}/", ttl=STATIC_TTL, stale_ok=True)


async def planet(esi: ESIClient, planet_id: int) -> dict:
    return await esi.get(f"/universe/planets/{planet_id}/", ttl=STATIC_TTL, stale_ok=True)


async def stargate(esi: ESIClient, gate_id: int) -> dict:
    return await esi.get(f"/universe/stargates/{gate_id}/", ttl=STATIC_TTL, stale_ok=True)


async def route(esi: ESIClient, origin_id: int, destination_id: int) -> List[int]:
    """The shortest gate route between two systems, origin and destination included. The gate network is
    static universe data, so the answer is kept as long as the other universe lookups. Only at the root."""
    data = await esi.post(f"/route/{int(origin_id)}/{int(destination_id)}", {"preference": "Shorter"},
                          ttl=STATIC_TTL, stale_ok=True, base=ESI_ROOT)
    return list(data.get("route") or [])


async def constellation(esi: ESIClient, cid: int) -> dict:
    return await esi.get(f"/universe/constellations/{cid}/", ttl=STATIC_TTL, stale_ok=True)


async def region(esi: ESIClient, rid: int) -> dict:
    return await esi.get(f"/universe/regions/{rid}/", ttl=STATIC_TTL, stale_ok=True)


async def type_info(esi: ESIClient, type_id: int) -> dict:
    return await esi.get(f"/universe/types/{type_id}/", ttl=STATIC_TTL, stale_ok=True)


async def region_orders(esi: ESIClient, region_id: int, type_id: int,
                        force: bool = False) -> Optional[List[dict]]:
    """All orders of one type in a region, or None when ESI didn't answer: a failed fetch must not
    look like an empty market."""
    try:
        return await esi.get(f"/markets/{region_id}/orders/",
                             params={"order_type": "all", "type_id": type_id},
                             ttl=1800, force=force)
    except ESIError:
        return None


async def region_buy_orders(esi: ESIClient, region_id: int) -> Optional[List[dict]]:
    """Every buy order in a region (all types, every page), or None when ESI didn't answer. Player structures
    only appear here with their ranged buy orders (see pi/static_data/destinations.py)."""
    try:
        return await esi.get(f"/markets/{region_id}/orders/", params={"order_type": "buy"}, ttl=1800)
    except ESIError:
        return None


async def region_history(esi: ESIClient, region_id: int, type_id: int) -> Optional[List[dict]]:
    """Daily volume and average price of one type in a region (ESI refreshes it once a day), or None
    when ESI didn't answer: like the order books, a failed fetch must not look like no trade."""
    try:
        return await esi.get(f"/markets/{region_id}/history/", params={"type_id": type_id}, ttl=6 * 3600)
    except ESIError as e:
        return [] if e.status == 404 else None


async def many(coros: Iterable[Any]) -> List[Any]:
    return list(await asyncio.gather(*coros))
