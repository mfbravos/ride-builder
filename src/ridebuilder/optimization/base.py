"""POI ordering port."""

from typing import Protocol

from ridebuilder.models import POI, RideTemplate


class StopOptimizer(Protocol):
    def optimize(
        self,
        template: RideTemplate,
        stops: list[POI],
        *,
        start: POI | None = None,
    ) -> list[POI]: ...
