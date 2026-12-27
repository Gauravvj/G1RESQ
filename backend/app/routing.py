"""Offline road routing over a small OpenStreetMap network (no internet needed).

If a point is outside the covered area the result is a straight line and says
so in `type`, so it is never mistaken for a real road route.
"""
from __future__ import annotations

import gzip
import heapq
import json
import math
from functools import lru_cache
from pathlib import Path
from typing import Optional

ROADS_FILE = Path(__file__).resolve().parent / "data" / "roads.json.gz"

# Assumed average city speeds in km/h, not measured: motorway ... tertiary
SPEED_KMH = (60.0, 45.0, 35.0, 30.0, 25.0)
OFF_ROAD_KMH = 15.0        # from the point to the nearest main road
STRAIGHT_LINE_KMH = 25.0
MAX_SNAP_KM = 2.0


def haversine_km(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p1, p2 = math.radians(lat1), math.radians(lat2)
    dp, dl = p2 - p1, math.radians(lon2 - lon1)
    a = math.sin(dp / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(dl / 2) ** 2
    return 6371.0 * 2 * math.atan2(math.sqrt(a), math.sqrt(1 - a))


class RoadGraph:
    def __init__(self, data: dict) -> None:
        self.nodes: list[list[float]] = data["nodes"]
        self.out: list[list[tuple[int, float, float, int, bool]]] = [[] for _ in self.nodes]
        self.edges = data["edges"]
        incoming: list[list[int]] = [[] for _ in self.nodes]
        for i, (a, b, cls, oneway, flat) in enumerate(self.edges):
            km = sum(
                haversine_km(flat[k], flat[k + 1], flat[k + 2], flat[k + 3]) for k in range(0, len(flat) - 2, 2)
            )
            hours = km / SPEED_KMH[cls]
            self.out[a].append((b, hours, km, i, False))
            incoming[b].append(a)
            if not oneway:
                self.out[b].append((a, hours, km, i, True))
                incoming[a].append(b)
        self.usable = self._largest_connected(incoming)

    def _largest_connected(self, incoming: list[list[int]]) -> list[int]:
        """Junctions that can all reach each other, so a snapped point is never a dead end."""
        def reach(start: int, neighbours) -> set[int]:
            seen, stack = {start}, [start]
            while stack:
                for n in neighbours(stack.pop()):
                    if n not in seen:
                        seen.add(n)
                        stack.append(n)
            return seen

        best: set[int] = set()
        left = set(range(len(self.nodes)))
        while left and len(best) < len(left):
            start = min(left)
            group = reach(start, lambda n: (e[0] for e in self.out[n])) & reach(start, lambda n: incoming[n])
            left -= group
            if len(group) > len(best):
                best = group
        return sorted(best)

    def nearest(self, lat: float, lng: float) -> tuple[int, float]:
        k = math.cos(math.radians(lat))
        node = min(self.usable, key=lambda n: (self.nodes[n][0] - lat) ** 2 + ((self.nodes[n][1] - lng) * k) ** 2)
        return node, haversine_km(lat, lng, *self.nodes[node])

    def shortest(self, start: int, goal: int) -> Optional[tuple[list[list[float]], float, float]]:
        """A* by travel time. Returns (points, km, hours)."""
        glat, glng = self.nodes[goal]
        fastest = max(SPEED_KMH)
        best = {start: 0.0}
        came: dict[int, tuple[int, float, int, bool]] = {}
        heap = [(0.0, start)]
        done: set[int] = set()
        while heap:
            _, node = heapq.heappop(heap)
            if node == goal:
                break
            if node in done:
                continue
            done.add(node)
            for nxt, hours, km, edge, backwards in self.out[node]:
                cost = best[node] + hours
                if cost < best.get(nxt, math.inf):
                    best[nxt] = cost
                    came[nxt] = (node, km, edge, backwards)
                    heapq.heappush(heap, (cost + haversine_km(*self.nodes[nxt], glat, glng) / fastest, nxt))
        if goal not in best:
            return None
        parts, total_km, node = [], 0.0, goal
        while node != start:
            prev, km, edge, backwards = came[node]
            flat = self.edges[edge][4]
            pts = [[flat[i], flat[i + 1]] for i in range(0, len(flat), 2)]
            parts.append(pts[::-1] if backwards else pts)
            total_km += km
            node = prev
        points = [self.nodes[start]]
        for pts in reversed(parts):
            points.extend(pts[1:])
        return points, total_km, best[goal]


@lru_cache(maxsize=1)
def load_graph() -> Optional[RoadGraph]:
    if not ROADS_FILE.exists():
        return None
    return RoadGraph(json.loads(gzip.decompress(ROADS_FILE.read_bytes())))


def _straight(a: tuple[float, float], b: tuple[float, float], steps: int = 4) -> list[list[float]]:
    return [
        [round(a[0] + (b[0] - a[0]) * i / steps, 6), round(a[1] + (b[1] - a[1]) * i / steps, 6)]
        for i in range(steps + 1)
    ]


def route_leg(a: tuple[float, float], b: tuple[float, float]) -> dict:
    """One leg: {points, km, minutes, type}, type is "road" or "straight_line"."""
    graph = load_graph()
    if graph is not None:
        na, da = graph.nearest(*a)
        nb, db = graph.nearest(*b)
        if max(da, db) <= MAX_SNAP_KM:
            found = graph.shortest(na, nb)
            if found is not None:
                points, km, hours = found
                return {
                    "points": [list(a), *points, list(b)],
                    "km": km + da + db,
                    "minutes": (hours + (da + db) / OFF_ROAD_KMH) * 60,
                    "type": "road",
                }
    km = haversine_km(*a, *b)
    return {"points": _straight(a, b), "km": km, "minutes": km / STRAIGHT_LINE_KMH * 60, "type": "straight_line"}


def plan_trip(ambulance: tuple, incident: tuple, hospital: tuple) -> dict:
    """Ambulance -> incident -> hospital."""
    first, second = route_leg(ambulance, incident), route_leg(incident, hospital)
    return {
        "route": first["points"] + second["points"][1:],
        "incident_index": len(first["points"]) - 1,
        "distance_km": round(first["km"] + second["km"], 2),
        "eta_incident_min": max(1, round(first["minutes"])),
        "eta_min": max(2, round(first["minutes"] + second["minutes"])),
        "route_type": "road" if first["type"] == second["type"] == "road" else "straight_line",
    }
