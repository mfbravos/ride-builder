import asyncio
import json
from itertools import pairwise
from pathlib import Path

from ridebuilder.candidates import DiversifiedCandidateGenerator
from ridebuilder.config import RideTemplateLoader
from ridebuilder.exporters import RouteFileExporter
from ridebuilder.geocoding import GeocodingResult
from ridebuilder.importers import FilePOIImporter
from ridebuilder.maps import FoliumMapGenerator
from ridebuilder.models import (
    Coordinate,
    RouteCandidate,
    RouteConstraints,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.optimization import haversine_meters
from ridebuilder.reporting import MarkdownReportGenerator
from ridebuilder.routing import RoutingProfile
from ridebuilder.routing.common import aggregate_metrics

_ROOT = Path(__file__).parents[1]


class OfflineRoutingProvider:
    """Deterministic test provider; geometry still originates at the provider boundary."""

    def __init__(self) -> None:
        self.calls = 0

    @property
    def name(self) -> str:
        return "offline-test"

    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        raise AssertionError(f"example POIs should already be geocoded: {query}, {limit}")

    async def route(
        self,
        points: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        del constraints
        self.calls += 1
        stages: list[RouteStage] = []
        for index, (start, end) in enumerate(pairwise(points)):
            midpoint = Coordinate(
                latitude=(start.latitude + end.latitude) / 2 + 0.0001,
                longitude=(start.longitude + end.longitude) / 2,
            )
            distance = haversine_meters(start, midpoint) + haversine_meters(midpoint, end)
            stages.append(
                RouteStage(
                    from_poi_id=f"point-{index}",
                    to_poi_id=f"point-{index + 1}",
                    geometry=RouteGeometry(points=[start, midpoint, end]),
                    metrics=RouteMetrics(
                        distance_meters=distance,
                        elevation_gain_meters=25,
                        estimated_duration_seconds=distance / 5,
                        bike_path_percent=80,
                        gravel_percent=5,
                        repeated_roads_percent=3,
                        turn_count=2,
                    ),
                )
            )
        return RouteCandidate(
            id=f"offline-{profile.value}-{self.calls}",
            provider=self.name,
            stages=stages,
            metrics=aggregate_metrics([stage.metrics for stage in stages]),
        )


def test_example_files_load_in_all_documented_formats() -> None:
    examples = (
        ("portland_coffee_roulette.yaml", "portland_coffee.csv", 7),
        ("portland_public_art_loop.json", "portland_public_art.geojson", 6),
        ("portland_park_picnic.yaml", "portland_parks.json", 5),
    )

    for ride_name, poi_name, expected_count in examples:
        template = RideTemplateLoader().load(_ROOT / "examples" / "rides" / ride_name)
        pois = FilePOIImporter().import_pois(_ROOT / "examples" / "pois" / poi_name)
        assert template.name
        assert len(pois) == expected_count
        assert template.start in {poi.id for poi in pois}


def test_offline_end_to_end_build_compare_map_and_export(tmp_path: Path) -> None:
    template = RideTemplateLoader().load(
        _ROOT / "examples" / "rides" / "portland_coffee_roulette.yaml"
    )
    pois = FilePOIImporter().import_pois(_ROOT / "examples" / "pois" / "portland_coffee.csv")
    provider = OfflineRoutingProvider()

    candidates = asyncio.run(DiversifiedCandidateGenerator(provider).generate(template, pois))

    assert len(candidates) == template.candidate_count
    assert provider.calls >= template.candidate_count
    assert all(candidate.score is not None for candidate in candidates)
    assert len(
        {
            tuple(
                (round(point.latitude, 6), round(point.longitude, 6))
                for stage in candidate.stages
                for point in stage.geometry.points
            )
            for candidate in candidates
        }
    ) == len(candidates)

    exporter = RouteFileExporter()
    exported = {
        suffix: exporter.export(candidates[0], tmp_path / f"winner{suffix}")
        for suffix in (".gpx", ".json", ".geojson", ".csv")
    }
    report = MarkdownReportGenerator().render(template, candidates)
    report_path = tmp_path / "comparison.md"
    report_path.write_text(report, encoding="utf-8")
    map_path = FoliumMapGenerator().render(template, candidates, pois, tmp_path / "comparison.html")

    assert all(path.stat().st_size > 0 for path in exported.values())
    assert RouteCandidate.model_validate_json(exported[".json"].read_text()) == candidates[0]
    assert json.loads(exported[".geojson"].read_text())["features"]
    assert candidates[0].id in report_path.read_text(encoding="utf-8")
    assert candidates[0].id in map_path.read_text(encoding="utf-8")
