"""Route builder contract."""

from typing import Protocol

from ridebuilder.models import POI, RideTemplate, RouteCandidate
from ridebuilder.routing import RoutingProvider


class RouteBuilder(Protocol):
    async def build(
        self,
        template: RideTemplate,
        pois: list[POI],
        provider: RoutingProvider,
    ) -> RouteCandidate: ...
