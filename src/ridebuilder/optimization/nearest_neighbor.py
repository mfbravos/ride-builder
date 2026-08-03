"""Deterministic geographic stop ordering."""

from __future__ import annotations

import math
from itertools import pairwise

from ridebuilder.models import POI, Coordinate, RideTemplate


class OptimizationError(ValueError):
    """Stops cannot be ordered from the supplied POI data."""


class NearestNeighborStopOptimizer:
    """Build a nearest-neighbor order and improve it with deterministic 2-opt."""

    def optimize(
        self,
        template: RideTemplate,
        stops: list[POI],
        *,
        start: POI | None = None,
    ) -> list[POI]:
        if not stops:
            return []
        if len({poi.id for poi in stops}) != len(stops):
            raise OptimizationError("stop IDs must be unique")

        remaining = list(stops)
        if start is None:
            matches = [poi for poi in remaining if poi.id == template.start]
            if len(matches) != 1:
                raise OptimizationError("start POI must be supplied or included in stops")
            start = matches[0]
            remaining.remove(start)
        elif any(poi.id == start.id for poi in remaining):
            raise OptimizationError("start POI must not also appear in stops")

        start_coordinate = _required_coordinate(start)
        for poi in remaining:
            _required_coordinate(poi)

        ordered: list[POI] = []
        current = start_coordinate
        while remaining:
            next_stop = min(
                remaining,
                key=lambda poi: (haversine_meters(current, _required_coordinate(poi)), poi.id),
            )
            ordered.append(next_stop)
            remaining.remove(next_stop)
            current = _required_coordinate(next_stop)
        return self._two_opt(template, start, ordered)

    @staticmethod
    def _two_opt(template: RideTemplate, start: POI, ordered: list[POI]) -> list[POI]:
        if len(ordered) < 3:
            return ordered
        best = ordered
        best_distance = _path_distance(start, best, close_loop=template.loop)
        improved = True
        while improved:
            improved = False
            for left in range(len(best) - 1):
                for right in range(left + 2, len(best) + 1):
                    candidate = [*best[:left], *reversed(best[left:right]), *best[right:]]
                    distance = _path_distance(start, candidate, close_loop=template.loop)
                    if distance < best_distance - 0.001:
                        best = candidate
                        best_distance = distance
                        improved = True
        return best


def haversine_meters(first: Coordinate, second: Coordinate) -> float:
    """Great-circle distance between two WGS84 coordinates."""

    radius_meters = 6_371_008.8
    latitude_1 = math.radians(first.latitude)
    latitude_2 = math.radians(second.latitude)
    latitude_delta = latitude_2 - latitude_1
    longitude_delta = math.radians(second.longitude - first.longitude)
    haversine = (
        math.sin(latitude_delta / 2) ** 2
        + math.cos(latitude_1) * math.cos(latitude_2) * math.sin(longitude_delta / 2) ** 2
    )
    return 2 * radius_meters * math.asin(min(1.0, math.sqrt(haversine)))


def _path_distance(start: POI, stops: list[POI], *, close_loop: bool) -> float:
    coordinates = [_required_coordinate(start), *[_required_coordinate(stop) for stop in stops]]
    distance = sum(haversine_meters(first, second) for first, second in pairwise(coordinates))
    if close_loop and stops:
        distance += haversine_meters(coordinates[-1], coordinates[0])
    return distance


def _required_coordinate(poi: POI) -> Coordinate:
    coordinate = poi.coordinate
    if coordinate is None:
        raise OptimizationError(f"POI '{poi.id}' must be geocoded before optimization")
    return coordinate
