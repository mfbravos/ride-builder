"""Load declarative ride templates without leaking file formats into the domain."""

import json
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError

from ridebuilder.config.errors import ConfigurationError
from ridebuilder.models import RideTemplate


class RideTemplateLoader:
    """Load YAML or JSON ride templates from disk."""

    _SUPPORTED_SUFFIXES = frozenset({".yaml", ".yml", ".json"})

    def load(self, path: Path) -> RideTemplate:
        if path.suffix.lower() not in self._SUPPORTED_SUFFIXES:
            supported = ", ".join(sorted(self._SUPPORTED_SUFFIXES))
            raise ConfigurationError(f"unsupported ride template format; use {supported}")
        try:
            raw_text = path.read_text(encoding="utf-8")
        except OSError as exc:
            raise ConfigurationError(f"could not read ride template '{path}': {exc}") from exc

        try:
            raw_data = self._decode(raw_text, path.suffix.lower())
        except (json.JSONDecodeError, yaml.YAMLError) as exc:
            raise ConfigurationError(f"could not parse ride template '{path}': {exc}") from exc

        if not isinstance(raw_data, dict):
            raise ConfigurationError("ride template root must be an object")
        self._resolve_corridor_paths(raw_data, path)
        try:
            return RideTemplate.model_validate(raw_data)
        except ValidationError as exc:
            raise ConfigurationError(f"invalid ride template '{path}':\n{exc}") from exc

    @staticmethod
    def _decode(raw_text: str, suffix: str) -> Any:
        if suffix == ".json":
            return json.loads(raw_text)
        return yaml.safe_load(raw_text)

    @staticmethod
    def _resolve_corridor_paths(raw_data: dict[str, Any], template_path: Path) -> None:
        corridors = raw_data.get("corridors")
        if not isinstance(corridors, dict):
            return
        for value in corridors.values():
            if not isinstance(value, dict):
                continue
            geometry_file = value.get("geometry_file")
            if not isinstance(geometry_file, str):
                continue
            geometry_path = Path(geometry_file)
            if not geometry_path.is_absolute():
                value["geometry_file"] = str((template_path.parent / geometry_path).resolve())
