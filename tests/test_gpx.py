import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ridebuilder.exporters import ExportError, GPXExporter
from ridebuilder.models import (
    Coordinate,
    RouteCandidate,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)

_GPX = {"gpx": "http://www.topografix.com/GPX/1/1"}


def _candidate() -> RouteCandidate:
    first = RouteStage(
        from_poi_id="home",
        to_poi_id="coffee",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=45.5, longitude=-122.7),
                Coordinate(latitude=45.51, longitude=-122.69),
            ]
        ),
        metrics=RouteMetrics(distance_meters=1000),
    )
    second = RouteStage(
        from_poi_id="coffee",
        to_poi_id="home",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=45.51, longitude=-122.69),
                Coordinate(latitude=45.5, longitude=-122.7),
            ]
        ),
        metrics=RouteMetrics(distance_meters=1000),
    )
    return RouteCandidate(
        id="coffee-loop",
        provider="test-provider",
        stages=[first, second],
        metrics=RouteMetrics(distance_meters=2000, estimated_duration_seconds=600),
    )


def test_gpx_export_writes_valid_track_segments_and_metadata(tmp_path: Path) -> None:
    destination = tmp_path / "nested" / "route.gpx"

    result = GPXExporter().export(_candidate(), destination)

    assert result == destination
    root = ET.parse(destination).getroot()
    assert root.tag == "{http://www.topografix.com/GPX/1/1}gpx"
    assert root.attrib["version"] == "1.1"
    segments = root.findall("gpx:trk/gpx:trkseg", _GPX)
    assert len(segments) == 2
    assert len(root.findall(".//gpx:trkpt", _GPX)) == 4
    assert root.findtext("gpx:metadata/gpx:name", namespaces=_GPX) == "coffee-loop"
    content = destination.read_text(encoding="utf-8")
    assert "test-provider" in content
    assert 'from="home" to="coffee"' in content


def test_gpx_export_requires_gpx_extension(tmp_path: Path) -> None:
    with pytest.raises(ExportError, match=r"\.gpx extension"):
        GPXExporter().export(_candidate(), tmp_path / "route.xml")
