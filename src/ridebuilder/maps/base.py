"""HTML map generation port."""

from pathlib import Path
from typing import Protocol

from ridebuilder.models import POI, RideTemplate, RouteCandidate


class MapGenerator(Protocol):
    def render(
        self,
        template: RideTemplate,
        candidates: list[RouteCandidate],
        pois: list[POI],
        destination: Path,
        *,
        comparison: bool = True,
    ) -> Path: ...
