"""Geocoded, optionally optimized route construction."""

from __future__ import annotations

from ridebuilder.models import (
    POI,
    Coordinate,
    Distance,
    POISelection,
    RideTemplate,
    RouteCandidate,
    RouteConstraints,
    StopOrder,
)
from ridebuilder.optimization import NearestNeighborStopOptimizer, OptimizationError, StopOptimizer
from ridebuilder.routing import RoutingProfile, RoutingProvider


class RouteBuildError(RuntimeError):
    """A ride cannot be assembled from the supplied template and POIs."""


class UnsupportedRideTemplateError(RouteBuildError):
    """The template requires orchestration outside a single-route build."""


class RouteConstraintViolation(RouteBuildError):
    """A provider route violates one or more hard route constraints."""

    def __init__(self, violations: list[str]) -> None:
        self.violations = tuple(violations)
        super().__init__("; ".join(violations))


class DefaultRouteBuilder:
    """Resolve POIs and assemble an open, loop, or out-and-back ride."""

    def __init__(self, optimizer: StopOptimizer | None = None) -> None:
        self._optimizer = optimizer or NearestNeighborStopOptimizer()

    async def build(
        self,
        template: RideTemplate,
        pois: list[POI],
        provider: RoutingProvider,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        if template.poi_selection is not POISelection.FIXED:
            raise UnsupportedRideTemplateError(
                "automatic POI selection requires DiversifiedCandidateGenerator"
            )

        poi_by_id: dict[str, POI] = {}
        for poi in pois:
            if poi.id in poi_by_id:
                raise RouteBuildError(f"duplicate POI ID: {poi.id}")
            poi_by_id[poi.id] = poi
        requested_ids = [template.start, *template.stops]
        missing = [poi_id for poi_id in requested_ids if poi_id not in poi_by_id]
        if missing:
            raise RouteBuildError(f"missing required POIs: {', '.join(dict.fromkeys(missing))}")

        resolved_pois: dict[str, POI] = {}
        for poi_id in dict.fromkeys(requested_ids):
            poi = poi_by_id[poi_id]
            coordinate = await self._coordinate_for(poi, provider)
            resolved_pois[poi_id] = poi.model_copy(
                update={"latitude": coordinate.latitude, "longitude": coordinate.longitude}
            )

        stop_ids = list(template.stops)
        if template.stop_order is StopOrder.OPTIMIZED:
            try:
                ordered = self._optimizer.optimize(
                    template,
                    [resolved_pois[poi_id] for poi_id in stop_ids],
                    start=resolved_pois[template.start],
                )
            except OptimizationError as exc:
                raise RouteBuildError(f"could not optimize stops: {exc}") from exc
            stop_ids = [poi.id for poi in ordered]

        forward_ids = [template.start, *stop_ids]
        if template.loop:
            route_ids = [*forward_ids, template.start]
        elif template.out_and_back:
            route_ids = [*forward_ids, *reversed(forward_ids[:-1])]
        else:
            route_ids = forward_ids

        coordinates: list[Coordinate] = []
        for poi_id in route_ids:
            resolved_coordinate = resolved_pois[poi_id].coordinate
            if resolved_coordinate is None:
                raise RouteBuildError("resolved route unexpectedly contains an ungeocoded POI")
            coordinates.append(resolved_coordinate)

        candidate = await provider.route(coordinates, template.constraints, profile=profile)
        expected_stage_count = len(route_ids) - 1
        if len(candidate.stages) != expected_stage_count:
            raise RouteBuildError(
                f"provider returned {len(candidate.stages)} stages; expected {expected_stage_count}"
            )
        stages = [
            stage.model_copy(
                update={"from_poi_id": route_ids[index], "to_poi_id": route_ids[index + 1]}
            )
            for index, stage in enumerate(candidate.stages)
        ]
        candidate = candidate.model_copy(update={"stages": stages})
        validate_constraints(candidate, template.constraints)
        validate_cooldown(candidate, template)
        return candidate

    @staticmethod
    async def _coordinate_for(poi: POI, provider: RoutingProvider) -> Coordinate:
        if poi.coordinate is not None:
            return poi.coordinate
        query = poi.address or poi.name
        results = await provider.geocode(query, limit=1)
        if not results:
            raise RouteBuildError(f"could not geocode POI '{poi.id}' from {query!r}")
        return results[0].coordinate


def validate_constraints(candidate: RouteCandidate, constraints: RouteConstraints) -> None:
    """Enforce constraints whose metrics are available in the normalized result."""

    violations: list[str] = []
    distance = candidate.metrics.distance_meters
    _check_minimum(violations, "route distance", distance, constraints.minimum_distance)
    _check_maximum(violations, "route distance", distance, constraints.maximum_distance)
    for index, stage in enumerate(candidate.stages, start=1):
        stage_distance = stage.metrics.distance_meters
        _check_minimum(
            violations,
            f"stage {index} distance",
            stage_distance,
            constraints.minimum_stage_distance,
        )
        _check_maximum(
            violations,
            f"stage {index} distance",
            stage_distance,
            constraints.maximum_stage_distance,
        )
    metrics = candidate.metrics
    if (
        constraints.maximum_climbing_meters is not None
        and metrics.elevation_gain_meters is not None
        and metrics.elevation_gain_meters > constraints.maximum_climbing_meters
    ):
        violations.append(
            f"elevation gain {metrics.elevation_gain_meters:.0f} m exceeds maximum "
            f"{constraints.maximum_climbing_meters:.0f} m"
        )
    if (
        constraints.maximum_gravel_percent is not None
        and metrics.gravel_percent is not None
        and metrics.gravel_percent > constraints.maximum_gravel_percent
    ):
        violations.append(
            f"gravel {metrics.gravel_percent:.1f}% exceeds maximum "
            f"{constraints.maximum_gravel_percent:.1f}%"
        )
    if (
        constraints.maximum_repeated_roads_percent is not None
        and metrics.repeated_roads_percent is not None
        and metrics.repeated_roads_percent > constraints.maximum_repeated_roads_percent
    ):
        violations.append(
            f"repeated roads {metrics.repeated_roads_percent:.1f}% exceeds maximum "
            f"{constraints.maximum_repeated_roads_percent:.1f}%"
        )
    if violations:
        raise RouteConstraintViolation(violations)


def validate_cooldown(candidate: RouteCandidate, template: RideTemplate) -> None:
    """Require enough riding after the final destination on returning routes."""

    cooldown = template.constraints.cooldown_distance
    if cooldown is None or not (template.loop or template.out_and_back):
        return
    actual_meters = candidate.stages[-1].metrics.distance_meters
    required_meters = cooldown.kilometers * 1000
    if actual_meters < required_meters:
        raise RouteConstraintViolation(
            [
                f"cooldown stage {actual_meters / 1000:.1f} km is below minimum "
                f"{cooldown.kilometers:.1f} km"
            ]
        )


def _check_minimum(
    violations: list[str], label: str, actual_meters: float, boundary: Distance | None
) -> None:
    if boundary is not None and actual_meters < boundary.kilometers * 1000:
        violations.append(
            f"{label} {actual_meters / 1000:.1f} km is below minimum {boundary.kilometers:.1f} km"
        )


def _check_maximum(
    violations: list[str], label: str, actual_meters: float, boundary: Distance | None
) -> None:
    if boundary is not None and actual_meters > boundary.kilometers * 1000:
        violations.append(
            f"{label} {actual_meters / 1000:.1f} km exceeds maximum {boundary.kilometers:.1f} km"
        )
