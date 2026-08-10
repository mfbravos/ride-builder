"""Sampling-independent helpers for comparing routed polylines."""

from __future__ import annotations

import math
from collections.abc import Sequence
from itertools import pairwise

from ridebuilder.models import Coordinate, RouteCandidate
from ridebuilder.optimization import haversine_meters

_EARTH_RADIUS_METERS = 6_371_008.8


def polylines_equivalent(
    first: Sequence[Coordinate],
    second: Sequence[Coordinate],
    *,
    tolerance_meters: float = 3,
    minimum_overlap_percent: float = 99,
) -> bool:
    """Return whether two ordered polylines represent the same visible path."""
    first_points = _clean_points(first)
    second_points = _clean_points(second)
    if not first_points or not second_points:
        return not first_points and not second_points
    if (
        haversine_meters(first_points[0], second_points[0]) > tolerance_meters
        or haversine_meters(first_points[-1], second_points[-1]) > tolerance_meters
    ):
        return False
    _, first_length = _resample(first_points, 20)
    _, second_length = _resample(second_points, 20)
    maximum_length_delta = max(10.0, 0.005 * max(first_length, second_length))
    if abs(first_length - second_length) > maximum_length_delta:
        return False
    return (
        polyline_overlap_percent(first_points, second_points, tolerance_meters=tolerance_meters)
        >= minimum_overlap_percent
        and polyline_overlap_percent(second_points, first_points, tolerance_meters=tolerance_meters)
        >= minimum_overlap_percent
    )


def route_candidate_geometry_equivalent(first: RouteCandidate, second: RouteCandidate) -> bool:
    """Compare stage order and paths without depending on provider point density."""
    if len(first.stages) != len(second.stages):
        return False
    return all(
        first_stage.from_poi_id == second_stage.from_poi_id
        and first_stage.to_poi_id == second_stage.to_poi_id
        and polylines_equivalent(first_stage.geometry.points, second_stage.geometry.points)
        for first_stage, second_stage in zip(first.stages, second.stages, strict=True)
    )


def polyline_overlap_percent(
    reference: Sequence[Coordinate],
    alternative: Sequence[Coordinate],
    *,
    sample_interval_meters: float = 15,
    tolerance_meters: float = 8,
) -> float:
    """Estimate how much reference geometry lies on the alternative polyline."""
    if tolerance_meters <= 0:
        raise ValueError("tolerance_meters must be positive")
    reference_samples, _ = _resample(reference, sample_interval_meters)
    alternative_points = _clean_points(alternative)
    if not reference_samples:
        return 100.0
    if not alternative_points:
        return 0.0
    if len(alternative_points) == 1:
        matched = sum(
            haversine_meters(point, alternative_points[0]) <= tolerance_meters
            for point in reference_samples
        )
    else:
        segments = list(pairwise(alternative_points))
        matched = sum(
            min(_point_segment_distance_meters(point, start, end) for start, end in segments)
            <= tolerance_meters
            for point in reference_samples
        )
    return 100.0 * matched / len(reference_samples)


def _resample(
    points: Sequence[Coordinate], interval_meters: float
) -> tuple[list[Coordinate], float]:
    if interval_meters <= 0:
        raise ValueError("sample interval must be positive")
    cleaned = _clean_points(points)
    if len(cleaned) < 2:
        return cleaned, 0.0
    lengths = [haversine_meters(start, end) for start, end in pairwise(cleaned)]
    total = sum(lengths)
    if total <= 0:
        return [cleaned[0]], 0.0
    targets = [index * interval_meters for index in range(int(total // interval_meters) + 1)]
    if not targets or total - targets[-1] > 1e-6:
        targets.append(total)
    samples: list[Coordinate] = []
    segment_index = 0
    segment_start_distance = 0.0
    for target in targets:
        while (
            segment_index < len(lengths) - 1
            and target > segment_start_distance + lengths[segment_index]
        ):
            segment_start_distance += lengths[segment_index]
            segment_index += 1
        length = lengths[segment_index]
        ratio = 0.0 if length <= 0 else (target - segment_start_distance) / length
        ratio = min(1.0, max(0.0, ratio))
        start = cleaned[segment_index]
        end = cleaned[segment_index + 1]
        samples.append(
            Coordinate(
                latitude=start.latitude + (end.latitude - start.latitude) * ratio,
                longitude=start.longitude + (end.longitude - start.longitude) * ratio,
            )
        )
    return samples, total


def _clean_points(points: Sequence[Coordinate]) -> list[Coordinate]:
    cleaned: list[Coordinate] = []
    for point in points:
        if not cleaned or (
            point.latitude != cleaned[-1].latitude or point.longitude != cleaned[-1].longitude
        ):
            cleaned.append(point)
    return cleaned


def _point_segment_distance_meters(point: Coordinate, start: Coordinate, end: Coordinate) -> float:
    latitude = math.radians(point.latitude)

    def projected(coordinate: Coordinate) -> tuple[float, float]:
        return (
            _EARTH_RADIUS_METERS
            * math.radians(coordinate.longitude - point.longitude)
            * math.cos(latitude),
            _EARTH_RADIUS_METERS * math.radians(coordinate.latitude - point.latitude),
        )

    start_x, start_y = projected(start)
    end_x, end_y = projected(end)
    delta_x = end_x - start_x
    delta_y = end_y - start_y
    denominator = delta_x * delta_x + delta_y * delta_y
    if denominator <= 0:
        return math.hypot(start_x, start_y)
    projection = -(start_x * delta_x + start_y * delta_y) / denominator
    projection = min(1.0, max(0.0, projection))
    return math.hypot(start_x + projection * delta_x, start_y + projection * delta_y)
