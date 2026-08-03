"""Routing provider port shared by GraphHopper, ORS, and Valhalla adapters."""

from enum import StrEnum
from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from ridebuilder.geocoding import Geocoder
from ridebuilder.models import Coordinate, RouteCandidate, RouteConstraints, RouteStage


class RoutingProfile(StrEnum):
    ROAD = "road"
    GRAVEL = "gravel"
    MOUNTAIN = "mountain"
    TOURING = "touring"


class ProviderCapabilities(BaseModel):
    """Machine-readable features supported by a routing adapter."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    geocoding: bool
    profiles: frozenset[RoutingProfile] = Field(min_length=1)
    avoid_highways: bool = False
    avoid_stairs: bool = False
    avoid_ferries: bool = False
    elevation_gain: bool = False
    bike_path_metrics: bool = False
    surface_metrics: bool = False
    repetition_metrics: bool = False
    native_alternatives: bool = False


class RoutingProvider(Geocoder, Protocol):
    """A complete routing adapter; no business logic may depend on a concrete provider."""

    @property
    def name(self) -> str: ...

    @property
    def capabilities(self) -> ProviderCapabilities: ...

    async def route(
        self,
        points: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate: ...

    async def route_stage(
        self,
        start: Coordinate,
        end: Coordinate,
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteStage: ...

    async def route_loop(
        self,
        start: Coordinate,
        stops: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate: ...
