"""POI import port for YAML, JSON, CSV, GeoJSON, and future SQLite adapters."""

from pathlib import Path
from typing import Protocol

from ridebuilder.models import POI


class POIImporter(Protocol):
    def import_pois(self, source: Path) -> list[POI]: ...
