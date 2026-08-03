"""Valhalla turn-by-turn routing adapter."""

from __future__ import annotations

from collections.abc import Awaitable, Callable
from typing import Any, ClassVar, cast

import httpx

from ridebuilder.geocoding import Geocoder, GeocodingResult
from ridebuilder.models import (
    Coordinate,
    RouteConstraints,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.providers import (
    NoRouteError,
    ProviderResponseError,
    UnsupportedCapabilityError,
    request_json,
)
from ridebuilder.routing.base import ProviderCapabilities, RoutingProfile
from ridebuilder.routing.common import BaseRoutingProvider


class ValhallaProvider(BaseRoutingProvider):
    """Adapter for hosted or self-managed Valhalla instances.

    Valhalla deliberately accepts coordinates from a separate geocoding service, so a
    geocoder can be injected to satisfy the combined routing-provider application port.
    """

    _BICYCLE_TYPE: ClassVar[dict[RoutingProfile, str]] = {
        RoutingProfile.ROAD: "road",
        RoutingProfile.GRAVEL: "cross",
        RoutingProfile.MOUNTAIN: "mountain",
        RoutingProfile.TOURING: "hybrid",
    }

    def __init__(
        self,
        *,
        base_url: str = "https://valhalla.openstreetmap.de",
        api_key: str | None = None,
        geocoder: Geocoder | None = None,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        super().__init__(client=client, timeout=timeout)
        self._base_url = base_url.rstrip("/")
        self._api_key = api_key
        self._geocoder = geocoder

    @property
    def name(self) -> str:
        return "valhalla"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            geocoding=self._geocoder is not None,
            profiles=frozenset(self._BICYCLE_TYPE),
            avoid_ferries=True,
        )

    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        if self._geocoder is None:
            raise UnsupportedCapabilityError(
                self.name, "Valhalla has no text geocoder; inject a Geocoder adapter"
            )
        return await self._geocoder.geocode(query, limit=limit)

    async def aclose(self) -> None:
        await super().aclose()
        close = getattr(self._geocoder, "aclose", None)
        if close is not None:
            await cast(Callable[[], Awaitable[None]], close)()

    async def route_stage(
        self,
        start: Coordinate,
        end: Coordinate,
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteStage:
        bicycle_options: dict[str, object] = {"bicycle_type": self._BICYCLE_TYPE[profile]}
        if constraints.avoid_ferries:
            bicycle_options["use_ferry"] = 0
        if constraints.maximum_climbing_meters is not None:
            bicycle_options["use_hills"] = 0.1
        body = {
            "locations": [
                {"lat": start.latitude, "lon": start.longitude},
                {"lat": end.latitude, "lon": end.longitude},
            ],
            "costing": "bicycle",
            "costing_options": {"bicycle": bicycle_options},
            "units": "kilometers",
            "shape_format": "polyline6",
            "directions_options": {"units": "kilometers"},
        }
        params = {"api_key": self._api_key} if self._api_key else None
        payload = await request_json(
            self._client,
            self.name,
            "POST",
            f"{self._base_url}/route",
            params=params,
            json=body,
        )
        return self._parse_stage(payload)

    def constraint_notes(self, constraints: RouteConstraints, profile: RoutingProfile) -> list[str]:
        del profile
        notes: list[str] = []
        if constraints.avoid_highways:
            notes.append("Valhalla bicycle costing reduces but cannot guarantee highway avoidance")
        if constraints.avoid_stairs:
            notes.append("Valhalla bicycle costing does not expose a strict stair exclusion")
        if constraints.prefer_paved:
            notes.append("Valhalla cannot guarantee paved surfaces")
        if constraints.maximum_gravel_percent is not None:
            notes.append("Valhalla cannot guarantee maximum_gravel_percent")
        if constraints.maximum_repeated_roads_percent is not None:
            notes.append("Valhalla cannot guarantee maximum_repeated_roads_percent")
        if constraints.maximum_elevation_meters is not None:
            notes.append("Valhalla cannot guarantee maximum_elevation_meters")
        if constraints.maximum_climbing_meters is not None:
            notes.append("Valhalla does not return elevation gain for hard climbing validation")
        return notes

    def _parse_stage(self, payload: object) -> RouteStage:
        try:
            root = _object(payload)
            if root.get("error_code") is not None:
                raise NoRouteError(self.name, str(root.get("error") or "no route was found"))
            trip = _object(root["trip"])
            legs = trip["legs"]
            if not isinstance(legs, list):
                raise TypeError
            if not legs:
                raise NoRouteError(self.name, "no route was found")
            leg = _object(legs[0])
            summary = _object(leg["summary"])
            shape = leg["shape"]
            if not isinstance(shape, str):
                raise TypeError
            maneuvers = leg.get("maneuvers")
            turn_count = max(len(maneuvers) - 2, 0) if isinstance(maneuvers, list) else None
            return RouteStage(
                from_poi_id="start",
                to_poi_id="end",
                geometry=RouteGeometry(points=decode_polyline6(shape)),
                metrics=RouteMetrics(
                    distance_meters=float(summary["length"]) * 1000,
                    estimated_duration_seconds=float(summary["time"]),
                    turn_count=turn_count,
                ),
            )
        except NoRouteError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderResponseError(self.name, "routing response was malformed") from exc


def decode_polyline6(encoded: str) -> list[Coordinate]:
    """Decode Valhalla's six-decimal encoded polyline."""

    index = 0
    latitude = 0
    longitude = 0
    points: list[Coordinate] = []
    while index < len(encoded):
        latitude_change, index = _decode_value(encoded, index)
        longitude_change, index = _decode_value(encoded, index)
        latitude += latitude_change
        longitude += longitude_change
        points.append(Coordinate(latitude=latitude / 1_000_000, longitude=longitude / 1_000_000))
    return points


def _decode_value(encoded: str, index: int) -> tuple[int, int]:
    result = 0
    shift = 0
    while True:
        if index >= len(encoded):
            raise ValueError("truncated encoded polyline")
        byte = ord(encoded[index]) - 63
        index += 1
        if byte < 0:
            raise ValueError("invalid encoded polyline")
        result |= (byte & 0x1F) << shift
        if byte < 0x20:
            break
        shift += 5
        if shift > 60:
            raise ValueError("invalid encoded polyline")
    value = ~(result >> 1) if result & 1 else result >> 1
    return value, index


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError
    return value
