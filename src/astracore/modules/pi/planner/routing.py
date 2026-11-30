"""Pickup route over the gate graph: nearest-neighbour tour from the hub."""
from __future__ import annotations

from typing import Callable, Dict, Iterable, List, Optional, Tuple

from ..intel.area import jumps_from

Distance = Callable[[int, int], int]


def distances(area: dict) -> Distance:
    """Gate jumps between two systems, each start's breadth-first search done once (99 = no route)."""
    cache: Dict[int, Dict[int, int]] = {}

    def d(a: int, b: int) -> int:
        if a not in cache:
            cache[a] = jumps_from(area, a)
        return cache[a].get(b, 99)
    return d


def tour(d: Distance, hub_id: int, system_ids: Iterable[int]) -> Tuple[List[int], int, int]:
    """Nearest-neighbour round from the hub through `system_ids`: (order from the hub, jumps out, jumps back)."""
    todo = sorted(s for s in set(system_ids) if s != hub_id)
    order = [hub_id]
    total = 0
    cur = hub_id
    while todo:
        nxt = min(todo, key=lambda s: d(cur, s))
        total += d(cur, nxt)
        order.append(nxt)
        todo.remove(nxt)
        cur = nxt
    return order, total, d(cur, hub_id) if cur != hub_id else 0


def pickup_route(area: dict, hub_id: int, system_ids: List[int], d: Optional[Distance] = None) -> dict:
    order, out, back = tour(d or distances(area), hub_id, system_ids)
    names = [area["systems"][str(s)]["name"] for s in order]
    return {"order": names, "jumps_out": out, "jumps_back": back, "round_trip_jumps": out + back}
