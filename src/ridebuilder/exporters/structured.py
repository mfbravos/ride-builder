"""JSON, GeoJSON, and CSV route-candidate exports."""

from __future__ import annotations

import csv
import json
from collections.abc import Mapping
from io import StringIO
from pathlib import Path
from typing import ClassVar

from ridebuilder.exporters.base import RouteExporter
from ridebuilder.exporters.common import atomic_write_text
from ridebuilder.exporters.errors import ExportError
from ridebuilder.exporters.gpx import GPXExporter
from ridebuilder.models import GPXExportOptions, GPXProfile, RouteCandidate


class JSONRouteExporter:
    """Write the complete normalized candidate model as JSON."""

    def export(self, candidate: RouteCandidate, destination: Path) -> Path:
        destination = _destination(destination, {".json"}, "JSON")
        content = json.dumps(candidate.model_dump(mode="json"), indent=2, ensure_ascii=False)
        return atomic_write_text(destination, content + "\n", format_name="JSON")


class GeoJSONRouteExporter:
    """Write one GeoJSON LineString feature per route stage."""

    def export(self, candidate: RouteCandidate, destination: Path) -> Path:
        destination = _destination(destination, {".geojson"}, "GeoJSON")
        all_points = [point for stage in candidate.stages for point in stage.geometry.points]
        longitudes = [point.longitude for point in all_points]
        latitudes = [point.latitude for point in all_points]
        payload = {
            "type": "FeatureCollection",
            "name": candidate.id,
            "bbox": [min(longitudes), min(latitudes), max(longitudes), max(latitudes)],
            "metadata": {
                "candidate_id": candidate.id,
                "provider": candidate.provider,
                "score": candidate.score,
                "metrics": candidate.metrics.model_dump(mode="json"),
                "notes": candidate.notes,
            },
            "features": [
                {
                    "type": "Feature",
                    "id": f"{candidate.id}-stage-{index}",
                    "geometry": {
                        "type": "LineString",
                        "coordinates": [
                            [point.longitude, point.latitude] for point in stage.geometry.points
                        ],
                    },
                    "properties": {
                        "stage_index": index,
                        "from_poi_id": stage.from_poi_id,
                        "to_poi_id": stage.to_poi_id,
                        **stage.metrics.model_dump(mode="json"),
                    },
                }
                for index, stage in enumerate(candidate.stages, start=1)
            ],
        }
        content = json.dumps(payload, indent=2, ensure_ascii=False)
        return atomic_write_text(destination, content + "\n", format_name="GeoJSON")


class CSVRouteExporter:
    """Write route geometry as a flat stage/point table."""

    _FIELDS: ClassVar[tuple[str, ...]] = (
        "candidate_id",
        "provider",
        "stage_index",
        "from_poi_id",
        "to_poi_id",
        "point_index",
        "latitude",
        "longitude",
        "stage_distance_meters",
        "stage_elevation_gain_meters",
        "stage_duration_seconds",
    )

    def export(self, candidate: RouteCandidate, destination: Path) -> Path:
        destination = _destination(destination, {".csv"}, "CSV")
        output = StringIO(newline="")
        writer = csv.DictWriter(output, fieldnames=self._FIELDS, lineterminator="\n")
        writer.writeheader()
        for stage_index, stage in enumerate(candidate.stages, start=1):
            for point_index, point in enumerate(stage.geometry.points):
                writer.writerow(
                    {
                        "candidate_id": candidate.id,
                        "provider": candidate.provider,
                        "stage_index": stage_index,
                        "from_poi_id": stage.from_poi_id,
                        "to_poi_id": stage.to_poi_id,
                        "point_index": point_index,
                        "latitude": _coordinate(point.latitude),
                        "longitude": _coordinate(point.longitude),
                        "stage_distance_meters": stage.metrics.distance_meters,
                        "stage_elevation_gain_meters": (
                            ""
                            if stage.metrics.elevation_gain_meters is None
                            else stage.metrics.elevation_gain_meters
                        ),
                        "stage_duration_seconds": (
                            ""
                            if stage.metrics.estimated_duration_seconds is None
                            else stage.metrics.estimated_duration_seconds
                        ),
                    }
                )
        return atomic_write_text(destination, output.getvalue(), format_name="CSV")


class RouteFileExporter:
    """Dispatch normalized route export based on the destination suffix."""

    def __init__(
        self,
        *,
        gpx_profile: GPXProfile | str | None = None,
        gpx_options: GPXExportOptions | None = None,
        gpx_profiles: Mapping[GPXProfile, GPXExportOptions] | None = None,
    ) -> None:
        self._exporters: dict[str, RouteExporter] = {
            ".csv": CSVRouteExporter(),
            ".geojson": GeoJSONRouteExporter(),
            ".gpx": GPXExporter(
                gpx_profile,
                options=gpx_options,
                profiles=gpx_profiles,
            ),
            ".json": JSONRouteExporter(),
        }

    def export(self, candidate: RouteCandidate, destination: Path) -> Path:
        destination = Path(destination)
        exporter = self._exporters.get(destination.suffix.lower())
        if exporter is None:
            supported = ", ".join(sorted(self._exporters))
            raise ExportError(f"unsupported route export format; use {supported}")
        return exporter.export(candidate, destination)


def _destination(destination: Path, suffixes: set[str], format_name: str) -> Path:
    destination = Path(destination)
    if destination.suffix.lower() not in suffixes:
        expected = " or ".join(sorted(suffixes))
        raise ExportError(f"{format_name} destination must use the {expected} extension")
    return destination


def _coordinate(value: float) -> str:
    return f"{value:.7f}".rstrip("0").rstrip(".")
