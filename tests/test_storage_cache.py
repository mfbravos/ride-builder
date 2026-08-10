import asyncio
import time
from itertools import pairwise
from pathlib import Path

import httpx
import pytest

from ridebuilder.config import RideTemplateLoader
from ridebuilder.geocoding import GeocodingResult
from ridebuilder.importers import FilePOIImporter
from ridebuilder.models import (
    Coordinate,
    RouteCandidate,
    RouteConstraints,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.routing import (
    AsyncRateLimiter,
    CachedRoutingProvider,
    GraphHopperProvider,
    ProviderCapabilities,
    RoutingProfile,
)
from ridebuilder.routing.common import aggregate_metrics
from ridebuilder.storage import RunStatus, SQLiteStore

_ROOT = Path(__file__).parents[1]


class CountingProvider:
    def __init__(self) -> None:
        self.geocode_calls = 0
        self.route_calls = 0
        self.stage_calls = 0
        self.closed = False

    @property
    def name(self) -> str:
        return "counting"

    @property
    def capabilities(self) -> ProviderCapabilities:
        return ProviderCapabilities(
            geocoding=True,
            profiles=frozenset(RoutingProfile),
            elevation_gain=True,
        )

    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        self.geocode_calls += 1
        return [
            GeocodingResult(
                label=query,
                coordinate=Coordinate(latitude=45.5, longitude=-122.6),
            )
        ][:limit]

    async def route(
        self,
        points: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        del constraints
        self.route_calls += 1
        stages = [_stage(start, end, index) for index, (start, end) in enumerate(pairwise(points))]
        return RouteCandidate(
            id=f"counting-{profile.value}",
            provider=self.name,
            stages=stages,
            metrics=aggregate_metrics([stage.metrics for stage in stages]),
        )

    async def route_stage(
        self,
        start: Coordinate,
        end: Coordinate,
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteStage:
        del constraints, profile
        self.stage_calls += 1
        return _stage(start, end, 0)

    async def route_loop(
        self,
        start: Coordinate,
        stops: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        return await self.route([start, *stops, start], constraints, profile=profile)

    async def aclose(self) -> None:
        self.closed = True


def test_sqlite_store_round_trips_domain_records_and_expires_cache(tmp_path: Path) -> None:
    template = RideTemplateLoader().load(
        _ROOT / "examples" / "rides" / "portland_coffee_roulette.yaml"
    )
    pois = FilePOIImporter().import_pois(_ROOT / "examples" / "pois" / "portland_coffee.csv")
    provider = CountingProvider()
    points = [pois[0].coordinate, pois[1].coordinate]
    assert all(point is not None for point in points)
    candidate = asyncio.run(
        provider.route([point for point in points if point is not None], template.constraints)
    )
    database = tmp_path / "ridebuilder.sqlite3"

    with SQLiteStore(database) as store:
        store.upsert_pois(pois)
        run = store.create_run(template, provider.name)
        store.complete_run(run.id, [candidate])
        artifact = store.add_artifact(run.id, "winner-json", tmp_path / "winner.json")
        store.set_cache("test", "short", {"ok": True}, ttl_seconds=0.001)

        loaded_run = store.get_run(run.id)
        assert loaded_run is not None
        assert loaded_run.status is RunStatus.COMPLETE
        assert store.load_candidates(run.id) == [candidate]
        assert store.list_pois(active_only=True) == sorted(pois, key=lambda poi: poi.id)
        assert store.list_artifacts(run.id) == [artifact]
        time.sleep(0.01)
        assert store.get_cache("test", "short") is None


def test_cached_provider_reuses_valid_successful_results(tmp_path: Path) -> None:
    async def exercise() -> None:
        raw = CountingProvider()
        with SQLiteStore(tmp_path / "cache.sqlite3") as store:
            provider = CachedRoutingProvider(raw, store)
            start = Coordinate(latitude=45.5, longitude=-122.7)
            end = Coordinate(latitude=45.6, longitude=-122.6)
            constraints = RouteConstraints()

            assert await provider.geocode("Portland", limit=1) == await provider.geocode(
                "  PORTLAND ", limit=1
            )
            assert await provider.route([start, end], constraints) == await provider.route(
                [start, end], constraints
            )
            assert await provider.route_stage(
                start, end, constraints
            ) == await provider.route_stage(start, end, constraints)
            await provider.aclose()

            assert raw.geocode_calls == 1
            assert raw.route_calls == 1
            assert raw.stage_calls == 1
            assert raw.closed

    asyncio.run(exercise())


def test_cached_provider_briefly_caches_then_retries_empty_geocoding_results(
    tmp_path: Path,
) -> None:
    class IntermittentGeocoder(CountingProvider):
        async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
            self.geocode_calls += 1
            if self.geocode_calls == 1:
                return []
            return [
                GeocodingResult(
                    label=query,
                    coordinate=Coordinate(latitude=35.3, longitude=-119.1),
                )
            ][:limit]

    async def exercise() -> None:
        raw = IntermittentGeocoder()
        with SQLiteStore(tmp_path / "empty-geocode.sqlite3") as store:
            provider = CachedRoutingProvider(raw, store, geocode_negative_ttl_seconds=0.001)

            assert await provider.geocode("5291 Gosford Rd", limit=1) == []
            assert await provider.geocode("5291 GOSFORD RD", limit=1) == []
            assert raw.geocode_calls == 1
            time.sleep(0.01)
            recovered = await provider.geocode("5291 Gosford Rd", limit=1)
            assert recovered
            assert await provider.geocode("5291 GOSFORD RD", limit=1) == recovered
            assert raw.geocode_calls == 2

    asyncio.run(exercise())


@pytest.mark.parametrize(
    "keyword",
    ["geocode_ttl_seconds", "geocode_negative_ttl_seconds", "route_ttl_seconds"],
)
def test_cached_provider_requires_positive_cache_ttls(tmp_path: Path, keyword: str) -> None:
    with (
        SQLiteStore(tmp_path / "invalid-ttl.sqlite3") as store,
        pytest.raises(ValueError, match="cache TTLs must be positive"),
    ):
        CachedRoutingProvider(CountingProvider(), store, **{keyword: 0})


def test_cached_base_provider_routes_through_individually_cached_stages(tmp_path: Path) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        body = request.read().decode()
        import json

        points = json.loads(body)["points"]
        return httpx.Response(
            200,
            json={
                "paths": [
                    {
                        "distance": 1000,
                        "time": 200_000,
                        "points": {"coordinates": points},
                    }
                ]
            },
        )

    async def exercise() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            raw = GraphHopperProvider("secret", base_url="https://mock/v1", client=client)
            with SQLiteStore(tmp_path / "stages.sqlite3") as store:
                provider = CachedRoutingProvider(
                    raw,
                    store,
                    rate_limiter=AsyncRateLimiter(10_000),
                )
                points = [
                    Coordinate(latitude=45.5, longitude=-122.7),
                    Coordinate(latitude=45.6, longitude=-122.6),
                    Coordinate(latitude=45.7, longitude=-122.5),
                ]
                first = await provider.route(points, RouteConstraints())
                second = await provider.route(points, RouteConstraints())
                assert first == second
                assert len(first.stages) == 2

    asyncio.run(exercise())
    assert len(requests) == 2


def _stage(start: Coordinate, end: Coordinate, index: int) -> RouteStage:
    return RouteStage(
        from_poi_id=f"point-{index}",
        to_poi_id=f"point-{index + 1}",
        geometry=RouteGeometry(points=[start, end]),
        metrics=RouteMetrics(
            distance_meters=10_000,
            elevation_gain_meters=25,
            estimated_duration_seconds=1800,
        ),
    )
