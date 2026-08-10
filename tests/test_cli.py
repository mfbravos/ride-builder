import xml.etree.ElementTree as ET
from itertools import pairwise
from pathlib import Path

import ridebuilder.cli
from ridebuilder.cli import _write_build_artifacts, main
from ridebuilder.models import (
    Coordinate,
    RideTemplate,
    RouteCandidate,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.routing import ProviderCapabilities, RoutingProfile
from ridebuilder.routing.common import aggregate_metrics
from ridebuilder.storage import RunStatus, SQLiteStore


def _write_candidate(path: Path) -> None:
    stage = RouteStage(
        from_poi_id="home",
        to_poi_id="coffee",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=45.5, longitude=-122.7),
                Coordinate(latitude=45.6, longitude=-122.6),
            ]
        ),
        metrics=RouteMetrics(distance_meters=20_000, estimated_duration_seconds=3600),
    )
    candidate = RouteCandidate(
        id="cli-route",
        provider="offline",
        stages=[stage],
        metrics=stage.metrics,
        score=88,
    )
    path.write_text(candidate.model_dump_json(indent=2), encoding="utf-8")


def test_validate_command_reports_valid_template(capsys: object) -> None:
    path = Path(__file__).parent / "fixtures" / "valid_fixed_ride.yaml"

    result = main(["validate", str(path)])

    assert result == 0
    captured = capsys.readouterr()
    assert "Valid ride template: Tour de Spicy Chicken" in captured.out


def test_validate_command_reports_invalid_template(tmp_path: Path, capsys: object) -> None:
    path = tmp_path / "invalid.yaml"
    path.write_text("name: incomplete", encoding="utf-8")

    result = main(["validate", str(path)])

    assert result == 2
    captured = capsys.readouterr()
    assert "error: invalid ride template" in captured.err


def test_validate_pois_command_reports_collection_summary(capsys: object) -> None:
    path = Path(__file__).parents[1] / "examples" / "pois" / "portland_coffee.csv"

    result = main(["validate-pois", str(path)])

    assert result == 0
    captured = capsys.readouterr()
    assert "Valid POIs: 7 total, 7 active, 2 categories" in captured.out


def test_artifact_cli_exports_reports_and_maps(tmp_path: Path, capsys: object) -> None:
    route = tmp_path / "route.json"
    _write_candidate(route)
    ride = Path(__file__).parents[1] / "examples" / "rides" / "portland_coffee_roulette.yaml"
    pois = Path(__file__).parents[1] / "examples" / "pois" / "portland_coffee.csv"
    gpx = tmp_path / "route.gpx"
    report = tmp_path / "report.md"
    map_path = tmp_path / "map.html"

    assert main(["export-route", str(route), str(gpx)]) == 0
    assert main(["report", str(ride), str(route), "--output", str(report)]) == 0
    assert (
        main(
            [
                "map",
                str(ride),
                str(pois),
                str(route),
                "--output",
                str(map_path),
            ]
        )
        == 0
    )

    assert gpx.exists()
    assert "cli-route" in report.read_text(encoding="utf-8")
    assert "leaflet" in map_path.read_text(encoding="utf-8").lower()
    captured = capsys.readouterr()
    assert "Exported route" in captured.out
    assert "Wrote report" in captured.out
    assert "Wrote map" in captured.out


def test_export_command_accepts_navigation_app_gpx_profile(tmp_path: Path, capsys: object) -> None:
    route = tmp_path / "winner.json"
    destination = tmp_path / "ride-with-gps.gpx"
    _write_candidate(route)

    result = main(
        [
            "export",
            str(route),
            "--format",
            "gpx",
            "--profile",
            "ride_with_gps",
            "--output",
            str(destination),
        ]
    )

    assert result == 0
    root = ET.parse(destination).getroot()
    namespace = {"gpx": "http://www.topografix.com/GPX/1/1"}
    assert root.find("gpx:rte", namespace) is None
    assert len(root.findall("gpx:trk/gpx:trkseg", namespace)) == 1
    assert "Exported route" in capsys.readouterr().out


