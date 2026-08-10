from pathlib import Path

import pytest

from ridebuilder.maps import FoliumMapGenerator, MapRenderError
from ridebuilder.maps.folium_map import _stop_numbers
from ridebuilder.models import (
    POI,
    Coordinate,
    GeometryQualityMetrics,
    RideTemplate,
    RouteCandidate,
    RouteGeometry,
    RouteIssue,
    RouteMetrics,
    RouteStage,
    RouteWaypoint,
)
from ridebuilder.reporting import (
    BaselineComparisonReportGenerator,
    MarkdownReportGenerator,
    RouteDecisionReportGenerator,
)


def _template() -> RideTemplate:
    return RideTemplate.model_validate(
        {
            "name": "Coffee comparison",
            "start": "home",
            "target_distance": "20 km",
            "theme": "coffee",
            "stops": ["coffee"],
        }
    )


def _candidate(candidate_id: str, score: float, distance: float) -> RouteCandidate:
    outbound = RouteStage(
        from_poi_id="home",
        to_poi_id="coffee",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=45.5, longitude=-122.7),
                Coordinate(latitude=45.6, longitude=-122.6),
            ]
        ),
        metrics=RouteMetrics(distance_meters=distance / 2),
    )
    inbound = RouteStage(
        from_poi_id="coffee",
        to_poi_id="home",
        geometry=RouteGeometry(points=list(reversed(outbound.geometry.points))),
        metrics=RouteMetrics(distance_meters=distance / 2),
    )
    return RouteCandidate(
        id=candidate_id,
        provider="fake",
        stages=[outbound, inbound],
        metrics=RouteMetrics(
            distance_meters=distance,
            elevation_gain_meters=250,
            estimated_duration_seconds=3600,
        ),
        score=score,
        notes=["best|route"],
    )


def _flow_candidate() -> RouteCandidate:
    candidate = _candidate("flow", 92, 20_000)
    quality = GeometryQualityMetrics(
        direct_distance_meters=18_000,
        detour_ratio=1.1,
        net_progress_ratio=0.9,
        repeated_edge_percent=1,
        loopback_distance_meters=0,
        parallel_return_count=0,
        u_turn_count=0,
        sharp_turn_count=3,
        sharp_turn_density=0.3,
        turn_density_per_mile=2.4,
        turns_within_0_2_miles=1,
        short_diversion_count=1,
        low_value_short_diversion_count=1,
        corridor_continuity_score=82,
        navigation_simplicity_score=76,
        rectangular_loop_count=0,
        artificial_detour_count=1,
        metadata_coverage_percent=100,
    )
    issue = RouteIssue(
        kind="short_diversion_low_value",
        start_index=0,
        end_index=1,
        message="short leave-and-rejoin section",
        details={
            "location": "Coffee Road",
            "road_left": "Coffee Road",
            "road_rejoined": "Coffee Road",
            "diversion_length_meters": 500,
            "main_road_distance_avoided_meters": 350,
            "added_turns": 3,
            "extra_crossings": None,
            "protected_facility_gained": False,
            "traffic_stress_improvement": "minor",
            "corridor_identity_reliability": "reported",
            "decision": "penalized because navigation cost exceeded the measured benefit",
        },
    )
    stages = [
        stage.model_copy(update={"quality": quality, "issues": [issue] if index == 0 else []})
        for index, stage in enumerate(candidate.stages)
    ]
    return candidate.model_copy(update={"stages": stages, "quality": quality})


def test_markdown_report_preserves_authoritative_candidate_rank_and_formats_details() -> None:
    lower = _candidate("lower", 70, 22_000)
    higher = _candidate("higher", 90, 20_000)

    report = MarkdownReportGenerator().render(_template(), [lower, higher])

    assert report.index("`lower`") < report.index("`higher`")
    assert "| 1 | `lower` | provider-default | 70.0 | 22.0 km" in report
    assert "best\\|route" in report
    assert "`home` → `coffee` → `home`" in report


def test_decision_report_uses_authoritative_range_aware_winner() -> None:
    in_range = _candidate("in-range", 70, 20_000).model_copy(update={"strategy": "balanced"})
    out_of_range = _candidate("high-score", 95, 30_000).model_copy(update={"strategy": "direct"})

    report = RouteDecisionReportGenerator().render(_template(), [in_range, out_of_range], [])

    assert "Selected **balanced** with score **70.0**" in report


