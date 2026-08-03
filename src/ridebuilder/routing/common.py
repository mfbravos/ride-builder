"""Reusable orchestration for concrete routing adapters."""

from __future__ import annotations

import hashlib
from abc import ABC, abstractmethod
from itertools import pairwise

import httpx

from ridebuilder.models import (
    Coordinate,
    RouteCandidate,
    RouteConstraints,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.routing.base import RoutingProfile


class BaseRoutingProvider(ABC):
    """Build multi-stage routes from a provider's two-point route operation."""

    def __init__(self, *, client: httpx.AsyncClient | None, timeout: float) -> None:
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=timeout, headers={"Accept": "application/json"}
        )

    @property
    @abstractmethod
    def name(self) -> str: ...

    @abstractmethod
    async def route_stage(
        self,
        start: Coordinate,
        end: Coordinate,
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteStage: ...

    async def route(
        self,
        points: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        if len(points) < 2:
            raise ValueError("routing requires at least two points")
        stages: list[RouteStage] = []
        for index, (start, end) in enumerate(pairwise(points)):
            stage = await self.route_stage(start, end, constraints, profile=profile)
            stages.append(
                stage.model_copy(
                    update={
                        "from_poi_id": f"waypoint-{index}",
                        "to_poi_id": f"waypoint-{index + 1}",
                    }
                )
            )
        return RouteCandidate(
            id=_candidate_id(self.name, points, profile),
            provider=self.name,
            stages=stages,
            metrics=aggregate_metrics([stage.metrics for stage in stages]),
            notes=self.constraint_notes(constraints, profile),
        )

    async def route_loop(
        self,
        start: Coordinate,
        stops: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        if not stops:
            raise ValueError("a route loop requires at least one stop")
        return await self.route([start, *stops, start], constraints, profile=profile)

    def constraint_notes(self, constraints: RouteConstraints, profile: RoutingProfile) -> list[str]:
        """Report preferences that cannot be guaranteed by a provider."""

        del constraints, profile
        return []

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    async def __aenter__(self) -> BaseRoutingProvider:
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.aclose()


def aggregate_metrics(metrics: list[RouteMetrics]) -> RouteMetrics:
    if not metrics:
        raise ValueError("cannot aggregate an empty metrics collection")
    distances = [metric.distance_meters for metric in metrics]
    total_distance = sum(distances)
    return RouteMetrics(
        distance_meters=total_distance,
        elevation_gain_meters=_sum_when_complete(metrics, "elevation_gain_meters"),
        estimated_duration_seconds=_sum_when_complete(metrics, "estimated_duration_seconds"),
        bike_path_percent=_weighted_when_complete(metrics, distances, "bike_path_percent"),
        gravel_percent=_weighted_when_complete(metrics, distances, "gravel_percent"),
        repeated_roads_percent=_weighted_when_complete(
            metrics, distances, "repeated_roads_percent"
        ),
        residential_percent=_weighted_when_complete(metrics, distances, "residential_percent"),
        major_road_percent=_weighted_when_complete(metrics, distances, "major_road_percent"),
        paved_percent=_weighted_when_complete(metrics, distances, "paved_percent"),
        metadata_coverage_percent=_weighted_when_complete(
            metrics, distances, "metadata_coverage_percent"
        ),
        turn_count=_sum_int_when_complete(metrics, "turn_count"),
    )


def _sum_when_complete(metrics: list[RouteMetrics], field: str) -> float | None:
    values = [getattr(metric, field) for metric in metrics]
    if any(value is None for value in values):
        return None
    return sum(float(value) for value in values if value is not None)


def _sum_int_when_complete(metrics: list[RouteMetrics], field: str) -> int | None:
    values = [getattr(metric, field) for metric in metrics]
    if any(value is None for value in values):
        return None
    return sum(int(value) for value in values if value is not None)


def _weighted_when_complete(
    metrics: list[RouteMetrics], distances: list[float], field: str
) -> float | None:
    values = [getattr(metric, field) for metric in metrics]
    if any(value is None for value in values):
        return None
    total_distance = sum(distances)
    if total_distance == 0:
        return 0.0
    return (
        sum(
            float(value) * distance
            for value, distance in zip(values, distances, strict=True)
            if value is not None
        )
        / total_distance
    )


def _candidate_id(provider: str, points: list[Coordinate], profile: RoutingProfile) -> str:
    source = "|".join(
        [provider, profile.value]
        + [f"{point.latitude:.7f},{point.longitude:.7f}" for point in points]
    )
    digest = hashlib.sha256(source.encode()).hexdigest()[:16]
    return f"{provider}-{digest}"
