import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ridebuilder.exporters import (
    ExportError,
    GPXExporter,
    SparseGPXRouteError,
    validate_route_density,
)
from ridebuilder.models import (
    Coordinate,
    GPXProfile,
    RouteCandidate,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
    RouteWaypoint,
)

_GPX = {"gpx": "http://www.topografix.com/GPX/1/1"}
_RB = {"rb": "https://ridebuilder.dev/xmlns/1"}


def _candidate() -> RouteCandidate:
    home = Coordinate(latitude=45.5, longitude=-122.7, elevation_meters=31.25)
    coffee = Coordinate(latitude=45.51, longitude=-122.69, elevation_meters=42.5)
    first = RouteStage(
        from_poi_id="home",
        to_poi_id="coffee",
        geometry=RouteGeometry(points=[home, coffee]),
        metrics=RouteMetrics(distance_meters=1000),
    )
    second = RouteStage(
        from_poi_id="coffee",
        to_poi_id="home",
        geometry=RouteGeometry(points=[coffee, home]),
        metrics=RouteMetrics(distance_meters=1000),
    )
    return RouteCandidate(
        id="coffee-loop",
        provider="test-provider",
        stages=[first, second],
        metrics=RouteMetrics(distance_meters=2000, estimated_duration_seconds=600),
        name="Coffee Loop",
        waypoints=[
            RouteWaypoint(
                poi_id="home",
                name="Home",
                coordinate=home,
                kind="start",
                sequence=0,
            ),
            RouteWaypoint(
                poi_id="coffee",
                name="Coffee",
                coordinate=coffee,
                kind="stop",
                sequence=1,
            ),
            RouteWaypoint(
                poi_id="home",
                name="Home",
                coordinate=home,
                kind="finish",
                sequence=2,
            ),
        ],
    )


def test_universal_gpx_has_waypoints_one_merged_track_and_no_route(tmp_path: Path) -> None:
    destination = GPXExporter().export(_candidate(), tmp_path / "universal.gpx")
    root = ET.parse(destination).getroot()

    assert root.tag == "{http://www.topografix.com/GPX/1/1}gpx"
    assert root.attrib["version"] == "1.1"
    assert len(root.findall("gpx:wpt", _GPX)) == 3
    assert len(root.findall("gpx:trk", _GPX)) == 1
    assert len(root.findall("gpx:trk/gpx:trkseg", _GPX)) == 1
    assert root.find("gpx:rte", _GPX) is None
    assert root.findtext("gpx:metadata/gpx:name", namespaces=_GPX) == "Coffee Loop"
    assert root.findtext("gpx:trk/gpx:name", namespaces=_GPX) == "Coffee Loop"


def test_merged_track_removes_stage_boundary_duplicate_and_remains_closed(
    tmp_path: Path,
) -> None:
    destination = GPXExporter().export(_candidate(), tmp_path / "loop.gpx")
    points = ET.parse(destination).getroot().findall(".//gpx:trkpt", _GPX)

    assert len(points) == 3
    assert points[0].attrib == points[-1].attrib
    assert points[0].attrib != points[1].attrib


def test_staged_profile_preserves_multiple_track_segments(tmp_path: Path) -> None:
    destination = GPXExporter(GPXProfile.STAGED).export(_candidate(), tmp_path / "staged.gpx")
    root = ET.parse(destination).getroot()

    assert len(root.findall("gpx:trk/gpx:trkseg", _GPX)) == 2
    assert len(root.findall(".//gpx:trkpt", _GPX)) == 4
    assert root.find("gpx:rte", _GPX) is None


@pytest.mark.parametrize("profile", [GPXProfile.RIDE_WITH_GPS, GPXProfile.KOMOOT])
def test_navigation_app_profiles_use_universal_track_shape(
    profile: GPXProfile, tmp_path: Path
) -> None:
    destination = GPXExporter(profile).export(_candidate(), tmp_path / f"{profile.value}.gpx")
    root = ET.parse(destination).getroot()

    assert len(root.findall("gpx:wpt", _GPX)) == 3
    assert len(root.findall("gpx:trk/gpx:trkseg", _GPX)) == 1
    assert root.find("gpx:rte", _GPX) is None
    namespaces = {**_GPX, **_RB}
    assert root.findtext("gpx:trk/gpx:extensions/rb:gpx_profile", namespaces=namespaces) == profile


def test_advanced_route_uses_dense_routed_geometry(tmp_path: Path) -> None:
    destination = GPXExporter(GPXProfile.ADVANCED_ROUTE).export(
        _candidate(), tmp_path / "advanced.gpx"
    )
    root = ET.parse(destination).getroot()
    track_points = root.findall(".//gpx:trkpt", _GPX)
    route_points = root.findall(".//gpx:rtept", _GPX)

    assert len(route_points) == len(track_points) == 3
    assert [point.attrib for point in route_points] == [point.attrib for point in track_points]


def test_sparse_waypoint_only_route_is_rejected() -> None:
    track = [
        Coordinate(latitude=35 + index * 0.001, longitude=-119 + index * 0.001)
        for index in range(30)
    ]
    route = [track[0], track[-1]]

    with pytest.raises(SparseGPXRouteError, match="only named stops"):
        validate_route_density(track, route, route)


def test_waypoint_names_and_elevation_values_are_preserved(tmp_path: Path) -> None:
    destination = GPXExporter().export(_candidate(), tmp_path / "elevation.gpx")
    root = ET.parse(destination).getroot()

    assert [
        item.findtext("gpx:name", namespaces=_GPX) for item in root.findall("gpx:wpt", _GPX)
    ] == ["Start — Home", "Coffee", "Finish — Home"]
    assert [
        item.findtext("gpx:ele", namespaces=_GPX)
        for item in root.findall("gpx:trk/gpx:trkseg/gpx:trkpt", _GPX)
    ] == ["31.25", "42.5", "31.25"]


def test_gpx_does_not_fabricate_timestamps(tmp_path: Path) -> None:
    destination = GPXExporter().export(_candidate(), tmp_path / "route.gpx")

    assert ET.parse(destination).getroot().find(".//gpx:time", _GPX) is None


def test_gpx_export_requires_gpx_extension_and_known_profile(tmp_path: Path) -> None:
    with pytest.raises(ExportError, match=r"\.gpx extension"):
        GPXExporter().export(_candidate(), tmp_path / "route.xml")
    with pytest.raises(ExportError, match="unknown GPX profile"):
        GPXExporter("mystery")