class _BuildProvider:
    def __init__(self) -> None:
        self.calls = 0

    @property
    def name(self) -> str:
        return "offline-build"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(geocoding=True, profiles=frozenset(RoutingProfile))

    async def geocode(self, query: str, *, limit: int = 5) -> list[object]:
        raise AssertionError(f"example POIs are already geocoded: {query}, {limit}")

    async def route(
        self,
        points: list[Coordinate],
        constraints: object,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        del constraints
        self.calls += 1
        profile_offset = list(RoutingProfile).index(profile) * 0.0001
        stages = [
            RouteStage(
                from_poi_id=f"point-{index}",
                to_poi_id=f"point-{index + 1}",
                geometry=RouteGeometry(
                    points=[
                        Coordinate(
                            latitude=(
                                start.latitude
                                + (end.latitude - start.latitude) * step / 50
                                + profile_offset * (1 - abs(2 * step / 50 - 1))
                            ),
                            longitude=start.longitude
                            + (end.longitude - start.longitude) * step / 50,
                        )
                        for step in range(51)
                    ]
                ),
                metrics=RouteMetrics(
                    distance_meters=10_000,
                    elevation_gain_meters=25,
                    estimated_duration_seconds=1800,
                ),
            )
            for index, (start, end) in enumerate(pairwise(points))
        ]
        return RouteCandidate(
            id=f"offline-{profile.value}-{self.calls}",
            provider=self.name,
            stages=stages,
            metrics=aggregate_metrics([stage.metrics for stage in stages]),
        )

    async def route_stage(self, *_: object, **__: object) -> RouteStage:
        raise AssertionError("build uses the multi-point route operation")

    async def route_loop(self, *_: object, **__: object) -> RouteCandidate:
        raise AssertionError("build uses the multi-point route operation")

    async def aclose(self) -> None:
        return None


def test_build_command_persists_and_exports_complete_run(
    tmp_path: Path, capsys: object, monkeypatch: object
) -> None:
    ride = Path(__file__).parents[1] / "examples" / "rides" / "portland_coffee_roulette.yaml"
    pois = Path(__file__).parents[1] / "examples" / "pois" / "portland_coffee.csv"
    output = tmp_path / "output"
    database = tmp_path / "rides.sqlite3"
    provider = _BuildProvider()
    monkeypatch.setattr(ridebuilder.cli, "_create_provider", lambda args: provider)

    result = main(
        [
            "build",
            str(ride),
            str(pois),
            "--provider",
            "graphhopper",
            "--output",
            str(output),
            "--database",
            str(database),
            "--rate-limit",
            "10000",
        ]
    )

    assert result == 0
    assert (output / "winner.gpx").exists()
    assert (output / "winner.json").exists()
    assert (output / "winner.geojson").exists()
    assert (output / "winner.csv").exists()
    assert (output / "comparison.md").exists()
    assert (output / "manifest.json").exists()
    assert len(list((output / "candidates").glob("*.json"))) == 3
    alternative_directories = list((output / "alternatives").iterdir())
    assert len(alternative_directories) == 3
    assert all(
        {path.name for path in directory.iterdir()}
        == {
            "route.csv",
            "route.geojson",
            "route.gpx",
            "route.json",
            "route-garmin.gpx",
            "route-komoot.gpx",
            "route-ride-with-gps.gpx",
            "route-staged.gpx",
            "route.html",
            "route-notes.md",
        }
        for directory in alternative_directories
    )
    namespace = {"gpx": "http://www.topografix.com/GPX/1/1"}
    first_alternative = alternative_directories[0]
    for filename in (
        "route.gpx",
        "route-garmin.gpx",
        "route-komoot.gpx",
        "route-ride-with-gps.gpx",
    ):
        root = ET.parse(first_alternative / filename).getroot()
        assert root.find("gpx:rte", namespace) is None
        assert len(root.findall("gpx:trk/gpx:trkseg", namespace)) == 1
    staged_root = ET.parse(first_alternative / "route-staged.gpx").getroot()
    assert len(staged_root.findall("gpx:trk/gpx:trkseg", namespace)) > 1
    with SQLiteStore(database) as store:
        runs = store.list_runs()
        assert len(runs) == 1
        assert runs[0].status is RunStatus.COMPLETE
        assert len(store.load_candidates(runs[0].id)) == 3
        assert len(store.list_artifacts(runs[0].id)) == 41
        assert (output / "route_decisions.md").exists()
    captured = capsys.readouterr()
    assert "Built 3 candidates with offline-build" in captured.out


def test_candidate_primary_gpx_is_universal_even_when_template_default_is_staged(
    tmp_path: Path,
) -> None:
    first = RouteStage(
        from_poi_id="home",
        to_poi_id="coffee",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=45.5, longitude=-122.7),
                Coordinate(latitude=45.55, longitude=-122.65),
            ]
        ),
        metrics=RouteMetrics(distance_meters=5_000),
    )
    second = RouteStage(
        from_poi_id="coffee",
        to_poi_id="home",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=45.55, longitude=-122.65),
                Coordinate(latitude=45.5, longitude=-122.7),
            ]
        ),
        metrics=RouteMetrics(distance_meters=5_000),
    )
    candidate = RouteCandidate(
        id="staged-default",
        provider="offline",
        stages=[first, second],
        metrics=aggregate_metrics([first.metrics, second.metrics]),
        score=80,
    )
    template = RideTemplate.model_validate(
        {
            "name": "Staged analysis",
            "start": "home",
            "loop": True,
            "target_distance": "10 km",
            "theme": "coffee",
            "stops": ["coffee"],
            "gpx": {
                "compatibility_mode": "staged",
                "include_waypoints": True,
                "merge_track_segments": False,
                "include_route_element": False,
            },
        }
    )

    _write_build_artifacts(
        tmp_path,
        template,
        [],
        [candidate],
        baseline=None,
        include_map=False,
    )

    namespace = {"gpx": "http://www.topografix.com/GPX/1/1"}
    primary = ET.parse(tmp_path / "alternatives" / candidate.id / "route.gpx").getroot()
    winner = ET.parse(tmp_path / "winner.gpx").getroot()
    assert len(primary.findall("gpx:trk/gpx:trkseg", namespace)) == 1
    assert primary.find("gpx:rte", namespace) is None
    assert len(winner.findall("gpx:trk/gpx:trkseg", namespace)) == 2
