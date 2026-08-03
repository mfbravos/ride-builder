"""Multiple-candidate generation port."""

from typing import Protocol

from ridebuilder.models import POI, RideTemplate, RouteCandidate


class CandidateGenerator(Protocol):
    async def generate(self, template: RideTemplate, pois: list[POI]) -> list[RouteCandidate]: ...
