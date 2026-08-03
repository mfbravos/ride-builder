import csv
import json
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from ridebuilder.exporters import ExportError, RouteFileExporter
from ridebuilder.importers import FilePOIImporter, POIImportError
from ridebuilder.models import (
    Coordinate,
    RouteCandidate,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)


def _candidate() -> RouteCandidate:
    stage = RouteStage(
        from_poi_id="home",
        to_poi_id="coffee",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=45.5, longitude=-122.7),
                Coordinate(latitude=45.6, longitude=-122.6),
            ]
        ),
        metrics=RouteMetrics(
            distance_meters=12_345,
            elevation_gain_meters=321,
            estimated_duration_seconds=3600,
        ),
    )
    return RouteCandidate(
        id="route-1",
        provider="fake",
        stages=[stage],
        metrics=stage.metrics,
        score=91.5,
        notes=["offline fixture"],
    )


def test_yaml_and_json_poi_imports_accept_documented_collection_shapes(tmp_path: Path) -> None:
    yaml_path = tmp_path / "pois.yaml"
    yaml_path.write_text(
        """
pois:
  - id: home
    name: Home
    category: start
    latitude: 45.5
    longitude: -122.7
""",
        encoding="utf-8",
    )
    json_path = tmp_path / "pois.json"
    json_path.write_text(
        json.dumps(
            [
                {
                    "id": "coffee",
                    "name": "Coffee",
                    "category": "coffee",
                    "tags": ["espresso"],
                }
            ]
        ),
        encoding="utf-8",
    )

    yaml_pois = FilePOIImporter().import_pois(yaml_path)
    json_pois = FilePOIImporter().import_pois(json_path)

    assert yaml_pois[0].coordinate == Coordinate(latitude=45.5, longitude=-122.7)
    assert json_pois[0].tags == {"espresso"}


def test_csv_poi_import_converts_typed_fields(tmp_path: Path) -> None:
    path = tmp_path / "pois.csv"
    path.write_text(
        "id,name,category,latitude,longitude,rating,tags,active,estimated_stop_minutes,opening_hours\n"
        'coffee,Coffee,coffee,45.5,-122.7,4.5,espresso;pastry,yes,20,"{""mon"":""8-5""}"\n',
        encoding="utf-8",
    )

    poi = FilePOIImporter().import_pois(path)[0]

    assert poi.rating == pytest.approx(4.5)
    assert poi.tags == {"espresso", "pastry"}
    assert poi.active is True
    assert poi.estimated_stop_minutes == 20
    assert poi.opening_hours == {"mon": "8-5"}


def test_geojson_poi_import_uses_feature_id_and_point_geometry(tmp_path: Path) -> None:
    path = tmp_path / "pois.geojson"
    path.write_text(
        json.dumps(
            {
                "type": "FeatureCollection",
                "features": [
                    {
                        "type": "Feature",
                        "id": "art-1",
                        "geometry": {"type": "Point", "coordinates": [-122.7, 45.5]},
                        "properties": {"name": "Mural", "category": "public_art"},
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    poi = FilePOIImporter().import_pois(path)[0]

    assert poi.id == "art-1"
    assert poi.coordinate == Coordinate(latitude=45.5, longitude=-122.7)


def test_poi_import_rejects_duplicate_ids_and_unknown_csv_columns(tmp_path: Path) -> None:
    duplicates = tmp_path / "duplicates.json"
    duplicates.write_text(
        json.dumps(
            [
                {"id": "same", "name": "One", "category": "coffee"},
                {"id": "same", "name": "Two", "category": "coffee"},
            ]
        ),
        encoding="utf-8",
    )
    unknown = tmp_path / "unknown.csv"
    unknown.write_text("id,name,category,surprise\na,A,coffee,true\n", encoding="utf-8")

    with pytest.raises(POIImportError, match="duplicate POI IDs"):
        FilePOIImporter().import_pois(duplicates)
    with pytest.raises(POIImportError, match="unknown CSV columns"):
        FilePOIImporter().import_pois(unknown)


def test_route_file_export_dispatches_json_geojson_csv_and_gpx(tmp_path: Path) -> None:
    candidate = _candidate()
    exporter = RouteFileExporter()
    destinations = {
        suffix: exporter.export(candidate, tmp_path / f"route{suffix}")
        for suffix in (".json", ".geojson", ".csv", ".gpx")
    }

    restored = RouteCandidate.model_validate_json(destinations[".json"].read_text())
    assert restored == candidate

    geojson = json.loads(destinations[".geojson"].read_text())
    assert geojson["type"] == "FeatureCollection"
    assert geojson["features"][0]["geometry"]["coordinates"][0] == [-122.7, 45.5]
    assert geojson["metadata"]["score"] == pytest.approx(91.5)

    with destinations[".csv"].open(newline="", encoding="utf-8") as csv_file:
        rows = list(csv.DictReader(csv_file))
    assert len(rows) == 2
    assert rows[0]["from_poi_id"] == "home"
    assert rows[1]["point_index"] == "1"

    assert ET.parse(destinations[".gpx"]).getroot().attrib["version"] == "1.1"


def test_file_dispatchers_reject_unknown_suffixes(tmp_path: Path) -> None:
    with pytest.raises(POIImportError, match="unsupported POI format"):
        FilePOIImporter().import_pois(tmp_path / "pois.toml")
    with pytest.raises(ExportError, match="unsupported route export format"):
        RouteFileExporter().export(_candidate(), tmp_path / "route.kml")
