from pathlib import Path

import pytest

from ridebuilder.maps import FoliumMapGenerator, MapRenderError
from ridebuilder.models import (
    POI,
    Coordinate,
    RideTemplate,
    RouteCandidate,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.reporting import MarkdownReportGenerator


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


def test_markdown_report_ranks_candidates_and_formats_details() -> None:
    lower = _candidate("lower", 70, 22_000)
    higher = _candidate("higher", 90, 20_000)

    report = MarkdownReportGenerator().render(_template(), [lower, higher])

    assert report.index("`higher`") < report.index("`lower`")
    assert "| 1 | `higher` | fake | 90.0 | 20.0 km | 250 m | 1h 00m | 2 |" in report
    assert "best\\|route" in report
    assert "`home` → `coffee` → `home`" in report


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
    assert "higher" in rendered and "lower" in rendered
    assert "Adventure stops" in rendered
    assert "layer_control" in rendered
    assert "<script>alert(1)</script>" not in rendered


def test_map_requires_candidates_and_html_destination(tmp_path: Path) -> None:
    with pytest.raises(MapRenderError, match="at least one"):
        FoliumMapGenerator().render(_template(), [], [], tmp_path / "map.html")
    with pytest.raises(MapRenderError, match=r"\.html"):
        FoliumMapGenerator().render(
            _template(), [_candidate("route", 80, 20_000)], [], tmp_path / "map.txt"
        )
