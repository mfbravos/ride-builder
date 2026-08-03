"""Strict YAML, JSON, CSV, and GeoJSON POI imports."""

from __future__ import annotations

import csv
import json
from collections import Counter
from collections.abc import Callable
from io import StringIO
from pathlib import Path
from typing import Any, ClassVar

import yaml
from pydantic import ValidationError

from ridebuilder.models import POI


class POIImportError(ValueError):
    """A POI collection could not be decoded or validated."""


class FilePOIImporter:
    """Dispatch POI files by suffix and validate every record strictly."""

    _DECODERS: ClassVar[dict[str, str]] = {
        ".yaml": "_decode_yaml",
        ".yml": "_decode_yaml",
        ".json": "_decode_json",
        ".csv": "_decode_csv",
        ".geojson": "_decode_geojson",
    }

    def import_pois(self, source: Path) -> list[POI]:
        source = Path(source)
        decoder_name = self._DECODERS.get(source.suffix.lower())
        if decoder_name is None:
            supported = ", ".join(sorted(self._DECODERS))
            raise POIImportError(f"unsupported POI format; use {supported}")
        try:
            raw_text = source.read_text(encoding="utf-8-sig")
        except OSError as exc:
            raise POIImportError(f"could not read POI file '{source}': {exc}") from exc
        decoder = getattr(self, decoder_name)
        try:
            records = decoder(raw_text)
        except (csv.Error, json.JSONDecodeError, yaml.YAMLError) as exc:
            raise POIImportError(f"could not parse POI file '{source}': {exc}") from exc
        if not records:
            raise POIImportError("POI collection must contain at least one record")
        pois: list[POI] = []
        for index, record in enumerate(records, start=1):
            try:
                pois.append(POI.model_validate(record))
            except ValidationError as exc:
                raise POIImportError(f"invalid POI record {index} in '{source}':\n{exc}") from exc
        counts = Counter(poi.id for poi in pois)
        duplicates = sorted(poi_id for poi_id, count in counts.items() if count > 1)
        if duplicates:
            raise POIImportError(f"duplicate POI IDs: {', '.join(duplicates)}")
        return pois

    @staticmethod
    def _decode_yaml(raw_text: str) -> list[dict[str, Any]]:
        return _collection(yaml.safe_load(raw_text))

    @staticmethod
    def _decode_json(raw_text: str) -> list[dict[str, Any]]:
        return _collection(json.loads(raw_text))

    @staticmethod
    def _decode_csv(raw_text: str) -> list[dict[str, Any]]:
        reader = csv.DictReader(StringIO(raw_text), strict=True)
        if reader.fieldnames is None:
            raise POIImportError("CSV must include a header row")
        duplicate_headers = sorted(
            field for field, count in Counter(reader.fieldnames).items() if count > 1
        )
        if duplicate_headers:
            raise POIImportError(f"duplicate CSV columns: {', '.join(duplicate_headers)}")
        unknown = sorted(set(reader.fieldnames) - set(POI.model_fields))
        if unknown:
            raise POIImportError(f"unknown CSV columns: {', '.join(unknown)}")
        return [_csv_record(record, index) for index, record in enumerate(reader, start=2)]

    @staticmethod
    def _decode_geojson(raw_text: str) -> list[dict[str, Any]]:
        root = json.loads(raw_text)
        if not isinstance(root, dict) or root.get("type") != "FeatureCollection":
            raise POIImportError("GeoJSON root must be a FeatureCollection")
        features = root.get("features")
        if not isinstance(features, list):
            raise POIImportError("GeoJSON FeatureCollection requires a features array")
        records: list[dict[str, Any]] = []
        for index, feature in enumerate(features, start=1):
            if not isinstance(feature, dict) or feature.get("type") != "Feature":
                raise POIImportError(f"GeoJSON feature {index} is invalid")
            geometry = feature.get("geometry")
            properties = feature.get("properties")
            if not isinstance(geometry, dict) or geometry.get("type") != "Point":
                raise POIImportError(f"GeoJSON feature {index} geometry must be a Point")
            coordinates = geometry.get("coordinates")
            if (
                not isinstance(coordinates, list)
                or len(coordinates) < 2
                or any(
                    isinstance(value, bool) or not isinstance(value, int | float)
                    for value in coordinates[:2]
                )
            ):
                raise POIImportError(f"GeoJSON feature {index} has invalid coordinates")
            if not isinstance(properties, dict):
                raise POIImportError(f"GeoJSON feature {index} properties must be an object")
            record = dict(properties)
            if "id" not in record and feature.get("id") is not None:
                record["id"] = str(feature["id"])
            record["longitude"] = coordinates[0]
            record["latitude"] = coordinates[1]
            records.append(record)
        return records


def _collection(value: object) -> list[dict[str, Any]]:
    if isinstance(value, dict) and set(value) == {"pois"}:
        value = value["pois"]
    if not isinstance(value, list):
        raise POIImportError("POI file root must be an array or an object containing only 'pois'")
    if not all(isinstance(record, dict) for record in value):
        raise POIImportError("every POI record must be an object")
    return [dict(record) for record in value]


def _csv_record(record: dict[str, str | None], row_number: int) -> dict[str, Any]:
    converted: dict[str, Any] = {}
    parsers: dict[str, Callable[[str], object]] = {
        "latitude": float,
        "longitude": float,
        "rating": float,
        "estimated_stop_minutes": int,
        "active": _boolean,
        "tags": _tags,
        "opening_hours": _opening_hours,
    }
    for key, raw_value in record.items():
        if key is None:
            raise POIImportError(f"CSV row {row_number} has more values than headers")
        value = (raw_value or "").strip()
        if not value:
            continue
        parser = parsers.get(key)
        try:
            converted[key] = parser(value) if parser else value
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            raise POIImportError(
                f"CSV row {row_number} has invalid value for '{key}': {value!r}"
            ) from exc
    return converted


def _boolean(value: str) -> bool:
    normalized = value.casefold()
    if normalized in {"true", "yes", "1"}:
        return True
    if normalized in {"false", "no", "0"}:
        return False
    raise ValueError("expected true/false")


def _tags(value: str) -> set[str]:
    separator = ";" if ";" in value else "|"
    return {tag.strip() for tag in value.split(separator) if tag.strip()}


def _opening_hours(value: str) -> dict[str, str]:
    decoded = json.loads(value)
    if not isinstance(decoded, dict) or not all(
        isinstance(key, str) and isinstance(item, str) for key, item in decoded.items()
    ):
        raise ValueError("opening_hours must be a JSON object of strings")
    return decoded