def test_folium_map_writes_toggleable_candidate_layers_and_safe_markers(tmp_path: Path) -> None:
    candidates = [_candidate("higher", 90, 20_000), _candidate("lower", 70, 22_000)]
    pois = [
        POI(
            id="home",
            name="Home",
            category="start",
            latitude=45.5,
            longitude=-122.7,
        ),
        POI(
            id="coffee",
            name="<script>alert(1)</script>",
            category="coffee",
        ),
    ]
    destination = tmp_path / "maps" / "candidates.html"

    result = FoliumMapGenerator().render(_template(), candidates, pois, destination)

    assert result == destination
    rendered = destination.read_text(encoding="utf-8")
    assert "leaflet" in rendered.lower()
    assert "Recommended" in rendered and "Alternative 2" in rendered
    assert "higher" in rendered
    assert "Adventure stops" in rendered
    assert "layer_control" in rendered
    assert "<script>alert(1)</script>" not in rendered


def test_candidate_specific_map_does_not_claim_every_route_is_recommended(tmp_path: Path) -> None:
    candidate = _candidate("alternative", 70, 22_000).model_copy(update={"strategy": "scenic"})
    destination = tmp_path / "alternative.html"

    FoliumMapGenerator().render(
        _template(),
        [candidate],
        [],
        destination,
        comparison=False,
    )

    rendered = destination.read_text(encoding="utf-8")
    assert "Recommended" not in rendered
    assert r"Route \u00b7 Scenic" in rendered
    assert "Route: major-road segments" in rendered


def test_stop_numbers_follow_candidate_waypoint_order_not_template_order() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Optimized",
            "start": "home",
            "target_distance": "20 km",
            "theme": "coffee",
            "stops": ["a", "b"],
        }
    )
    candidate = _candidate("optimized", 80, 20_000).model_copy(
        update={
            "waypoints": [
                RouteWaypoint(
                    poi_id="home",
                    name="Home",
                    coordinate=Coordinate(latitude=45.5, longitude=-122.7),
                    kind="start",
                    sequence=0,
                ),
                RouteWaypoint(
                    poi_id="b",
                    name="B",
                    coordinate=Coordinate(latitude=45.55, longitude=-122.65),
                    kind="stop",
                    sequence=1,
                ),
                RouteWaypoint(
                    poi_id="a",
                    name="A",
                    coordinate=Coordinate(latitude=45.58, longitude=-122.62),
                    kind="stop",
                    sequence=2,
                ),
            ]
        }
    )

    assert _stop_numbers(template, candidate) == {"b": 1, "a": 2}


def test_flow_decisions_are_visible_in_report_and_map(tmp_path: Path) -> None:
    candidate = _flow_candidate()
    pois = [
        POI(id="home", name="Home", category="start", latitude=45.5, longitude=-122.7),
        POI(id="coffee", name="Coffee", category="coffee"),
    ]

    report = RouteDecisionReportGenerator().render(_template(), [candidate], pois)
    assert "Corridor continuity: 82.0/100" in report
    assert "Navigation simplicity: 76.0/100" in report
    assert "### Short diversion review" in report
    assert "Extra crossings: unavailable" in report

    destination = tmp_path / "flow.html"
    FoliumMapGenerator().render(_template(), [candidate], pois, destination)
    rendered = destination.read_text(encoding="utf-8")
    assert "Winner: low-value short diversions" in rendered
    assert "Alternatives: low-value short diversions" in rendered
    assert "Coffee Road" in rendered
    assert "Extra crossings: unavailable" in rendered


def test_baseline_report_compares_route_flow_metrics() -> None:
    candidate = _flow_candidate()

    report = BaselineComparisonReportGenerator().render(_template(), candidate, candidate)

    assert "| Low-value short diversions | 1 | 1 |" in report
    assert "| Neighborhood zigzags | 0 | 0 |" in report
    assert "| Corridor continuity | 82.0/100 | 82.0/100 |" in report
    assert "| Navigation simplicity | 76.0/100 | 76.0/100 |" in report


def test_map_requires_candidates_and_html_destination(tmp_path: Path) -> None:
    with pytest.raises(MapRenderError, match="at least one"):
        FoliumMapGenerator().render(_template(), [], [], tmp_path / "map.html")
    with pytest.raises(MapRenderError, match=r"\.html"):
        FoliumMapGenerator().render(
            _template(), [_candidate("route", 80, 20_000)], [], tmp_path / "map.txt"
        )
