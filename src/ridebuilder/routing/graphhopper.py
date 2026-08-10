"""GraphHopper Directions API adapter."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar

import httpx

from ridebuilder.geocoding import GeocodingResult
from ridebuilder.models import (
    Coordinate,
    PathDetailSpan,
    RouteConstraints,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.providers import NoRouteError, ProviderResponseError, request_json
from ridebuilder.routing.base import ProviderCapabilities, RoutingProfile
from ridebuilder.routing.common import BaseRoutingProvider


class GraphHopperProvider(BaseRoutingProvider):
    """Routing and geocoding through GraphHopper's hosted or compatible API."""

    _FREE_PROFILE_MAP: ClassVar[dict[RoutingProfile, str]] = {
        RoutingProfile.ROAD: "bike",
        RoutingProfile.GRAVEL: "bike",
        RoutingProfile.MOUNTAIN: "bike",
        RoutingProfile.TOURING: "bike",
    }

    def __init__(
        self,
        api_key: str,
        *,
        base_url: str = "https://graphhopper.com/api/1",
        profile_map: Mapping[RoutingProfile, str] | None = None,
        enable_custom_model: bool = False,
        client: httpx.AsyncClient | None = None,
        timeout: float = 30.0,
    ) -> None:
        if not api_key.strip():
            raise ValueError("GraphHopper api_key must not be empty")
        super().__init__(client=client, timeout=timeout)
        self._api_key = api_key
        self._base_url = base_url.rstrip("/")
        self._profile_map = dict(profile_map or self._FREE_PROFILE_MAP)
        self._enable_custom_model = enable_custom_model
        missing_profiles = set(RoutingProfile) - self._profile_map.keys()
        if missing_profiles:
            names = ", ".join(sorted(profile.value for profile in missing_profiles))
            raise ValueError(f"GraphHopper profile_map is missing: {names}")
        if any(not value.strip() for value in self._profile_map.values()):
            raise ValueError("GraphHopper profile_map values must not be empty")

    @property
    def name(self) -> str:
        return "graphhopper"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            geocoding=True,
            profiles=frozenset(self._profile_map),
            avoid_highways=self._enable_custom_model,
            avoid_stairs=self._enable_custom_model,
            avoid_ferries=self._enable_custom_model,
            elevation_gain=True,
            bike_path_metrics=True,
            surface_metrics=True,
        )

    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        query = query.strip()
        if not query:
            raise ValueError("geocoding query must not be empty")
        if not 1 <= limit <= 100:
            raise ValueError("geocoding limit must be between 1 and 100")
        payload = await request_json(
            self._client,
            self.name,
            "GET",
            f"{self._base_url}/geocode",
            params={"key": self._api_key, "q": query, "limit": limit},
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
            "points": [
                [start.longitude, start.latitude],
                [end.longitude, end.latitude],
            ],
            "profile": self._profile_map[profile],
            "locale": "en",
            "instructions": True,
            "calc_points": True,
            "points_encoded": False,
            "elevation": True,
            "details": [
                "road_class",
                "surface",
                "road_environment",
                "bike_network",
                "street_name",
            ],
        }
        custom_model = self._custom_model(constraints) if self._enable_custom_model else {}
        if custom_model:
            body["custom_model"] = custom_model
        params: dict[str, object] = {"key": self._api_key}
        if custom_model:
            params["ch.disable"] = True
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
        if not self._enable_custom_model:
            unsupported_avoidances = (
                (constraints.avoid_highways, "highway avoidance"),
                (constraints.avoid_stairs, "stair avoidance"),
                (constraints.avoid_ferries, "ferry avoidance"),
            )
            notes.extend(
                f"GraphHopper free mode cannot guarantee {label}"
                for enabled, label in unsupported_avoidances
                if enabled
            )
        if constraints.prefer_paved:
            notes.append("GraphHopper's standard profiles cannot guarantee paved surfaces")
        if constraints.maximum_gravel_percent is not None:
            notes.append("GraphHopper cannot guarantee maximum_gravel_percent")
        if constraints.maximum_repeated_roads_percent is not None:
            notes.append("GraphHopper cannot guarantee maximum_repeated_roads_percent")
        if constraints.maximum_elevation_meters is not None:
            notes.append("GraphHopper cannot guarantee maximum_elevation_meters")
        return notes

    def _parse_geocoding(self, payload: object) -> list[GeocodingResult]:
        try:
            root = _object(payload)
            hits = root["hits"]
            if not isinstance(hits, list):
                raise TypeError
            results: list[GeocodingResult] = []
            for hit_value in hits:
                hit = _object(hit_value)
                point = _object(hit["point"])
                label = _geocoding_label(hit)
                if not label:
                    raise ValueError
                score = hit.get("score")
                confidence = (
                    min(1.0, max(0.0, float(score))) if isinstance(score, int | float) else None
                )
                provider_id = hit.get("osm_id") or hit.get("id")
                results.append(
                    GeocodingResult(
                        label=label,
                        coordinate=Coordinate(
                            latitude=float(point["lat"]), longitude=float(point["lng"])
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
            paths = root["paths"]
            if not isinstance(paths, list):
                raise TypeError
            if not paths:
                raise NoRouteError(self.name, "no route was found")
            path = _object(paths[0])
            points = _object(path["points"])["coordinates"]
            if not isinstance(points, list):
                raise TypeError
            geometry = RouteGeometry(
                points=[
                    Coordinate(
                        latitude=float(item[1]),
                        longitude=float(item[0]),
                        elevation_meters=(float(item[2]) if len(item) >= 3 else None),
                    )
                    for item in points
                    if isinstance(item, list) and len(item) >= 2
                ]
            )
            instructions = path.get("instructions")
            turn_count = max(len(instructions) - 2, 0) if isinstance(instructions, list) else None
            path_details = _path_details(path.get("details"), len(geometry.points))
            return RouteStage(
                from_poi_id="start",
                to_poi_id="end",
                geometry=geometry,
                metrics=RouteMetrics(
                    distance_meters=float(path["distance"]),
                    elevation_gain_meters=_optional_float(path.get("ascend")),
                    estimated_duration_seconds=float(path["time"]) / 1000,
                    turn_count=turn_count,
                ),
                path_details=path_details,
            )
        except NoRouteError:
            raise
        except (KeyError, TypeError, ValueError) as exc:
            raise ProviderResponseError(self.name, "routing response was malformed") from exc

    @staticmethod
    def _custom_model(constraints: RouteConstraints) -> dict[str, object]:
        priority: list[dict[str, object]] = []
        if constraints.avoid_highways:
            priority.append({"if": "road_class == MOTORWAY", "multiply_by": 0})
        if constraints.avoid_stairs:
            priority.append({"if": "road_class == STEPS", "multiply_by": 0})
        if constraints.avoid_ferries:
            priority.append({"if": "road_environment == FERRY", "multiply_by": 0})
        return {"priority": priority} if priority else {}


def _object(value: object) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise TypeError
    return value


def _optional_float(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _geocoding_label(hit: Mapping[str, object]) -> str:
    house_number = _label_component(hit.get("housenumber")) or _label_component(
        hit.get("house_number")
    )
    street = _label_component(hit.get("street"))
    street_address = " ".join(part for part in (house_number, street) if part)
    name = _label_component(hit.get("name"))

    # Street results commonly repeat the street in both `name` and `street`.
    # Keep a venue name, but let the more complete numbered street line win.
    if name and street and _label_key(name) == _label_key(street):
        name = ""

    parts = [
        name,
        street_address,
        _label_component(hit.get("city")),
        _label_component(hit.get("state")),
        _label_component(hit.get("postcode")),
        _label_component(hit.get("country")),
    ]
    unique_parts: list[str] = []
    seen: set[str] = set()
    for part in parts:
        key = _label_key(part)
        if not key or key in seen:
            continue
        seen.add(key)
        unique_parts.append(part)
    return ", ".join(unique_parts)


def _label_component(value: object) -> str:
    if not isinstance(value, str | int | float) or isinstance(value, bool):
        return ""
    return " ".join(str(value).split())


def _label_key(value: str) -> str:
    return value.casefold()


def _path_details(value: object, point_count: int) -> dict[str, list[PathDetailSpan]]:
    if value is None:
        return {}
    root = _object(value)
    parsed: dict[str, list[PathDetailSpan]] = {}
    for name in ("road_class", "surface", "road_environment", "bike_network", "street_name"):
        raw_spans = root.get(name)
        if raw_spans is None:
            continue
        if not isinstance(raw_spans, list):
            raise TypeError
        spans: list[PathDetailSpan] = []
        for raw_span in raw_spans:
            if not isinstance(raw_span, list) or len(raw_span) != 3:
                raise TypeError
            start, end, detail = raw_span
            if (
                not isinstance(start, int)
                or not isinstance(end, int)
                or isinstance(detail, bool)
                or (detail is not None and not isinstance(detail, str | int | float))
                or start < 0
                or end <= start
                or end > point_count
            ):
                raise ValueError
            spans.append(
                PathDetailSpan(
                    start_index=start,
                    end_index=end,
                    value="missing" if detail is None or str(detail).strip() == "" else str(detail),
                )
            )
        parsed[name] = spans
    return parsed
