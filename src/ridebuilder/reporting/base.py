"""Candidate comparison reporting port."""

from typing import Protocol

from ridebuilder.models import RideTemplate, RouteCandidate


class ReportGenerator(Protocol):
    def render(self, template: RideTemplate, candidates: list[RouteCandidate]) -> str: ...
