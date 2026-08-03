import asyncio
from itertools import pairwise

import pytest

from ridebuilder.geocoding import GeocodingResult
from ridebuilder.models import (
    POI,
    Coordinate,
    RideTemplate,
    RouteCandidate,
    RouteConstraints,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.route_builder import DefaultRouteBuilder, RouteConstraintViolation
from ridebuilder.routing import RoutingProfile
from ridebuilder.routing.common import aggregate_metrics


class FakeProvider:
    def __init__(self) -> None:
        self.geocoded_queries: list[str] = []
        self.routed_points: list[Coordinate] = []

    @property
    def name(self) -> str:
        return "fake"

    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        self.geocoded_queries.append(query)
        assert limit == 1
        return [
            GeocodingResult(
                label=query,
                coordinate=Coordinate(latitude=45.52, longitude=-122.68),
            )
        ]

    async def route(
        self,
        points: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        del constraints, profile
        self.routed_points = points
        stages = [
            RouteStage(
                from_poi_id=f"waypoint-{index}",
                to_poi_id=f"waypoint-{index + 1}",
                geometry=RouteGeometry(points=[start, end]),
                metrics=RouteMetrics(distance_meters=10_000, estimated_duration_seconds=1800),
            )
            for index, (start, end) in enumerate(pairwise(points))
        ]
        return RouteCandidate(
            id="fake-candidate",
            provider=self.name,
            stages=stages,
            metrics=aggregate_metrics([stage.metrics for stage in stages]),
        )


def test_builder_geocodes_missing_pois_and_maps_loop_stage_ids() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Coffee loop",
            "start": "home",
            "target_distance": "30 km",
            "theme": "coffee",
            "stops": ["coffee", "park"],
        }
    )
    pois = [
        POI(
            id="home",
            name="Home",
            category="start",
            latitude=45.5,
            longitude=-122.7,
        ),
        POI(id="coffee", name="Coffee", address="123 Bean St", category="coffee"),
        POI(
            id="park",
            name="Park",
            category="park",
            latitude=45.6,
            longitude=-122.6,
        ),
    ]
    provider = FakeProvider()

    candidate = asyncio.run(DefaultRouteBuilder().build(template, pois, provider))

    assert provider.geocoded_queries == ["123 Bean St"]
    assert provider.routed_points[0] == provider.routed_points[-1]
    assert [(stage.from_poi_id, stage.to_poi_id) for stage in candidate.stages] == [
        ("home", "coffee"),
        ("coffee", "park"),
        ("park", "home"),
    ]
    assert candidate.metrics.distance_meters == pytest.approx(30_000)


def test_builder_mirrors_stops_for_out_and_back() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Coffee out and back",
            "start": "home",
            "loop": False,
            "out_and_back": True,
            "target_distance": "40 km",
            "theme": "coffee",
            "stops": ["coffee", "park"],
        }
    )
    pois = [
        POI(id="home", name="Home", category="start", latitude=1, longitude=1),
        POI(id="coffee", name="Coffee", category="coffee", latitude=2, longitude=2),
        POI(id="park", name="Park", category="park", latitude=3, longitude=3),
    ]

    candidate = asyncio.run(DefaultRouteBuilder().build(template, pois, FakeProvider()))

    assert [(stage.from_poi_id, stage.to_poi_id) for stage in candidate.stages] == [
        ("home", "coffee"),
        ("coffee", "park"),
        ("park", "coffee"),
        ("coffee", "home"),
    ]


def test_builder_rejects_routes_outside_hard_distance_bounds() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Too long in reality",
            "start": "home",
            "target_distance": "10 km",
            "theme": "coffee",
            "stops": ["coffee"],
            "constraints": {"maximum_distance": "15 km"},
        }
    )
    pois = [
        POI(id="home", name="Home", category="start", latitude=1, longitude=1),
        POI(id="coffee", name="Coffee", category="coffee", latitude=2, longitude=2),
    ]

    with pytest.raises(RouteConstraintViolation, match="exceeds maximum"):
        asyncio.run(DefaultRouteBuilder().build(template, pois, FakeProvider()))


def test_builder_optimizes_stop_order_before_routing() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Optimized coffee",
            "start": "home",
            "loop": False,
            "target_distance": "20 km",
            "theme": "coffee",
            "stops": ["far", "near"],
            "stop_order": "optimized",
        }
    )
    pois = [
        POI(id="home", name="Home", category="start", latitude=0, longitude=0),
        POI(id="far", name="Far", category="coffee", latitude=0, longitude=0.03),
        POI(id="near", name="Near", category="coffee", latitude=0, longitude=0.01),
    ]

    candidate = asyncio.run(DefaultRouteBuilder().build(template, pois, FakeProvider()))

    assert [(stage.from_poi_id, stage.to_poi_id) for stage in candidate.stages] == [
        ("home", "near"),
        ("near", "far"),
    ]


def test_builder_enforces_cooldown_on_returning_routes() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Short cooldown",
            "start": "home",
            "target_distance": "20 km",
            "theme": "coffee",
            "stops": ["coffee"],
            "constraints": {"cooldown_distance": "15 km"},
        }
    )
    pois = [
        POI(id="home", name="Home", category="start", latitude=1, longitude=1),
        POI(id="coffee", name="Coffee", category="coffee", latitude=2, longitude=2),
    ]

    with pytest.raises(RouteConstraintViolation, match="cooldown stage"):
        asyncio.run(DefaultRouteBuilder().build(template, pois, FakeProvider()))
