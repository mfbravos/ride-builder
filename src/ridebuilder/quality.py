"""Provider-metadata and geometry-based route quality analysis."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from itertools import pairwise
from math import atan2, cos, degrees, hypot, radians, sin

from ridebuilder.corridors import VerifiedCorridor
from ridebuilder.models import (
    Coordinate,
    GeometryQualityMetrics,
    PathDetailSpan,
    RideTemplate,
    RouteCandidate,
    RouteIssue,
    RouteStage,
    SegmentQuality,
)
from ridebuilder.optimization import haversine_meters
from ridebuilder.routing.common import aggregate_metrics


class RouteQualityViolation(ValueError):
    """A candidate fails a measurable minimum-quality requirement."""


_PAVED = {"paved", "asphalt", "concrete", "concrete:lanes", "concrete:plates", "paving_stones"}
_UNPAVED = {"unpaved", "gravel", "fine_gravel", "dirt", "ground", "sand", "mud"}
_BIKE_FRIENDLY_ROADS = {"cycleway", "path", "residential", "living_street"}
_MAJOR_ROADS = {"motorway", "trunk", "primary", "secondary"}
_ILLEGAL_ROADS = {"motorway", "steps"}
_LOCAL_ROADS = {"residential", "living_street", "service", "unclassified"}
_BIKE_FACILITIES = {"cycleway", "path"}
_CORRIDOR_ROADS = {"primary", "secondary", "tertiary", "unclassified"}


@dataclass(frozen=True)
class _CorridorRun:
    identity: str
    label: str
    start_index: int
    end_index: int
    reliability: str


def analyze_candidate(
    candidate: RouteCandidate,
    template: RideTemplate,
    stage_corridors: dict[tuple[str, str], list[VerifiedCorridor]] | None = None,
    *,
    enforce: bool = True,
) -> RouteCandidate:
    """Attach transparent stage and route quality metrics to a routed candidate."""

    stage_corridors = stage_corridors or {}
    stages = [
        analyze_stage(
            stage,
            template,
            stage_corridors.get((stage.from_poi_id, stage.to_poi_id), []),
        )
        for stage in candidate.stages
    ]
    route_quality = _aggregate_quality(stages)
    metrics = aggregate_metrics([stage.metrics for stage in stages]).model_copy(
        update={
            "bike_path_percent": route_quality.bike_infrastructure_percent,
            "repeated_roads_percent": route_quality.repeated_edge_percent,
            "residential_percent": route_quality.residential_percent,
            "major_road_percent": route_quality.major_road_percent,
            "paved_percent": route_quality.paved_percent,
            "metadata_coverage_percent": route_quality.metadata_coverage_percent,
        }
    )
    enriched = candidate.model_copy(
        update={"stages": stages, "metrics": metrics, "quality": route_quality}
    )
    warnings = quality_warnings(enriched, template) if enforce else []
    return enriched.model_copy(update={"notes": list(dict.fromkeys([*enriched.notes, *warnings]))})


def analyze_stage(
    stage: RouteStage,
    template: RideTemplate,
    corridors: list[VerifiedCorridor] | None = None,
) -> RouteStage:
    """Measure geometry patterns and score reported metadata for one logical stage."""

    corridors = corridors or []
    points = stage.geometry.points
    edge_distances = [haversine_meters(first, second) for first, second in pairwise(points)]
    geometry_distance = sum(edge_distances)
    routed_distance = max(stage.metrics.distance_meters, geometry_distance)
    direct = haversine_meters(points[0], points[-1])
    detour_ratio = routed_distance / direct if direct > 1 else 1.0
    simplified = _simplified_indices(points)
    u_turns, sharp_turns = _turn_counts(points, simplified, endpoint_radius=300)
    significant_turn_indices = _significant_turn_indices(points, simplified)
    destination_radius = template.destination_access.exemption_radius.kilometers * 1000
    navigation_turn_indices = [
        index
        for index in significant_turn_indices
        if haversine_meters(points[index], points[0]) > destination_radius
        and haversine_meters(points[index], points[-1]) > destination_radius
    ]
    cumulative = _cumulative_distances(points)
    turns_under_02, turns_under_01 = _close_turn_counts(navigation_turn_indices, cumulative)
    repeated_percent = _repeated_edge_percent(points, edge_distances)
    raw_loop_issues, loopback_distance = _loop_issues(points, simplified)
    loop_issues, documented_loop_issues = _classify_loop_issues(
        raw_loop_issues, points, edge_distances, corridors
    )
    _, raw_parallel_issues = _parallel_returns(points, simplified)
    parallel_issues, access_parallel_issues = _classify_endpoint_access_issues(
        raw_parallel_issues, points
    )
    parallel_count = len(parallel_issues)
    short_diversion_issues = _short_diversion_issues(
        stage,
        template,
        edge_distances,
        significant_turn_indices,
        corridors,
    )
    zigzag_issues = _zigzag_issues(
        stage,
        template,
        significant_turn_indices,
        cumulative,
        corridors,
    )
    disconnected = any(distance > max(2_000, routed_distance * 0.35) for distance in edge_distances)
    straight_fallback = len(points) == 2 and detour_ratio <= 1.05
    issues = [
        *loop_issues,
        *documented_loop_issues,
        *parallel_issues,
        *access_parallel_issues,
        *short_diversion_issues,
        *zigzag_issues,
    ]
    if disconnected:
        issues.append(
            RouteIssue(
                kind="disconnected_geometry",
                start_index=0,
                end_index=len(points) - 1,
                message="geometry contains an implausibly large gap",
                severity="reject",
            )
        )
    if straight_fallback:
        issues.append(
            RouteIssue(
                kind="straight_line_fallback",
                start_index=0,
                end_index=1,
                message="stage contains only direct fallback geometry",
                severity="reject",
            )
        )
    issues.extend(_illegal_road_issues(stage))

    segments = _segment_scores(stage, template, corridors)
    coverage_distance = sum(
        segment.distance_meters
        for segment in segments
        if any(not value.endswith(":missing") for value in segment.classifications)
    )
    road_quality = _weighted_segment_score(segments)
    corridor_overlap = _corridor_overlap_percent(points, edge_distances, corridors)
    if road_quality is not None and corridors and corridor_overlap is not None:
        bonus = max(corridor.bonus for corridor in corridors)
        road_quality = _clamp(road_quality + bonus * corridor_overlap / 100)

    road_class_distances = _detail_distances(stage, "road_class", edge_distances)
    surface_distances = _detail_distances(stage, "surface", edge_distances)
    bike_network_distances = _detail_distances(stage, "bike_network", edge_distances)
    road_known = sum(
        distance for value, distance in road_class_distances.items() if value != "missing"
    )
    network_known = sum(
        distance for value, distance in bike_network_distances.items() if value != "missing"
    )
    metadata_distance = max(coverage_distance, road_known, network_known)
    denominator = max(routed_distance, 1)
    bike_distance = sum(
        distance
        for value, distance in road_class_distances.items()
        if value in {"cycleway", "path"}
    ) + sum(distance for value, distance in bike_network_distances.items() if value != "missing")
    bike_friendly = sum(
        distance
        for value, distance in road_class_distances.items()
        if value in _BIKE_FRIENDLY_ROADS
    )
    if corridor_overlap is not None and any(
        corridor.type in {"bike_path", "bike_lane", "scenic_bikeway"} for corridor in corridors
    ):
        verified_bike_distance = denominator * corridor_overlap / 100
        bike_distance = max(bike_distance, verified_bike_distance)
        bike_friendly = max(bike_friendly, verified_bike_distance)
    residential = sum(
        distance
        for value, distance in road_class_distances.items()
        if value in {"residential", "living_street"}
    )
    major = sum(
        distance for value, distance in road_class_distances.items() if value in _MAJOR_ROADS
    )
    paved = sum(distance for value, distance in surface_distances.items() if value in _PAVED)
    low_value_diversions = sum(
        issue.kind == "short_diversion_low_value" for issue in short_diversion_issues
    )
    justified_diversions = len(short_diversion_issues) - low_value_diversions
    zigzag_count = len(zigzag_issues)
    corridor_continuity = _corridor_continuity_score(
        stage,
        template,
        edge_distances,
        turns_under_02,
        low_value_diversions,
        zigzag_count,
    )
    navigation_simplicity = _navigation_simplicity_score(
        template,
        navigation_turn_indices,
        turns_under_02,
        short_diversion_issues,
        zigzag_count,
    )
    quality = GeometryQualityMetrics(
        direct_distance_meters=direct,
        detour_ratio=detour_ratio,
        net_progress_ratio=min(1.0, direct / denominator),
        repeated_edge_percent=repeated_percent,
        loopback_distance_meters=loopback_distance,
        parallel_return_count=parallel_count,
        u_turn_count=u_turns,
        sharp_turn_count=sharp_turns,
        sharp_turn_density=sharp_turns / max(routed_distance / 1000, 0.001),
        turn_density_per_mile=len(significant_turn_indices)
        / max(routed_distance / 1609.344, 0.001),
        turns_within_0_2_miles=turns_under_02,
        turns_within_0_1_miles=turns_under_01,
        short_diversion_count=len(short_diversion_issues),
        low_value_short_diversion_count=low_value_diversions,
        justified_short_diversion_count=justified_diversions,
        zigzag_count=zigzag_count,
        corridor_continuity_score=corridor_continuity,
        navigation_simplicity_score=navigation_simplicity,
        rectangular_loop_count=len(loop_issues),
        artificial_detour_count=(
            len(loop_issues) + parallel_count + low_value_diversions + zigzag_count
        ),
        metadata_coverage_percent=min(100.0, 100 * metadata_distance / denominator),
        road_quality_score=road_quality,
        bike_infrastructure_percent=_percent_or_none(
            bike_distance, denominator, road_known + network_known
        ),
        bike_friendly_percent=_percent_or_none(bike_friendly, denominator, road_known),
        residential_percent=_percent_or_none(residential, denominator, road_known),
        major_road_percent=_percent_or_none(major, denominator, road_known),
        paved_percent=_percent_or_none(paved, denominator, sum(surface_distances.values())),
        corridor_overlap_percent=corridor_overlap,
        selected_corridors=[corridor.id for corridor in corridors],
        disconnected=disconnected,
        straight_line_fallback=straight_fallback,
    )
    metrics = stage.metrics.model_copy(
        update={
            "bike_path_percent": quality.bike_infrastructure_percent,
            "repeated_roads_percent": quality.repeated_edge_percent,
            "residential_percent": quality.residential_percent,
            "major_road_percent": quality.major_road_percent,
            "paved_percent": quality.paved_percent,
            "metadata_coverage_percent": quality.metadata_coverage_percent,
        }
    )
    return stage.model_copy(
        update={
            "metrics": metrics,
            "quality": quality,
            "issues": issues,
            "segment_scores": segments,
        }
    )


def quality_warnings(candidate: RouteCandidate, template: RideTemplate) -> list[str]:
    quality = candidate.quality
    if quality is None:
        return ["quality metrics unavailable"]
    rejecting = [
        issue.message
        for stage in candidate.stages
        for issue in stage.issues
        if issue.severity == "reject"
    ]
    if rejecting:
        raise RouteQualityViolation("; ".join(dict.fromkeys(rejecting)))
    limits = template.quality_limits
    warnings: list[str] = []
    checks: tuple[tuple[bool, str], ...] = (
        (
            quality.repeated_edge_percent > limits.max_repeated_road_percent,
            f"repeated roads {quality.repeated_edge_percent:.1f}% exceed "
            f"{limits.max_repeated_road_percent:.1f}%",
        ),
        (
            quality.u_turn_count > limits.max_u_turns,
            f"U-turns {quality.u_turn_count} exceed {limits.max_u_turns}",
        ),
        (
            quality.rectangular_loop_count > limits.max_rectangular_loops,
            f"rectangular loops {quality.rectangular_loop_count} exceed "
            f"{limits.max_rectangular_loops}",
        ),
    )
    for failed, message in checks:
        if failed:
            if limits.enforce_metric_limits:
                raise RouteQualityViolation(message)
            warnings.append(f"quality warning: {message}")
    metadata_incomplete = quality.metadata_coverage_percent < 95
    metadata_checks: list[tuple[bool, str]] = []
    if quality.major_road_percent is not None:
        metadata_checks.append(
            (
                quality.major_road_percent > limits.max_major_arterial_percent,
                f"major roads {quality.major_road_percent:.1f}% exceed "
                f"{limits.max_major_arterial_percent:.1f}%",
            )
        )
    else:
        warnings.append("major-road percentage unavailable")
    if quality.bike_friendly_percent is not None:
        metadata_checks.append(
            (
                quality.bike_friendly_percent < limits.minimum_bike_friendly_percent,
                f"bike-friendly roads {quality.bike_friendly_percent:.1f}% below "
                f"{limits.minimum_bike_friendly_percent:.1f}%",
            )
        )
    else:
        warnings.append("bike-friendly percentage unavailable")
    for failed, message in metadata_checks:
        if not failed:
            continue
        if not limits.enforce_metric_limits:
            warnings.append(f"quality warning: {message}")
        elif metadata_incomplete and limits.warning_only_when_metadata_incomplete:
            warnings.append(f"quality warning: {message} (metadata incomplete)")
        else:
            raise RouteQualityViolation(message)
    return warnings


def _aggregate_quality(stages: list[RouteStage]) -> GeometryQualityMetrics:
    distances = [stage.metrics.distance_meters for stage in stages]
    total = max(sum(distances), 1)
    qualities = [stage.quality for stage in stages]
    if any(quality is None for quality in qualities):
        raise ValueError("all stages must have quality metrics before aggregation")
    complete = [quality for quality in qualities if quality is not None]
    flattened = _flatten_points(stages)
    repeat = _repeated_edge_percent(
        flattened,
        [haversine_meters(first, second) for first, second in pairwise(flattened)],
    )
    direct = sum(quality.direct_distance_meters for quality in complete)
    return GeometryQualityMetrics(
        direct_distance_meters=direct,
        detour_ratio=total / max(direct, 1),
        net_progress_ratio=min(1.0, direct / total),
        repeated_edge_percent=repeat,
        loopback_distance_meters=max(
            (quality.loopback_distance_meters for quality in complete), default=0
        ),
        parallel_return_count=sum(quality.parallel_return_count for quality in complete),
        u_turn_count=sum(quality.u_turn_count for quality in complete),
        sharp_turn_count=sum(quality.sharp_turn_count for quality in complete),
        sharp_turn_density=sum(quality.sharp_turn_count for quality in complete)
        / max(total / 1000, 0.001),
        turn_density_per_mile=sum(
            quality.turn_density_per_mile * distance
            for quality, distance in zip(complete, distances, strict=True)
        )
        / total,
        turns_within_0_2_miles=sum(quality.turns_within_0_2_miles for quality in complete),
        turns_within_0_1_miles=sum(quality.turns_within_0_1_miles for quality in complete),
        short_diversion_count=sum(quality.short_diversion_count for quality in complete),
        low_value_short_diversion_count=sum(
            quality.low_value_short_diversion_count for quality in complete
        ),
        justified_short_diversion_count=sum(
            quality.justified_short_diversion_count for quality in complete
        ),
        zigzag_count=sum(quality.zigzag_count for quality in complete),
        corridor_continuity_score=_weighted_required(
            complete, distances, "corridor_continuity_score"
        ),
        navigation_simplicity_score=_weighted_required(
            complete, distances, "navigation_simplicity_score"
        ),
        rectangular_loop_count=sum(quality.rectangular_loop_count for quality in complete),
        artificial_detour_count=sum(quality.artificial_detour_count for quality in complete),
        metadata_coverage_percent=_weighted_required(
            complete, distances, "metadata_coverage_percent"
        ),
        road_quality_score=_weighted_optional(complete, distances, "road_quality_score"),
        bike_infrastructure_percent=_weighted_optional(
            complete, distances, "bike_infrastructure_percent"
        ),
        bike_friendly_percent=_weighted_optional(complete, distances, "bike_friendly_percent"),
        residential_percent=_weighted_optional(complete, distances, "residential_percent"),
        major_road_percent=_weighted_optional(complete, distances, "major_road_percent"),
        paved_percent=_weighted_optional(complete, distances, "paved_percent"),
        corridor_overlap_percent=_weighted_optional(
            complete, distances, "corridor_overlap_percent"
        ),
        selected_corridors=list(
            dict.fromkeys(
                corridor for quality in complete for corridor in quality.selected_corridors
            )
        ),
        disconnected=any(quality.disconnected for quality in complete),
        straight_line_fallback=any(quality.straight_line_fallback for quality in complete),
    )


def _short_diversion_issues(
    stage: RouteStage,
    template: RideTemplate,
    edge_distances: list[float],
    turn_indices: list[int],
    corridors: list[VerifiedCorridor],
) -> list[RouteIssue]:
    runs = _corridor_runs(stage)
    points = stage.geometry.points
    useful_limit = template.route_simplicity.minimum_useful_diversion.kilometers * 1000
    return_limit = template.route_simplicity.same_corridor_return_distance.kilometers * 1000
    turn_limit = template.route_simplicity.short_diversion_turn_limit
    issues: list[RouteIssue] = []
    last_end = -1
    for left_position, left in enumerate(runs[:-2]):
        if left.end_index <= last_end:
            continue
        for right in runs[left_position + 2 :]:
            if right.identity != left.identity:
                continue
            start = min(left.end_index, len(points) - 1)
            end = min(right.start_index, len(points) - 1)
            if end <= start:
                continue
            diversion_length = sum(edge_distances[start:end])
            if diversion_length <= 0 or diversion_length > min(useful_limit, return_limit):
                break
            added_turns = sum(start <= index <= end for index in turn_indices)
            if added_turns < turn_limit:
                break
            destination_exempt = _destination_access_exempt(
                points,
                start,
                end,
                template.destination_access.exemption_radius.kilometers * 1000,
            )
            facility_gained = _facility_gained(stage, start, end)
            verified_overlap = _section_corridor_overlap(
                points, edge_distances, start, end, corridors
            )
            explicit_bypass = _explicit_safety_bypass(stage, start, end)
            outer_stress = max(
                _edge_stress(stage, start - 1),
                _edge_stress(stage, end),
            )
            inner_stress = _average_road_stress(stage, edge_distances, start, end)
            stress_improvement = max(0.0, outer_stress - inner_stress)
            stress_label = (
                "high"
                if stress_improvement >= 2
                else "moderate"
                if stress_improvement >= 1
                else "minor"
                if stress_improvement > 0
                else "none"
            )
            meaningful_benefit = (
                facility_gained
                or verified_overlap >= 40
                or explicit_bypass is not None
                or stress_improvement >= 2
            )
            retained = destination_exempt or meaningful_benefit
            direct_estimate = haversine_meters(points[start], points[end])
            extra_distance = max(0.0, diversion_length - direct_estimate)
            kind = (
                "short_diversion_destination_access"
                if destination_exempt
                else "short_diversion_retained"
                if retained
                else "short_diversion_low_value"
            )
            decision = (
                "retained as necessary destination access"
                if destination_exempt
                else "retained because a meaningful cycling benefit was measured"
                if retained
                else "penalized because navigation cost exceeded the measured benefit"
            )
            benefits = _benefit_summary(
                facility_gained,
                verified_overlap,
                explicit_bypass,
                stress_label,
            )
            message = (
                f"{decision}: {diversion_length / 1609.344:.2f} mi leave-and-rejoin "
                f"section on {left.label}; {added_turns} significant turns; {benefits}"
            )
            issues.append(
                RouteIssue(
                    kind=kind,
                    start_index=start,
                    end_index=end,
                    message=message,
                    details={
                        "location": left.label,
                        "road_left": left.label,
                        "road_rejoined": right.label,
                        "rejoins_same_corridor": True,
                        "diversion_length_meters": round(diversion_length, 1),
                        "extra_distance_meters": round(extra_distance, 1),
                        "added_turns": added_turns,
                        "extra_crossings": None,
                        "main_road_distance_avoided_meters": round(direct_estimate, 1),
                        "traffic_stress_improvement": stress_label,
                        "protected_facility_gained": facility_gained,
                        "dangerous_intersection_bypassed": explicit_bypass,
                        "verified_corridor_overlap_percent": round(verified_overlap, 1),
                        "destination_access_exempt": destination_exempt,
                        "corridor_identity_reliability": left.reliability,
                        "decision": decision,
                    },
                )
            )
            last_end = end
            break
    return issues


def _corridor_runs(stage: RouteStage) -> list[_CorridorRun]:
    street_runs = _runs_from_spans(stage.path_details.get("street_name", []), "reported")
    if len(street_runs) >= 3:
        return street_runs
    road_runs = _runs_from_spans(stage.path_details.get("road_class", []), "inferred")
    return [
        run
        for run in road_runs
        if run.identity.removeprefix("road_class:") in _CORRIDOR_ROADS | _LOCAL_ROADS
    ]


def _runs_from_spans(spans: Sequence[PathDetailSpan], reliability: str) -> list[_CorridorRun]:
    runs: list[_CorridorRun] = []
    for span in sorted(spans, key=lambda item: (item.start_index, item.end_index)):
        raw_value = span.value.strip()
        if not raw_value or raw_value.casefold() == "missing":
            continue
        normalized = " ".join(raw_value.casefold().split())
        identity = normalized if reliability == "reported" else f"road_class:{normalized}"
        label = raw_value if reliability == "reported" else f"{raw_value} classified corridor"
        if runs and runs[-1].identity == identity and span.start_index <= runs[-1].end_index:
            previous = runs[-1]
            runs[-1] = _CorridorRun(
                identity=identity,
                label=label,
                start_index=previous.start_index,
                end_index=max(previous.end_index, span.end_index),
                reliability=reliability,
            )
        else:
            runs.append(
                _CorridorRun(
                    identity=identity,
                    label=label,
                    start_index=span.start_index,
                    end_index=span.end_index,
                    reliability=reliability,
                )
            )
    return runs


def _facility_gained(stage: RouteStage, start: int, end: int) -> bool:
    road_classes = stage.path_details.get("road_class", [])
    bike_networks = stage.path_details.get("bike_network", [])
    return any(
        span.start_index < end
        and span.end_index > start
        and span.value.casefold() in _BIKE_FACILITIES
        for span in road_classes
    ) or any(
        span.start_index < end
        and span.end_index > start
        and span.value.casefold() not in {"missing", "none", "no"}
        for span in bike_networks
    )


def _explicit_safety_bypass(stage: RouteStage, start: int, end: int) -> str | None:
    for detail_name in ("hazard_bypass", "safety_benefit"):
        for span in stage.path_details.get(detail_name, []):
            if span.start_index < end and span.end_index > start:
                value = span.value.strip()
                if value and value.casefold() != "missing":
                    return value
    return None


def _road_stress(value: str) -> float:
    return {
        "motorway": 5,
        "trunk": 5,
        "primary": 4,
        "secondary": 3,
        "tertiary": 2,
        "unclassified": 1.5,
        "residential": 1,
        "living_street": 0.5,
        "service": 1,
        "cycleway": 0,
        "path": 0,
    }.get(value.casefold(), 2.0)


def _average_road_stress(
    stage: RouteStage, edge_distances: list[float], start: int, end: int
) -> float:
    distances = [
        (
            _edge_stress(stage, index),
            edge_distances[index],
        )
        for index in range(start, min(end, len(edge_distances)))
    ]
    total = sum(distance for _, distance in distances)
    return 2.0 if total == 0 else sum(stress * distance for stress, distance in distances) / total


def _edge_stress(stage: RouteStage, index: int) -> float:
    road_class = _detail_value(stage.path_details.get("road_class", []), index)
    bike_network = _detail_value(stage.path_details.get("bike_network", []), index)
    facility_credit = 2.0 if bike_network not in {"missing", "none", "no"} else 0.0
    return max(0.0, _road_stress(road_class) - facility_credit)


def _section_corridor_overlap(
    points: list[Coordinate],
    edge_distances: list[float],
    start: int,
    end: int,
    corridors: list[VerifiedCorridor],
) -> float:
    total = sum(edge_distances[start:end])
    if total == 0 or not corridors:
        return 0.0
    matched = sum(
        edge_distances[index]
        for index in range(start, min(end, len(edge_distances)))
        if any(
            _near_corridor(_midpoint(points[index], points[index + 1]), corridor)
            for corridor in corridors
        )
    )
    return min(100.0, 100 * matched / total)


def _destination_access_exempt(
    points: list[Coordinate], start: int, end: int, radius_meters: float
) -> bool:
    near_start = (
        haversine_meters(points[start], points[0]) <= radius_meters
        and haversine_meters(points[end], points[0]) <= radius_meters
    )
    near_end = (
        haversine_meters(points[start], points[-1]) <= radius_meters
        and haversine_meters(points[end], points[-1]) <= radius_meters
    )
    return near_start or near_end


def _benefit_summary(facility: bool, overlap: float, bypass: str | None, stress_label: str) -> str:
    benefits: list[str] = []
    if facility:
        benefits.append("bicycle facility gained")
    if overlap >= 40:
        benefits.append(f"{overlap:.0f}% verified-corridor overlap")
    if bypass:
        benefits.append(f"reported bypass: {bypass}")
    benefits.append(f"traffic-stress improvement {stress_label}")
    return "; ".join(benefits)


def _zigzag_issues(
    stage: RouteStage,
    template: RideTemplate,
    turn_indices: list[int],
    cumulative: list[float],
    corridors: list[VerifiedCorridor],
) -> list[RouteIssue]:
    if len(turn_indices) < 3:
        return []
    maximum_gap = 0.2 * 1609.344
    clusters: list[list[int]] = []
    current = [turn_indices[0]]
    for index in turn_indices[1:]:
        if cumulative[index] - cumulative[current[-1]] <= maximum_gap:
            current.append(index)
        else:
            if len(current) >= 3:
                clusters.append(current)
            current = [index]
    if len(current) >= 3:
        clusters.append(current)

    issues: list[RouteIssue] = []
    last_end = -1
    edge_distances = [
        haversine_meters(first, second) for first, second in pairwise(stage.geometry.points)
    ]
    for cluster in clusters:
        start = max(0, cluster[0] - 1)
        end = min(len(stage.geometry.points) - 1, cluster[-1] + 1)
        if start <= last_end:
            continue
        if _destination_access_exempt(
            stage.geometry.points,
            start,
            end,
            template.destination_access.exemption_radius.kilometers * 1000,
        ):
            continue
        road_classes = [
            _detail_value(stage.path_details.get("road_class", []), index)
            for index in range(start, end)
        ]
        if not any(value in _LOCAL_ROADS for value in road_classes):
            continue
        if _facility_gained(stage, start, end):
            continue
        corridor_overlap = _section_corridor_overlap(
            stage.geometry.points, edge_distances, start, end, corridors
        )
        if corridor_overlap >= 40:
            continue
        length = cumulative[end] - cumulative[start]
        issues.append(
            RouteIssue(
                kind="neighborhood_zigzag",
                start_index=start,
                end_index=end,
                message=(
                    f"navigation-complexity penalty: {len(cluster)} turns clustered within "
                    f"{length / 1609.344:.2f} mi on local streets"
                ),
                details={
                    "length_meters": round(length, 1),
                    "turns": len(cluster),
                    "verified_corridor_overlap_percent": round(corridor_overlap, 1),
                    "decision": "penalized as a low-value neighborhood zigzag",
                },
            )
        )
        last_end = end
    return issues


def _significant_turn_indices(points: list[Coordinate], indices: list[int]) -> list[int]:
    return [
        middle
        for first, middle, last in zip(indices, indices[1:], indices[2:], strict=False)
        if _bearing_change(
            _bearing(points[first], points[middle]),
            _bearing(points[middle], points[last]),
        )
        >= 45
    ]


def _cumulative_distances(points: list[Coordinate]) -> list[float]:
    cumulative = [0.0]
    for first, second in pairwise(points):
        cumulative.append(cumulative[-1] + haversine_meters(first, second))
    return cumulative


def _close_turn_counts(turn_indices: list[int], cumulative: list[float]) -> tuple[int, int]:
    distances = [cumulative[second] - cumulative[first] for first, second in pairwise(turn_indices)]
    return (
        sum(distance < 0.2 * 1609.344 for distance in distances),
        sum(distance < 0.1 * 1609.344 for distance in distances),
    )


def _corridor_continuity_score(
    stage: RouteStage,
    template: RideTemplate,
    edge_distances: list[float],
    close_turns: int,
    low_value_diversions: int,
    zigzags: int,
) -> float:
    runs = _corridor_runs(stage)
    longest_corridor = max(
        (
            sum(edge_distances[run.start_index : min(run.end_index, len(edge_distances))])
            for run in runs
        ),
        default=0.0,
    )
    longest_bike = max(
        (
            sum(edge_distances[span.start_index : min(span.end_index, len(edge_distances))])
            for span in stage.path_details.get("road_class", [])
            if span.value in _BIKE_FACILITIES
        ),
        default=0.0,
    )
    flow = template.route_flow
    value = (
        65
        + longest_corridor / 1609.344 * flow.reward_same_corridor_per_mile
        + longest_bike / 1609.344 * flow.reward_continuous_bike_path
        + close_turns * flow.penalty_turns_within_0_2_miles
        + low_value_diversions * flow.penalty_same_road_rejoin
        + zigzags * flow.penalty_zigzag
    )
    return _clamp(value)


def _navigation_simplicity_score(
    template: RideTemplate,
    turn_indices: list[int],
    close_turns: int,
    diversion_issues: list[RouteIssue],
    zigzags: int,
) -> float:
    low_value = [issue for issue in diversion_issues if issue.kind == "short_diversion_low_value"]
    added_turns = sum(_integer_detail(issue, "added_turns") for issue in low_value)
    scoring = template.scoring
    penalty = (
        len(low_value)
        * abs(
            scoring.short_neighborhood_diversion
            + scoring.same_corridor_rejoin
            + scoring.navigation_complexity
        )
        + added_turns * abs(scoring.extra_turn)
        + close_turns * abs(template.route_flow.penalty_turns_within_0_2_miles)
        + zigzags * abs(template.route_flow.penalty_zigzag + scoring.navigation_complexity)
    )
    # A small baseline cost recognizes navigation load without optimizing for zero turns.
    penalty += max(0, len(turn_indices) - 12) * 0.25
    return _clamp(100 - penalty)


def _integer_detail(issue: RouteIssue, name: str) -> int:
    value = issue.details.get(name)
    return int(value) if isinstance(value, int | float) and not isinstance(value, bool) else 0


def _segment_scores(
    stage: RouteStage, template: RideTemplate, corridors: list[VerifiedCorridor]
) -> list[SegmentQuality]:
    boundaries = sorted(
        {
            boundary
            for spans in stage.path_details.values()
            for span in spans
            for boundary in (span.start_index, span.end_index)
        }
    )
    if len(boundaries) < 2:
        return []
    points = stage.geometry.points
    maximum = max(abs(value) for value in template.scoring.model_dump().values()) or 1
    segments: list[SegmentQuality] = []
    for start, end in pairwise(boundaries):
        if start >= len(points) - 1 or end <= start:
            continue
        end = min(end, len(points) - 1)
        values = {name: _detail_value(spans, start) for name, spans in stage.path_details.items()}
        classifications = _classifications(values)
        raw_score = sum(
            float(getattr(template.scoring, classification))
            for classification in classifications
            if hasattr(template.scoring, classification)
        )
        midpoint = points[(start + end) // 2]
        if any(
            corridor.type in {"scenic_road", "scenic_bikeway"}
            and _near_corridor(midpoint, corridor)
            for corridor in corridors
        ):
            classifications.append("scenic")
            raw_score += template.scoring.scenic
        score = _clamp(50 + 50 * raw_score / maximum)
        distance = sum(
            haversine_meters(points[index], points[index + 1]) for index in range(start, end)
        )
        segments.append(
            SegmentQuality(
                start_index=start,
                end_index=end,
                distance_meters=distance,
                score=score,
                classifications=[
                    *classifications,
                    *[f"{key}:{value}" for key, value in values.items()],
                ],
                reliability="reported",
            )
        )
    return segments


def _classifications(values: dict[str, str]) -> list[str]:
    road = values.get("road_class", "missing")
    surface = values.get("surface", "missing")
    network = values.get("bike_network", "missing")
    result: list[str] = []
    if road == "cycleway":
        result.append("cycleway")
    elif road == "path" and network != "missing":
        result.append("multi_use_path")
    elif road in {"residential", "living_street"}:
        result.append("residential")
    elif road == "tertiary":
        result.append("collector")
    elif road in {"primary", "secondary"}:
        result.append("major_arterial")
    elif road in {"motorway", "trunk"}:
        result.append("high_speed_arterial")
    else:
        result.append("ordinary")
    if network != "missing":
        result.append("bike_network")
    if surface in _PAVED:
        result.append("paved")
    elif surface in _UNPAVED:
        result.append("unpaved")
    return result


def _detail_distances(
    stage: RouteStage, name: str, edge_distances: list[float]
) -> dict[str, float]:
    totals: defaultdict[str, float] = defaultdict(float)
    spans = stage.path_details.get(name, [])
    for span in spans:
        end = min(span.end_index, len(edge_distances))
        totals[span.value] += sum(edge_distances[span.start_index : end])
    return dict(totals)


def _detail_value(spans: Sequence[PathDetailSpan], index: int) -> str:
    for raw in spans:
        start = raw.start_index
        end = raw.end_index
        if start <= index < end:
            return str(raw.value)
    return "missing"


def _illegal_road_issues(stage: RouteStage) -> list[RouteIssue]:
    return [
        RouteIssue(
            kind="illegal_or_forbidden_road",
            start_index=span.start_index,
            end_index=span.end_index,
            message=f"provider metadata reports bicycle-inappropriate road class: {span.value}",
            severity="reject",
        )
        for span in stage.path_details.get("road_class", [])
        if span.value in _ILLEGAL_ROADS
    ]


def _simplified_indices(points: list[Coordinate], minimum_step: float = 25) -> list[int]:
    selected = [0]
    for index in range(1, len(points) - 1):
        if haversine_meters(points[selected[-1]], points[index]) >= minimum_step:
            selected.append(index)
    if selected[-1] != len(points) - 1:
        selected.append(len(points) - 1)
    return selected


def _turn_counts(
    points: list[Coordinate], indices: list[int], *, endpoint_radius: float = 0
) -> tuple[int, int]:
    turns = [
        (
            _bearing_change(
                _bearing(points[first], points[middle]),
                _bearing(points[middle], points[last]),
            ),
            haversine_meters(points[first], points[last]),
            haversine_meters(points[middle], points[0]),
            haversine_meters(points[middle], points[-1]),
        )
        for first, middle, last in zip(indices, indices[1:], indices[2:], strict=False)
    ]
    return (
        sum(
            change >= 160
            and displacement <= 60
            and start_distance > endpoint_radius
            and end_distance > endpoint_radius
            for change, displacement, start_distance, end_distance in turns
        ),
        sum(change >= 70 for change, *_ in turns),
    )


def _loop_issues(points: list[Coordinate], indices: list[int]) -> tuple[list[RouteIssue], float]:
    cumulative = [0.0]
    for first, second in pairwise(points):
        cumulative.append(cumulative[-1] + haversine_meters(first, second))
    issues: list[RouteIssue] = []
    maximum_loopback = 0.0
    last_end = -1
    for position, end_index in enumerate(indices[3:], start=3):
        if end_index <= last_end:
            continue
        for start_index in indices[: position - 2]:
            if start_index <= last_end:
                continue
            traveled = cumulative[end_index] - cumulative[start_index]
            if traveled < 750 or haversine_meters(points[start_index], points[end_index]) > 120:
                continue
            inner = [index for index in indices if start_index <= index <= end_index]
            _, sharp = _turn_counts(points, inner)
            if sharp < 3:
                continue
            issues.append(
                RouteIssue(
                    kind="rectangular_loop",
                    start_index=start_index,
                    end_index=end_index,
                    message=(
                        f"loop returns within 120 m after {traveled / 1000:.1f} km "
                        f"and {sharp} sharp turns"
                    ),
                )
            )
            maximum_loopback = max(maximum_loopback, traveled)
            last_end = end_index
            break
    return issues, maximum_loopback


def _parallel_returns(points: list[Coordinate], indices: list[int]) -> tuple[int, list[RouteIssue]]:
    segments = [
        (
            first,
            second,
            _bearing(points[first], points[second]),
            haversine_meters(points[first], points[second]),
            _midpoint(points[first], points[second]),
        )
        for first, second in pairwise(indices)
    ]
    issues: list[RouteIssue] = []
    used: set[int] = set()
    for index, first in enumerate(segments):
        if first[3] < 80:
            continue
        for other_index in range(index + 3, len(segments)):
            second = segments[other_index]
            if second[3] < 80 or other_index in used:
                continue
            separation = haversine_meters(first[4], second[4])
            if 25 <= separation <= 250 and _opposite_bearings(first[2], second[2]):
                issues.append(
                    RouteIssue(
                        kind="parallel_return",
                        start_index=first[0],
                        end_index=second[1],
                        message=f"opposite parallel travel detected about {separation:.0f} m apart",
                    )
                )
                used.add(other_index)
                break
    merged: list[RouteIssue] = []
    for issue in sorted(issues, key=lambda item: (item.start_index, item.end_index)):
        if merged and issue.start_index <= merged[-1].end_index:
            previous = merged[-1]
            merged[-1] = previous.model_copy(
                update={
                    "end_index": max(previous.end_index, issue.end_index),
                    "message": "sustained opposite parallel travel detected",
                }
            )
        else:
            merged.append(issue)
    return len(merged), merged


def _repeated_edge_percent(points: list[Coordinate], distances: list[float]) -> float:
    seen: set[tuple[tuple[int, int], tuple[int, int]]] = set()
    repeated = 0.0
    total = sum(distances)
    for first, second, distance in zip(points[:-1], points[1:], distances, strict=True):
        first_key = (round(first.latitude * 100_000), round(first.longitude * 100_000))
        second_key = (round(second.latitude * 100_000), round(second.longitude * 100_000))
        key = (min(first_key, second_key), max(first_key, second_key))
        if key in seen:
            repeated += distance
        else:
            seen.add(key)
    return 0.0 if total == 0 else min(100.0, 100 * repeated / total)


def _corridor_overlap_percent(
    points: list[Coordinate], edge_distances: list[float], corridors: list[VerifiedCorridor]
) -> float | None:
    if not corridors:
        return None
    matched = 0.0
    total = sum(edge_distances)
    for first, second, distance in zip(points[:-1], points[1:], edge_distances, strict=True):
        midpoint = _midpoint(first, second)
        if any(_near_corridor(midpoint, corridor) for corridor in corridors):
            matched += distance
    return 0.0 if total == 0 else min(100.0, 100 * matched / total)


def _classify_loop_issues(
    issues: list[RouteIssue],
    points: list[Coordinate],
    edge_distances: list[float],
    corridors: list[VerifiedCorridor],
) -> tuple[list[RouteIssue], list[RouteIssue]]:
    artificial: list[RouteIssue] = []
    documented: list[RouteIssue] = []
    for issue in issues:
        total = sum(edge_distances[issue.start_index : issue.end_index])
        if total <= 1_200 and _is_endpoint_access(issue, points):
            documented.append(
                issue.model_copy(
                    update={
                        "kind": "endpoint_access_loop",
                        "message": (
                            f"{total / 1000:.1f} km loop is within 300 m of a stage endpoint "
                            "and treated as routed access, not distance shaping"
                        ),
                    }
                )
            )
            continue
        matched = sum(
            edge_distances[index]
            for index in range(issue.start_index, min(issue.end_index, len(edge_distances)))
            if any(
                _near_corridor(_midpoint(points[index], points[index + 1]), corridor)
                for corridor in corridors
            )
        )
        overlap = 0.0 if total == 0 else 100 * matched / total
        if corridors and overlap >= 40:
            names = ", ".join(corridor.name for corridor in corridors)
            documented.append(
                issue.model_copy(
                    update={
                        "kind": "documented_corridor_loop",
                        "message": (
                            f"indirect section retained: {overlap:.0f}% overlaps verified "
                            f"corridor {names}"
                        ),
                    }
                )
            )
        else:
            artificial.append(issue)
    return artificial, documented


def _classify_endpoint_access_issues(
    issues: list[RouteIssue], points: list[Coordinate]
) -> tuple[list[RouteIssue], list[RouteIssue]]:
    artificial: list[RouteIssue] = []
    access: list[RouteIssue] = []
    for issue in issues:
        if _is_endpoint_access(issue, points) and haversine_meters(points[0], points[-1]) >= 500:
            access.append(
                issue.model_copy(
                    update={
                        "kind": "endpoint_access_return",
                        "message": (
                            "parallel movement is within 300 m of a stage endpoint and treated "
                            "as routed access"
                        ),
                    }
                )
            )
        else:
            artificial.append(issue)
    return artificial, access


def _is_endpoint_access(issue: RouteIssue, points: list[Coordinate]) -> bool:
    return (
        haversine_meters(points[issue.start_index], points[0]) <= 300
        or haversine_meters(points[issue.end_index], points[-1]) <= 300
    )


def _near_corridor(point: Coordinate, corridor: VerifiedCorridor, threshold: float = 125) -> bool:
    return any(
        _point_to_segment_meters(point, first, second) <= threshold
        for line in corridor.lines
        for first, second in pairwise(line)
    )


def _point_to_segment_meters(point: Coordinate, first: Coordinate, second: Coordinate) -> float:
    scale = cos(radians(point.latitude))
    ax = (first.longitude - point.longitude) * scale
    ay = first.latitude - point.latitude
    bx = (second.longitude - point.longitude) * scale
    by = second.latitude - point.latitude
    dx, dy = bx - ax, by - ay
    denominator = dx * dx + dy * dy
    factor = 0.0 if denominator == 0 else min(1.0, max(0.0, -(ax * dx + ay * dy) / denominator))
    return hypot(ax + factor * dx, ay + factor * dy) * 111_000


def _weighted_segment_score(segments: list[SegmentQuality]) -> float | None:
    total = sum(segment.distance_meters for segment in segments)
    if total == 0:
        return None
    return sum(segment.score * segment.distance_meters for segment in segments) / total


def _flatten_points(stages: list[RouteStage]) -> list[Coordinate]:
    points: list[Coordinate] = []
    for stage in stages:
        stage_points = stage.geometry.points
        points.extend(stage_points if not points else stage_points[1:])
    return points


def _weighted_required(
    qualities: list[GeometryQualityMetrics], distances: list[float], field: str
) -> float:
    total = max(sum(distances), 1)
    return _clamp(
        sum(
            float(getattr(quality, field)) * distance
            for quality, distance in zip(qualities, distances, strict=True)
        )
        / total
    )


def _weighted_optional(
    qualities: list[GeometryQualityMetrics], distances: list[float], field: str
) -> float | None:
    available = [
        (float(value), distance)
        for quality, distance in zip(qualities, distances, strict=True)
        if (value := getattr(quality, field)) is not None
    ]
    total = sum(distance for _, distance in available)
    if total == 0:
        return None
    return _clamp(sum(value * distance for value, distance in available) / total)


def _percent_or_none(numerator: float, denominator: float, known: float) -> float | None:
    return None if known == 0 else min(100.0, 100 * numerator / max(denominator, 1))


def _bearing(first: Coordinate, second: Coordinate) -> float:
    lat1, lat2 = radians(first.latitude), radians(second.latitude)
    delta = radians(second.longitude - first.longitude)
    y = sin(delta) * cos(lat2)
    x = cos(lat1) * sin(lat2) - sin(lat1) * cos(lat2) * cos(delta)
    return (degrees(atan2(y, x)) + 360) % 360


def _bearing_change(first: float, second: float) -> float:
    return abs((second - first + 180) % 360 - 180)


def _opposite_bearings(first: float, second: float) -> bool:
    return abs(_bearing_change(first, second) - 180) <= 25


def _midpoint(first: Coordinate, second: Coordinate) -> Coordinate:
    return Coordinate(
        latitude=(first.latitude + second.latitude) / 2,
        longitude=(first.longitude + second.longitude) / 2,
    )


def _clamp(value: float) -> float:
    return min(100.0, max(0.0, value))
