"""Verified corridor geometry loading and deterministic shaping-point selection."""

from __future__ import annotations

import json
from dataclasses import dataclass
from itertools import pairwise
from pathlib import Path

from ridebuilder.models import Coordinate, CorridorDefinition, RideTemplate
from ridebuilder.optimization import haversine_meters


class CorridorError(ValueError):
    """A configured corridor geometry cannot be loaded safely."""


@dataclass(frozen=True)
class VerifiedCorridor:
    id: str
    name: str
    type: str
    bonus: float
    source: str
    lines: tuple[tuple[Coordinate, ...], ...]


def load_corridors(template: RideTemplate) -> dict[str, VerifiedCorridor]:
    """Load only explicit GeoJSON LineString geometry from configured files."""

    return {
        corridor_id: _load_corridor(corridor_id, definition)
        for corridor_id, definition in template.corridors.items()
    }


def select_corridor_waypoints(
    corridor: VerifiedCorridor,
    start: Coordinate,
    end: Coordinate,
    *,
    maximum_points: int,
    maximum_detour_ratio: float,
) -> tuple[list[Coordinate], float] | None:
    """Return ordered shaping points when corridor access is geographically coherent."""

    if maximum_points < 1:
        raise ValueError("maximum_points must be positive")
    direct = max(haversine_meters(start, end), 1)
    choices: list[tuple[float, tuple[Coordinate, ...], int, int]] = []
    for line in corridor.lines:
        start_index = min(range(len(line)), key=lambda index: haversine_meters(start, line[index]))
        end_index = min(range(len(line)), key=lambda index: haversine_meters(end, line[index]))
        low, high = sorted((start_index, end_index))
        section = line[low : high + 1]
        if start_index > end_index:
            section = tuple(reversed(section))
        access = haversine_meters(start, section[0]) + haversine_meters(section[-1], end)
        corridor_distance = sum(
            haversine_meters(first, second) for first, second in pairwise(section)
        )
        ratio = (access + corridor_distance) / direct
        choices.append((ratio, section, start_index, end_index))
    ratio, section, _, _ = min(choices, key=lambda item: item[0])
    if ratio > maximum_detour_ratio:
        return None
    if len(section) <= maximum_points:
        selected = list(section)
    elif maximum_points == 1:
        selected = [section[len(section) // 2]]
    else:
        selected = [
            section[round(index * (len(section) - 1) / (maximum_points - 1))]
            for index in range(maximum_points)
        ]
    selected = [
        point
        for point in selected
        if haversine_meters(start, point) > 75 and haversine_meters(end, point) > 75
    ]
    if not selected:
        return None
    return selected, ratio


def select_full_corridor_waypoints(
    corridor: VerifiedCorridor,
    start: Coordinate,
    end: Coordinate,
    *,
    maximum_points: int,
    maximum_detour_ratio: float,
) -> tuple[list[Coordinate], float] | None:
    """Traverse a whole verified corridor once when it forms a coherent scenic extension."""

    if maximum_points < 2:
        raise ValueError("a full corridor traversal requires at least two shaping points")
    direct = max(haversine_meters(start, end), 1)
    forward = _orient_line_sequence(corridor.lines)
    backward = _orient_line_sequence(
        tuple(tuple(reversed(line)) for line in reversed(corridor.lines))
    )
    choices = [
        (_sequence_distance(lines, start, end) / direct, lines) for lines in (forward, backward)
    ]
    ratio, lines = min(choices, key=lambda item: item[0])
    if ratio > maximum_detour_ratio:
        return None
    selected = _sample_polyline(_flatten_lines(lines), maximum_points)
    return selected, ratio


def select_targeted_corridor_extension(
    corridor: VerifiedCorridor,
    start: Coordinate,
    end: Coordinate,
    *,
    target_stage_distance_meters: float,
    maximum_points: int,
    maximum_detour_ratio: float,
) -> tuple[list[Coordinate], float, float] | None:
    """Select a longer contiguous corridor section closest to a stage-distance target."""

    if maximum_points < 2:
        raise ValueError("a corridor extension requires at least two shaping points")
    direct = max(haversine_meters(start, end), 1)
    choices: list[tuple[float, float, tuple[Coordinate, ...]]] = []
    for raw_lines in (
        _orient_line_sequence(corridor.lines),
        _orient_line_sequence(tuple(tuple(reversed(line)) for line in reversed(corridor.lines))),
    ):
        points = _flatten_lines(raw_lines)
        if len(points) < 2:
            continue
        start_index = min(
            range(len(points)), key=lambda index: haversine_meters(start, points[index])
        )
        end_index = min(range(len(points)), key=lambda index: haversine_meters(end, points[index]))
        if start_index > end_index:
            points = tuple(reversed(points))
            start_index = len(points) - 1 - start_index
            end_index = len(points) - 1 - end_index
        cumulative = _cumulative_distances(points)
        for low in range(start_index + 1):
            for high in range(end_index, len(points)):
                if high <= low:
                    continue
                corridor_distance = cumulative[high] - cumulative[low]
                estimated = (
                    haversine_meters(start, points[low])
                    + corridor_distance
                    + haversine_meters(points[high], end)
                )
                ratio = estimated / direct
                if ratio > maximum_detour_ratio:
                    continue
                choices.append(
                    (
                        abs(estimated - target_stage_distance_meters),
                        estimated,
                        points[low : high + 1],
                    )
                )
    if not choices:
        return None
    _, estimated, section = min(choices, key=lambda item: (item[0], item[1]))
    selected = _sample_polyline(section, maximum_points)
    selected = [
        point
        for point in selected
        if haversine_meters(start, point) > 75 and haversine_meters(end, point) > 75
    ]
    if len(selected) < 2:
        return None
    return selected, estimated / direct, estimated


def _orient_line_sequence(
    raw_lines: tuple[tuple[Coordinate, ...], ...],
) -> tuple[tuple[Coordinate, ...], ...]:
    if not raw_lines:
        return ()
    oriented = [raw_lines[0]]
    for raw_line in raw_lines[1:]:
        previous = oriented[-1][-1]
        line = (
            raw_line
            if haversine_meters(previous, raw_line[0]) <= haversine_meters(previous, raw_line[-1])
            else tuple(reversed(raw_line))
        )
        oriented.append(line)
    return tuple(oriented)


def _sequence_distance(
    lines: tuple[tuple[Coordinate, ...], ...], start: Coordinate, end: Coordinate
) -> float:
    total = haversine_meters(start, lines[0][0]) + haversine_meters(lines[-1][-1], end)
    for index, line in enumerate(lines):
        total += sum(haversine_meters(first, second) for first, second in pairwise(line))
        if index:
            total += haversine_meters(lines[index - 1][-1], line[0])
    return total


def _flatten_lines(lines: tuple[tuple[Coordinate, ...], ...]) -> tuple[Coordinate, ...]:
    distinct: list[Coordinate] = []
    for line in lines:
        for point in line:
            if not distinct or haversine_meters(distinct[-1], point) > 1:
                distinct.append(point)
    return tuple(distinct)


def _cumulative_distances(points: tuple[Coordinate, ...]) -> list[float]:
    cumulative = [0.0]
    for first, second in pairwise(points):
        cumulative.append(cumulative[-1] + haversine_meters(first, second))
    return cumulative


def _sample_polyline(points: tuple[Coordinate, ...], maximum_points: int) -> list[Coordinate]:
    if len(points) <= maximum_points:
        return list(points)
    cumulative = _cumulative_distances(points)
    total = cumulative[-1]
    if total <= 0:
        return [points[0]]
    selected: list[Coordinate] = []
    for index in range(maximum_points):
        target = total * index / (maximum_points - 1)
        point_index = min(
            range(len(points)), key=lambda candidate: abs(cumulative[candidate] - target)
        )
        point = points[point_index]
        if not selected or point != selected[-1]:
            selected.append(point)
    return selected


def _load_corridor(corridor_id: str, definition: CorridorDefinition) -> VerifiedCorridor:
    path = Path(definition.geometry_file)
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise CorridorError(
            f"could not read corridor '{corridor_id}' from '{path}': {exc}"
        ) from exc
    try:
        lines = _geojson_lines(payload)
    except (KeyError, TypeError, ValueError) as exc:
        raise CorridorError(
            f"corridor '{corridor_id}' must contain GeoJSON LineString geometry"
        ) from exc
    return VerifiedCorridor(
        id=corridor_id,
        name=definition.name,
        type=definition.type,
        bonus=definition.bonus,
        source=definition.source,
        lines=tuple(lines),
    )


def _geojson_lines(payload: object) -> list[tuple[Coordinate, ...]]:
    if not isinstance(payload, dict):
        raise TypeError
    payload_type = payload.get("type")
    geometries: list[object]
    if payload_type == "FeatureCollection":
        features = payload["features"]
        if not isinstance(features, list):
            raise TypeError
        geometries = [feature["geometry"] for feature in features if isinstance(feature, dict)]
    elif payload_type == "Feature":
        geometries = [payload["geometry"]]
    else:
        geometries = [payload]
    lines: list[tuple[Coordinate, ...]] = []
    for geometry in geometries:
        if not isinstance(geometry, dict):
            raise TypeError
        geometry_type = geometry.get("type")
        coordinates = geometry.get("coordinates")
        if geometry_type == "LineString":
            lines.append(_line(coordinates))
        elif geometry_type == "MultiLineString":
            if not isinstance(coordinates, list):
                raise TypeError
            lines.extend(_line(line) for line in coordinates)
        else:
            raise ValueError
    if not lines:
        raise ValueError
    return lines


def _line(value: object) -> tuple[Coordinate, ...]:
    if not isinstance(value, list) or len(value) < 2:
        raise TypeError
    points: list[Coordinate] = []
    for item in value:
        if (
            not isinstance(item, list)
            or len(item) < 2
            or isinstance(item[0], bool)
            or isinstance(item[1], bool)
            or not isinstance(item[0], int | float)
            or not isinstance(item[1], int | float)
        ):
            raise TypeError
        points.append(Coordinate(longitude=float(item[0]), latitude=float(item[1])))
    return tuple(points)
