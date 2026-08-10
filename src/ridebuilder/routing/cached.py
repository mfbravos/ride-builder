"""Persistent caching and cooperative rate limiting for routing providers."""

from __future__ import annotations

import asyncio
import hashlib
import json
from collections.abc import Awaitable, Callable
from itertools import pairwise
from time import monotonic
from typing import cast

from pydantic import ValidationError

from ridebuilder.geocoding import GeocodingResult
from ridebuilder.models import Coordinate, RouteCandidate, RouteConstraints, RouteStage
from ridebuilder.routing.base import ProviderCapabilities, RoutingProfile, RoutingProvider
from ridebuilder.routing.common import BaseRoutingProvider, aggregate_metrics
from ridebuilder.storage import CacheStore


class AsyncRateLimiter:
    """Serialize provider operations to a configured maximum average rate."""

    def __init__(self, calls_per_second: float) -> None:
        if calls_per_second <= 0:
            raise ValueError("calls_per_second must be positive")
        self._minimum_interval = 1.0 / calls_per_second
        self._lock = asyncio.Lock()
        self._next_allowed = 0.0

    async def acquire(self) -> None:
        async with self._lock:
            now = monotonic()
            if now < self._next_allowed:
                await asyncio.sleep(self._next_allowed - now)
                now = monotonic()
            self._next_allowed = now + self._minimum_interval


class CachedRoutingProvider:
    """Decorate a provider with durable result caching and throttling."""

    def __init__(
        self,
        provider: RoutingProvider,
        cache: CacheStore,
        *,
        geocode_ttl_seconds: float = 30 * 24 * 60 * 60,
        geocode_negative_ttl_seconds: float = 60,
        route_ttl_seconds: float = 7 * 24 * 60 * 60,
        rate_limiter: AsyncRateLimiter | None = None,
    ) -> None:
        if geocode_ttl_seconds <= 0 or geocode_negative_ttl_seconds <= 0 or route_ttl_seconds <= 0:
            raise ValueError("cache TTLs must be positive")
        self._provider = provider
        self._cache = cache
        self._geocode_ttl = geocode_ttl_seconds
        self._geocode_negative_ttl = geocode_negative_ttl_seconds
        self._route_ttl = route_ttl_seconds
        self._rate_limiter = rate_limiter

    @property
    def name(self) -> str:
        return self._provider.name

    @property
    def capabilities(self) -> ProviderCapabilities:
        return self._provider.capabilities

    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        normalized_query = query.strip()
        key = _cache_key({"query": normalized_query.casefold(), "limit": limit})
        cached = self._cache.get_cache(f"geocode:{self.name}", key)
        if isinstance(cached, list):
            try:
                return [GeocodingResult.model_validate(item) for item in cached]
            except (TypeError, ValidationError, ValueError):
                pass
        await self._acquire()
        results = await self._provider.geocode(normalized_query, limit=limit)
        self._cache.set_cache(
            f"geocode:{self.name}",
            key,
            [result.model_dump(mode="json") for result in results],
            ttl_seconds=(self._geocode_ttl if results else self._geocode_negative_ttl),
        )
        return results

    async def route(
        self,
        points: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        key = _route_key("route", points, constraints, profile)
        cached = self._cache.get_cache(f"route:{self.name}", key)
        if cached is not None:
            try:
                return RouteCandidate.model_validate(cached)
            except (TypeError, ValidationError, ValueError):
                pass
        if isinstance(self._provider, BaseRoutingProvider):
            candidate = await self._route_base_provider(points, constraints, profile)
        else:
            await self._acquire()
            candidate = await self._provider.route(points, constraints, profile=profile)
        self._cache.set_cache(
            f"route:{self.name}",
            key,
            candidate.model_dump(mode="json"),
            ttl_seconds=self._route_ttl,
        )
        return candidate

    async def route_stage(
        self,
        start: Coordinate,
        end: Coordinate,
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteStage:
        key = _route_key("stage", [start, end], constraints, profile)
        cached = self._cache.get_cache(f"route-stage:{self.name}", key)
        if cached is not None:
            try:
                return RouteStage.model_validate(cached)
            except (TypeError, ValidationError, ValueError):
                pass
        await self._acquire()
        stage = await self._provider.route_stage(start, end, constraints, profile=profile)
        self._cache.set_cache(
            f"route-stage:{self.name}",
            key,
            stage.model_dump(mode="json"),
            ttl_seconds=self._route_ttl,
        )
        return stage

    async def route_loop(
        self,
        start: Coordinate,
        stops: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        if not stops:
            raise ValueError("a route loop requires at least one stop")
        return await self.route([start, *stops, start], constraints, profile=profile)

    async def aclose(self) -> None:
        close = getattr(self._provider, "aclose", None)
        if close is not None:
            await cast(Callable[[], Awaitable[None]], close)()

    async def _acquire(self) -> None:
        if self._rate_limiter is not None:
            await self._rate_limiter.acquire()

    async def _route_base_provider(
        self,
        points: list[Coordinate],
        constraints: RouteConstraints,
        profile: RoutingProfile,
    ) -> RouteCandidate:
        if len(points) < 2:
            raise ValueError("routing requires at least two points")
        base_provider = cast(BaseRoutingProvider, self._provider)
        stages: list[RouteStage] = []
        for index, (start, end) in enumerate(pairwise(points)):
            stage = await self.route_stage(start, end, constraints, profile=profile)
            stages.append(
                stage.model_copy(
                    update={
                        "from_poi_id": f"waypoint-{index}",
                        "to_poi_id": f"waypoint-{index + 1}",
                    }
                )
            )
        return RouteCandidate(
            id=_candidate_id(self.name, points, profile),
            provider=self.name,
            stages=stages,
            metrics=aggregate_metrics([stage.metrics for stage in stages]),
            notes=base_provider.constraint_notes(constraints, profile),
        )


def _route_key(
    operation: str,
    points: list[Coordinate],
    constraints: RouteConstraints,
    profile: RoutingProfile,
) -> str:
    return _cache_key(
        {
            # Schema 4 includes elevation and street-name path details.
            "schema": 4,
            "operation": operation,
            "points": [point.model_dump(mode="json") for point in points],
            "constraints": constraints.model_dump(mode="json"),
            "profile": profile.value,
        }
    )


def _cache_key(value: object) -> str:
    canonical = json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(canonical.encode()).hexdigest()


def _candidate_id(provider: str, points: list[Coordinate], profile: RoutingProfile) -> str:
    source = "|".join(
        [provider, profile.value]
        + [f"{point.latitude:.7f},{point.longitude:.7f}" for point in points]
    )
    digest = hashlib.sha256(source.encode()).hexdigest()[:16]
    return f"{provider}-{digest}"
