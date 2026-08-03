"""Route export port."""

from pathlib import Path
from typing import Protocol

from ridebuilder.models import RouteCandidate


class RouteExporter(Protocol):
    def export(self, candidate: RouteCandidate, destination: Path) -> Path: ...
