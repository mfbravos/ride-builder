from itertools import pairwise

import pytest

from ridebuilder.candidates.diversified import _extension_is_safe
from ridebuilder.corridors import (
    VerifiedCorridor,
    select_full_corridor_waypoints,
    select_targeted_corridor_extension,
)
from ridebuilder.models import (
    Coordinate,
    GeometryQualityMetrics,
    PathDetailSpan,
    RideTemplate,
    RouteCandidate,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.optimization import haversine_meters
from ridebuilder.quality import RouteQualityViolation, analyze_candidate, analyze_stage
from ridebuilder.scoring import CompositeRouteScorer
from ridebuilder.scoring.default import RouteCoherenceStrategy


def _coordinate(latitude: float, longitude: float) -> Coordinate:
    return Coordinate(latitude=latitude, longitude=longitude)


def _template() -> RideTemplate:
    return RideTemplate.model_validate(
        {
            "name": "Quality fixture",
            "start": "start",
            "loop": False,
            "target_distance": "10 km",
            "theme": "quality",
            "stops": ["finish"],
            "constraints": {"maximum_climbing_meters": 1000},
            "quality_limits": {
                "max_repeated_road_percent": 100,
                "max_u_turns": 100,
                "max_rectangular_loops": 100,
                "max_major_arterial_percent": 100,
                "minimum_bike_friendly_percent": 0,
            },
        }
    )


def _stage(
    points: list[Coordinate],
    *,
    road_class: str = "residential",
    surface: str = "asphalt",
    bike_network: str = "missing",
) -> RouteStage:
    distance = sum(haversine_meters(first, second) for first, second in pairwise(points))
    end = len(points) - 1
    return RouteStage(
        from_poi_id="start",
        to_poi_id="finish",
        geometry=RouteGeometry(points=points),
        metrics=RouteMetrics(distance_meters=distance, elevation_gain_meters=10),
        path_details={
            "road_class": [PathDetailSpan(start_index=0, end_index=end, value=road_class)],
            "surface": [PathDetailSpan(start_index=0, end_index=end, value=surface)],
            "bike_network": [PathDetailSpan(start_index=0, end_index=end, value=bike_network)],
        },
    )


def _flow_stage(
    points: list[Coordinate],
    *,
    streets: list[tuple[int, int, str]],
    road_classes: list[tuple[int, int, str]],
    bike_networks: list[tuple[int, int, str]] | None = None,
    hazard_bypass: str | None = None,
) -> RouteStage:
    distance = sum(haversine_meters(first, second) for first, second in pairwise(points))
    details = {
        "street_name": [
            PathDetailSpan(start_index=start, end_index=end, value=value)
            for start, end, value in streets
        ],
        "road_class": [
            PathDetailSpan(start_index=start, end_index=end, value=value)
            for start, end, value in road_classes
        ],
        "surface": [PathDetailSpan(start_index=0, end_index=len(points) - 1, value="asphalt")],
        "bike_network": [
            PathDetailSpan(start_index=start, end_index=end, value=value)
            for start, end, value in (bike_networks or [(0, len(points) - 1, "missing")])
        ],
    }
    if hazard_bypass is not None:
        details["hazard_bypass"] = [
            PathDetailSpan(start_index=1, end_index=len(points) - 2, value=hazard_bypass)
        ]
    return RouteStage(
        from_poi_id="start",
        to_poi_id="finish",
        geometry=RouteGeometry(points=points),
        metrics=RouteMetrics(distance_meters=distance, elevation_gain_meters=10),
        path_details=details,
    )


def _short_detour_points() -> list[Coordinate]:
    return [
        _coordinate(35, -119.010),
        _coordinate(35, -119.004),
        _coordinate(35.001, -119.004),
        _coordinate(35.001, -119.002),
        _coordinate(35, -119.002),
        _coordinate(35, -118.996),
    ]


def _short_detour_stage(
    *, road_class: str = "residential", bike_network: str = "missing", hazard: str | None = None
) -> RouteStage:
    return _flow_stage(
        _short_detour_points(),
        streets=[
            (0, 1, "Coffee Road"),
            (1, 2, "First Street"),
            (2, 3, "Oak Avenue"),
            (3, 4, "Second Street"),
            (4, 5, "Coffee Road"),
        ],
        road_classes=[(0, 1, "primary"), (1, 4, road_class), (4, 5, "primary")],
        bike_networks=[
            (0, 1, "regional"),
            (1, 4, bike_network),
            (4, 5, "regional"),
        ],
        hazard_bypass=hazard,
    )


def _analyzed_candidate(stage: RouteStage, candidate_id: str) -> RouteCandidate:
    return analyze_candidate(
        RouteCandidate(
            id=candidate_id,
            provider="fixture",
            stages=[stage],
            metrics=stage.metrics,
        ),
        _template(),
        enforce=False,
    )


@pytest.fixture
def clean_bike_path() -> RouteStage:
    return _stage(
        [_coordinate(35, -119), _coordinate(35, -118.995), _coordinate(35.005, -118.99)],
        road_class="cycleway",
        bike_network="local",
    )


@pytest.fixture
def rectangular_neighborhood_loop() -> RouteStage:
    return _stage(
        [
            _coordinate(35, -119),
            _coordinate(35, -118.995),
            _coordinate(35.005, -118.995),
            _coordinate(35.005, -119),
            _coordinate(35, -119),
            _coordinate(35.01, -119),
        ]
    )


@pytest.fixture
def out_and_back() -> RouteStage:
    return _stage(
        [
            _coordinate(35, -119),
            _coordinate(35, -118.99),
            _coordinate(35, -119),
            _coordinate(35.01, -119),
        ]
    )


@pytest.fixture
def parallel_road_return() -> RouteStage:
    return _stage(
        [
            _coordinate(35, -119),
            _coordinate(35, -118.995),
            _coordinate(35.0005, -118.995),
            _coordinate(35.001, -118.995),
            _coordinate(35.001, -119),
        ]
    )


def test_segment_scoring_uses_reported_metadata(clean_bike_path: RouteStage) -> None:
    result = analyze_stage(clean_bike_path, _template())

    assert result.quality is not None
    assert result.quality.road_quality_score == pytest.approx(100)
    assert result.quality.bike_infrastructure_percent == pytest.approx(100)
    assert result.quality.paved_percent == pytest.approx(100)
    assert all(segment.reliability == "reported" for segment in result.segment_scores)


def test_rectangular_loop_and_detour_ratio_are_detected(
    rectangular_neighborhood_loop: RouteStage,
) -> None:
    result = analyze_stage(rectangular_neighborhood_loop, _template())

    assert result.quality is not None
    assert result.quality.rectangular_loop_count >= 1
    assert result.quality.detour_ratio > 1
    assert any(issue.kind == "rectangular_loop" for issue in result.issues)


def test_repeated_edges_and_u_turn_are_detected(out_and_back: RouteStage) -> None:
    result = analyze_stage(out_and_back, _template())

    assert result.quality is not None
    assert result.quality.repeated_edge_percent > 0
    assert result.quality.u_turn_count >= 1


def test_parallel_return_is_detected(parallel_road_return: RouteStage) -> None:
    result = analyze_stage(parallel_road_return, _template())

    assert result.quality is not None
    assert result.quality.parallel_return_count >= 1
    assert any(issue.kind == "parallel_return" for issue in result.issues)


def test_short_neighborhood_detour_loses_to_continuous_bike_lane_corridor() -> None:
    detour = _analyzed_candidate(_short_detour_stage(), "detour")
    straight_points = [
        _coordinate(35, -119.010),
        _coordinate(35, -119.004),
        _coordinate(35, -118.996),
    ]
    main_road = _analyzed_candidate(
        _flow_stage(
            straight_points,
            streets=[(0, 2, "Coffee Road")],
            road_classes=[(0, 2, "primary")],
            bike_networks=[(0, 2, "regional")],
        ),
        "main-road",
    )

    assert detour.quality is not None and main_road.quality is not None
    assert detour.quality.low_value_short_diversion_count == 1
    assert (
        detour.quality.navigation_simplicity_score < main_road.quality.navigation_simplicity_score
    )
    scorer = CompositeRouteScorer()
    assert scorer.score(main_road, _template()).overall > scorer.score(detour, _template()).overall


def test_short_diversion_that_avoids_freeway_interchange_is_retained() -> None:
    result = analyze_stage(_short_detour_stage(hazard="six-lane freeway interchange"), _template())

    assert result.quality is not None
    assert result.quality.justified_short_diversion_count == 1
    issue = next(issue for issue in result.issues if issue.kind == "short_diversion_retained")
    assert issue.details["dangerous_intersection_bypassed"] == "six-lane freeway interchange"


def test_short_connection_to_bicycle_trail_is_retained() -> None:
    result = analyze_stage(
        _short_detour_stage(road_class="cycleway", bike_network="regional"), _template()
    )

    assert result.quality is not None
    assert result.quality.justified_short_diversion_count == 1
    issue = next(issue for issue in result.issues if issue.kind == "short_diversion_retained")
    assert issue.details["protected_facility_gained"] is True


def test_short_destination_access_segment_is_exempt() -> None:
    points = [
        _coordinate(35, -119.000),
        _coordinate(35, -118.9995),
        _coordinate(35.0005, -118.9995),
        _coordinate(35.0005, -118.9985),
        _coordinate(35, -118.9985),
        _coordinate(35, -118.990),
    ]
    stage = _flow_stage(
        points,
        streets=[
            (0, 1, "Coffee Road"),
            (1, 2, "Access One"),
            (2, 3, "Access Two"),
            (3, 4, "Access Three"),
            (4, 5, "Coffee Road"),
        ],
        road_classes=[(0, 1, "primary"), (1, 4, "residential"), (4, 5, "primary")],
        bike_networks=[(0, 1, "regional"), (1, 4, "missing"), (4, 5, "regional")],
    )

    result = analyze_stage(stage, _template())

    assert result.quality is not None
    assert result.quality.low_value_short_diversion_count == 0
    assert any(issue.kind == "short_diversion_destination_access" for issue in result.issues)


def test_one_mile_quiet_road_alternative_is_not_classified_as_short() -> None:
    points = [
        _coordinate(35, -119.020),
        _coordinate(35, -119.010),
        _coordinate(35.004, -119.010),
        _coordinate(35.004, -119.005),
        _coordinate(35, -119.005),
        _coordinate(35, -119.000),
    ]
    stage = _flow_stage(
        points,
        streets=[
            (0, 1, "Coffee Road"),
            (1, 2, "Quiet One"),
            (2, 3, "Quiet Two"),
            (3, 4, "Quiet Three"),
            (4, 5, "Coffee Road"),
        ],
        road_classes=[(0, 1, "primary"), (1, 4, "residential"), (4, 5, "primary")],
    )

    result = analyze_stage(stage, _template())

    assert result.quality is not None
    assert result.quality.short_diversion_count == 0


def test_parallel_neighborhood_zigzag_receives_strong_penalty() -> None:
    points = _short_detour_points()
    stage = _flow_stage(
        points,
        streets=[
            (0, 1, "Entry"),
            (1, 2, "First"),
            (2, 3, "Second"),
            (3, 4, "Third"),
            (4, 5, "Exit"),
        ],
        road_classes=[(0, 5, "residential")],
    )

    result = analyze_stage(stage, _template())

    assert result.quality is not None
    assert result.quality.zigzag_count >= 1
    assert result.quality.navigation_simplicity_score < 90
    assert any(issue.kind == "neighborhood_zigzag" for issue in result.issues)


def test_continuous_bike_lane_receives_corridor_continuity_bonus() -> None:
    points = [
        _coordinate(35, -119.01),
        _coordinate(35, -119.005),
        _coordinate(35, -119.0),
    ]
    with_lane = analyze_stage(
        _flow_stage(
            points,
            streets=[(0, 2, "Coffee Road")],
            road_classes=[(0, 2, "primary")],
            bike_networks=[(0, 2, "regional")],
        ),
        _template(),
    )
    fragmented = analyze_stage(_short_detour_stage(), _template())

    assert with_lane.quality is not None and fragmented.quality is not None
    assert (
        with_lane.quality.corridor_continuity_score > fragmented.quality.corridor_continuity_score
    )


def test_verified_scenic_corridor_bonus_improves_segment_score() -> None:
    stage = _stage([_coordinate(35, -119), _coordinate(35, -118.995), _coordinate(35, -118.99)])
    corridor = VerifiedCorridor(
        id="scenic",
        name="Verified scenic road",
        type="scenic_road",
        bonus=8,
        source="fixture",
        lines=(tuple(stage.geometry.points),),
    )

    ordinary = analyze_stage(stage, _template())
    scenic = analyze_stage(stage, _template(), [corridor])

    assert ordinary.quality is not None and scenic.quality is not None
    assert scenic.quality.road_quality_score > ordinary.quality.road_quality_score
    assert scenic.quality.corridor_overlap_percent == pytest.approx(100)


def test_verified_corridor_loop_is_documented_not_counted_as_artificial(
    rectangular_neighborhood_loop: RouteStage,
) -> None:
    corridor = VerifiedCorridor(
        id="documented-loop",
        name="Documented loop",
        type="bike_lane",
        bonus=8,
        source="fixture",
        lines=(tuple(rectangular_neighborhood_loop.geometry.points),),
    )

    result = analyze_stage(rectangular_neighborhood_loop, _template(), [corridor])

    assert result.quality is not None
    assert result.quality.rectangular_loop_count == 0
    assert any(issue.kind == "documented_corridor_loop" for issue in result.issues)


def test_short_endpoint_access_loop_is_not_an_artificial_detour() -> None:
    stage = _stage(
        [
            _coordinate(35, -119),
            _coordinate(35, -118.9975),
            _coordinate(35.0025, -118.9975),
            _coordinate(35.0025, -119),
            _coordinate(35, -119),
            _coordinate(35.01, -119),
        ]
    )

    result = analyze_stage(stage, _template())

    assert result.quality is not None
    assert result.quality.rectangular_loop_count == 0
    assert any(issue.kind == "endpoint_access_loop" for issue in result.issues)


def test_full_multiline_corridor_preserves_ordered_section_anchors() -> None:
    first = (
        _coordinate(35, -119),
        _coordinate(35, -118.99),
    )
    second = (
        _coordinate(35.01, -118.98),
        _coordinate(35.01, -118.97),
    )
    corridor = VerifiedCorridor(
        id="sequence",
        name="Sequence",
        type="bike_lane",
        bonus=8,
        source="fixture",
        lines=(first, second),
    )

    choice = select_full_corridor_waypoints(
        corridor,
        _coordinate(35, -119.001),
        _coordinate(35.01, -118.969),
        maximum_points=4,
        maximum_detour_ratio=3,
    )

    assert choice is not None
    points, _ = choice
    assert points == [*first, *second]


def test_full_corridor_sampling_keeps_interior_shape_points() -> None:
    line = tuple(_coordinate(35, -119 + index * 0.002) for index in range(9))
    corridor = VerifiedCorridor(
        id="long-line",
        name="Long line",
        type="bike_path",
        bonus=8,
        source="fixture",
        lines=(line,),
    )

    choice = select_full_corridor_waypoints(
        corridor,
        _coordinate(35, -119.001),
        _coordinate(35, -118.983),
        maximum_points=4,
        maximum_detour_ratio=2,
    )

    assert choice is not None
    points, _ = choice
    assert len(points) == 4
    assert points[0] == line[0] and points[-1] == line[-1]
    assert points[1] in line[1:-1] and points[2] in line[1:-1]


def test_targeted_corridor_extension_selects_contiguous_extra_mileage() -> None:
    line = tuple(_coordinate(35, -119 + index * 0.002) for index in range(12))
    corridor = VerifiedCorridor(
        id="target-line",
        name="Target line",
        type="bike_path",
        bonus=8,
        source="fixture",
        lines=(line,),
    )
    start = line[3]
    end = line[7]
    direct = haversine_meters(start, end)

    choice = select_targeted_corridor_extension(
        corridor,
        start,
        end,
        target_stage_distance_meters=direct + 500,
        maximum_points=4,
        maximum_detour_ratio=3,
    )

    assert choice is not None
    points, _, estimated = choice
    assert len(points) >= 2
    assert estimated > direct + 300
    indices = [line.index(point) for point in points]
    assert indices == sorted(indices)


def test_distance_extension_gate_rejects_new_short_diversion() -> None:
    source_points = [
        _coordinate(35, -119.010),
        _coordinate(35, -119.004),
        _coordinate(35, -118.996),
    ]
    source = _analyzed_candidate(
        _flow_stage(
            source_points,
            streets=[(0, 2, "Coffee Road")],
            road_classes=[(0, 2, "primary")],
            bike_networks=[(0, 2, "regional")],
        ),
        "source",
    )
    extension = _analyzed_candidate(_short_detour_stage(), "extension")
    extension = extension.model_copy(
        update={
            "metrics": extension.metrics.model_copy(
                update={"distance_meters": source.metrics.distance_meters + 1000}
            )
        }
    )

    assert _extension_is_safe(extension, source, _template()) is False


def test_route_scoring_prefers_quality_over_exact_distance() -> None:
    stage = _stage(
        [_coordinate(35, -119), _coordinate(35.05, -118.95), _coordinate(35.09, -118.91)]
    )
    common = {
        "direct_distance_meters": 9000,
        "loopback_distance_meters": 0,
        "sharp_turn_count": 1,
        "sharp_turn_density": 0.1,
        "selected_corridors": [],
        "metadata_coverage_percent": 100,
        "residential_percent": 70,
        "major_road_percent": 5,
        "paved_percent": 100,
        "corridor_overlap_percent": 0,
        "disconnected": False,
        "straight_line_fallback": False,
    }
    high_quality = GeometryQualityMetrics(
        **common,
        detour_ratio=1.1,
        net_progress_ratio=0.9,
        repeated_edge_percent=0,
        parallel_return_count=0,
        u_turn_count=0,
        rectangular_loop_count=0,
        artificial_detour_count=0,
        road_quality_score=90,
        bike_infrastructure_percent=80,
        bike_friendly_percent=90,
    )
    low_quality = GeometryQualityMetrics(
        **common,
        detour_ratio=2,
        net_progress_ratio=0.5,
        repeated_edge_percent=20,
        parallel_return_count=3,
        u_turn_count=2,
        rectangular_loop_count=3,
        artificial_detour_count=6,
        road_quality_score=30,
        bike_infrastructure_percent=10,
        bike_friendly_percent=30,
    )
    scenic = RouteCandidate(
        id="scenic",
        provider="fixture",
        stages=[stage],
        metrics=RouteMetrics(distance_meters=9000, elevation_gain_meters=10),
        quality=high_quality,
    )
    exact = RouteCandidate(
        id="exact-low-quality",
        provider="fixture",
        stages=[stage],
        metrics=RouteMetrics(distance_meters=10_000, elevation_gain_meters=10),
        quality=low_quality,
    )

    scorer = CompositeRouteScorer()
    assert scorer.score(scenic, _template()).overall > scorer.score(exact, _template()).overall


def test_route_coherence_credits_verified_corridor_progress() -> None:
    stage = _stage(
        [_coordinate(35, -119), _coordinate(35.05, -118.95), _coordinate(35.09, -118.91)]
    )
    base_quality = GeometryQualityMetrics(
        direct_distance_meters=5000,
        detour_ratio=2,
        net_progress_ratio=0.5,
        repeated_edge_percent=0,
        loopback_distance_meters=0,
        parallel_return_count=0,
        u_turn_count=0,
        sharp_turn_count=0,
        sharp_turn_density=0,
        rectangular_loop_count=0,
        artificial_detour_count=0,
        metadata_coverage_percent=100,
        selected_corridors=[],
        disconnected=False,
        straight_line_fallback=False,
    )
    direct = RouteCandidate(
        id="direct",
        provider="fixture",
        stages=[stage],
        metrics=stage.metrics,
        quality=base_quality,
    )
    corridor = direct.model_copy(
        update={
            "quality": base_quality.model_copy(
                update={"corridor_overlap_percent": 60, "selected_corridors": ["verified"]}
            )
        }
    )

    strategy = RouteCoherenceStrategy()
    direct_score = strategy.evaluate(direct, _template())
    corridor_score = strategy.evaluate(corridor, _template())

    assert direct_score is not None and corridor_score is not None
    assert corridor_score.value > direct_score.value


def test_disconnected_and_straight_line_fallbacks_are_rejected() -> None:
    straight = _stage([_coordinate(35, -119), _coordinate(35.01, -119)])
    disconnected = _stage(
        [
            _coordinate(35, -119),
            _coordinate(36, -119),
            _coordinate(36.001, -119),
        ]
    )

    for stage in (straight, disconnected):
        candidate = RouteCandidate(
            id="invalid",
            provider="fixture",
            stages=[stage],
            metrics=stage.metrics,
        )
        with pytest.raises(RouteQualityViolation):
            analyze_candidate(candidate, _template())
