"""openrouteservice directions and hosted Pelias geocoding adapter."""

from __future__ import annotations

from itertools import pairwise
from typing import Any, ClassVar

import httpx

from ridebuilder.geocoding import GeocodingResult
from ridebuilder.models import (
    Coordinate,
    RouteConstraints,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.providers import NoRouteError, ProviderResponseError, request_json
from ridebuilder.routing.base import ProviderCapabilities, RoutingProfile
from ridebuilder.routing.common import BaseRoutingProvider


class OpenRouteServiceProvider(BaseRoutingProvider):
    """Adapter for openrouteservice and its public Pelias geocoder."""

    _PROFILE_MAP: ClassVar[dict[RoutingProfile, str]] = {
        RoutingProfile.ROAD: "cycling-road",
        RoutingProfile.GRAVEL: "cycling-regular",
        RoutingProfile.MOUNTAIN: "cycling-mountain",
        RoutingProfile.TOURING: "cycling-regular",
    }

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://api.openrouteservice.org",
        geocoding_url: str = "https://api.openrouteservice.org/geocode",
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not api_key.strip():
            raise ValueError("openrouteservice api_key must not be empty")
        super().__init__(client=client, timeout=timeout)
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._geocoding_url = geocoding_url.rstrip("/")

    @property
    def name(self) -> str:
        return "openrouteservice"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            geocoding=True,
            profiles=frozenset(self._PROFILE_MAP),
            avoid_stairs=True,
            avoid_ferries=True,
            elevation_gain=True,
        )

    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        query = query.strip()
        if not query:
            raise ValueError("geocoding query must not be empty")
        if not 1 <= limit <= 40:
            raise ValueError("geocoding limit must be between 1 and 40")
        payload = await request_json(
            self._client,
            self.name,
            "GET",
            f"{self._geocoding_url}/search",
            params={"api_key": self._api_key, "text": query, "size": limit},
        )
        return self._parse_geocoding(payload)

    async def route_stage(
        self,
        start: Coordinate,
        end: Coordinate,
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteStage:
        body: dict[str, Any] = {
            "coordinates": [
                [start.longitude, start.latitude],
                [end.longitude, end.latitude],
            ],
            "elevation": True,
            "instructions": True,
        }
        avoid_features: list[str] = []
        if constraints.avoid_ferries:
            avoid_features.append("ferries")
        if constraints.avoid_stairs:
            avoid_features.append("steps")
        if avoid_features:
            body["options"] = {"avoid_features": avoid_features}
        payload = await request_json(
            self._client,
            self.name,
            "POST",
            f"{self._base_url}/v2/directions/{self._PROFILE_MAP[profile]}/geojson",
            headers={"Authorization": self._api_key, "Accept": "application/geo+json"},
            json=body,
        )
        return self._parse_stage(payload)

    def constraint_notes(self, constraints: RouteConstraints, profile: RoutingProfile) -> list[str]:
        del profile
        notes: list[str] = []
        if constraints.avoid_highways:
            notes.append("openrouteservice cycling profiles cannot explicitly avoid highways")
        if constraints.prefer_paved:
            notes.append("openrouteservice cannot guarantee paved surfaces")
        if constraints.maximum_gravel_percent is not None:
            notes.append("openrouteservice cannot guarantee maximum_gravel_percent")
        if constraints.maximum_repeated_roads_percent is not None:
            notes.append("openrouteservice cannot guarantee maximum_repeated_roads_percent")
        if constraints.maximum_elevation_meters is not None:
            notes.append("openrouteservice cannot guarantee maximum_elevation_meters")
        return notes

    def _parse_geocoding(self, payload: object) -> list[GeocodingResult]:
        try:
            root = _object(payload)
            features = root["features"]
            if not isinstance(features, list):
                raise TypeError
            results: list[GeocodingResult] = []
            for feature_value in features:
                feature = _object(feature_value)
                properties = _object(feature["properties"])
                coordinates = _object(feature["geometry"])["coordinates"]
                if not isinstance(coordinates, list) or len(coordinates) < 2:
                    raise TypeError
                confidence_value = properties.get("confidence")
                confidence = (
                    min(1.0, max(0.0, float(confidence_value)))
                    if isinstance(confidence_value, int | float)
                    else None
                )
                label = properties.get("label") or properties.get("name")
                if not isinstance(label, str) or not label:
                    raise ValueError
                provider_id = properties.get("id") or properties.get("gid")
                results.append(
                    GeocodingResult(
                        label=label,
                        coordinate=Coordinate(
                            latitude=float(coordinates[1]), longitude=float(coordinates[0])
                        ),
                        confidence=confidence,
                        provider_id=str(provider_id) if provider_id is not None else None,
                    )
                )
            return results
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderResponseError(self.name, "geocoding response was malformed") from exc

    def _parse_stage(self, payload: object) -> RouteStage:
        try:
            root = _object(payload)
            features = root["features"]
            if not isinstance(features, list):
                raise TypeError
            if not features:
                raise NoRouteError(self.name, "no route was found")
            feature = _object(features[0])
            coordinates = _object(feature["geometry"])["coordinates"]
            if not isinstance(coordinates, list):
                raise TypeError
            properties = _object(feature["properties"])
            summary = _object(properties["summary"])
            segments = properties.get("segments")
            turn_count: int | None = None
            if isinstance(segments, list):
                steps = [
                    step
                    for segment in segments
                    if isinstance(segment, dict)
                    for step in segment.get("steps", [])
                ]
                turn_count = max(len(steps) - 2, 0)
            elevation_gain = _optional_float(summary.get("ascent"))
            if elevation_gain is None:
                elevation_gain = _optional_float(properties.get("ascent"))
            if elevation_gain is None:
                elevation_gain = _elevation_gain(coordinates)
            return RouteStage(
                from_poi_id="start",
                to_poi_id="end",
                geometry=RouteGeometry(
                    points=[
                        Coordinate(
                            latitude=float(item[1]),
                            longitude=float(item[0]),
                            elevation_meters=(float(item[2]) if len(item) >= 3 else None),
                        )
                        for item in coordinates
                        if isinstance(item, list) and len(item) >= 2
                    ]
                ),
                metrics=RouteMetrics(
                    distance_meters=float(summary["distance"]),
                    elevation_gain_meters=elevation_gain,
                    estimated_duration_seconds=float(summary["duration"]),
                    turn_count=turn_count,
                ),
            )
        except NoRouteError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderResponseError(self.name, "routing response was malformed") from exc


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError
    return value


def _optional_float(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _elevation_gain(coordinates: list[object]) -> float | None:
    elevations = [
        float(item[2])
        for item in coordinates
        if isinstance(item, list) and len(item) >= 3 and isinstance(item[2], int | float)
    ]
    if len(elevations) != len(coordinates) or len(elevations) < 2:
        return None
    return sum(max(current - previous, 0) for previous, current in pairwise(elevations))
