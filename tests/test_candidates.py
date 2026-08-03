import asyncio
from itertools import pairwise

import pytest

from ridebuilder.candidates import CandidateGenerationError, DiversifiedCandidateGenerator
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
from ridebuilder.optimization import haversine_meters
from ridebuilder.routing import RoutingProfile
from ridebuilder.routing.common import aggregate_metrics


class CandidateProvider:
    def __init__(self, *, geographic_distances: bool = False) -> None:
        self.profiles: list[RoutingProfile] = []
        self.geographic_distances = geographic_distances

    @property
    def name(self) -> str:
        return "candidate-provider"

    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        assert limit == 1
        return [
            GeocodingResult(
                label=query,
                coordinate=Coordinate(latitude=45.5, longitude=-122.5),
            )
        ]

    async def route(
        self,
        points: list[Coordinate],
        constraints: RouteConstraints,
        *,
        profile: RoutingProfile = RoutingProfile.ROAD,
    ) -> RouteCandidate:
        del constraints
        self.profiles.append(profile)
        stages = [
            RouteStage(
                from_poi_id=f"point-{index}",
                to_poi_id=f"point-{index + 1}",
                geometry=RouteGeometry(points=[start, end]),
                metrics=RouteMetrics(
                    distance_meters=(
                        haversine_meters(start, end) * 1.2 if self.geographic_distances else 10_000
                    )
                ),
            )
            for index, (start, end) in enumerate(pairwise(points))
        ]
        metrics = aggregate_metrics([stage.metrics for stage in stages]).model_copy(
            update={"bike_path_percent": 75, "gravel_percent": 10}
        )
        return RouteCandidate(
            id="provider-candidate",
            provider=self.name,
            stages=stages,
            metrics=metrics,
        )


def _poi(
    poi_id: str,
    longitude: float,
    *,
    category: str = "coffee",
    rating: float = 4,
    active: bool = True,
) -> POI:
    return POI(
        id=poi_id,
        name=poi_id,
        category=category,
        latitude=45.5,
        longitude=longitude,
        rating=rating,
        active=active,
    )


def test_automatic_candidate_generation_diversifies_theme_stops_and_scores() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Coffee roulette",
            "start": "home",
            "target_distance": "30 km",
            "theme": "coffee",
            "poi_selection": "automatic",
            "stop_order": "optimized",
            "minimum_stops": 2,
            "candidate_count": 3,
        }
    )
    pois = [
        _poi("home", -122.7, category="start"),
        _poi("a", -122.69, rating=5),
        _poi("b", -122.68, rating=4.5),
        _poi("c", -122.67, rating=4),
        _poi("d", -122.66, rating=3.5),
        _poi("park", -122.65, category="park", rating=5),
        _poi("inactive", -122.64, rating=5, active=False),
    ]
    provider = CandidateProvider()

    candidates = asyncio.run(DiversifiedCandidateGenerator(provider).generate(template, pois))

    assert len(candidates) == 3
    assert len({candidate.id for candidate in candidates}) == 3
    assert all(candidate.score is not None for candidate in candidates)
    assert [candidate.score for candidate in candidates] == sorted(
        [candidate.score for candidate in candidates], reverse=True
    )
    stop_sets = {
        tuple(stage.to_poi_id for stage in candidate.stages[:-1]) for candidate in candidates
    }
    assert len(stop_sets) >= 2
    assert all("park" not in stop_set and "inactive" not in stop_set for stop_set in stop_sets)


def test_fixed_order_candidates_are_diversified_by_routing_profile() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Fixed coffee",
            "start": "home",
            "target_distance": "30 km",
            "theme": "coffee",
            "stops": ["a", "b"],
            "candidate_count": 3,
        }
    )
    pois = [_poi("home", -122.7, category="start"), _poi("a", -122.69), _poi("b", -122.68)]
    provider = CandidateProvider()

    candidates = asyncio.run(DiversifiedCandidateGenerator(provider).generate(template, pois))

    assert len(candidates) == 3
    assert provider.profiles == [
        RoutingProfile.ROAD,
        RoutingProfile.TOURING,
        RoutingProfile.GRAVEL,
    ]
    assert all(candidate.stages[0].to_poi_id == "a" for candidate in candidates)


def test_fixed_order_can_generate_one_prescribed_candidate() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Prescribed coffee route",
            "start": "home",
            "target_distance": "20 km",
            "theme": "coffee",
            "stops": ["a", "b"],
            "candidate_count": 1,
        }
    )
    pois = [_poi("home", -122.7, category="start"), _poi("a", -122.69), _poi("b", -122.68)]
    provider = CandidateProvider()

    candidates = asyncio.run(DiversifiedCandidateGenerator(provider).generate(template, pois))

    assert len(candidates) == 1
    assert provider.profiles == [RoutingProfile.ROAD]


def test_automatic_generation_varies_stop_count_to_approach_target() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Distance-aware coffee",
            "start": "home",
            "target_distance": "18 km",
            "theme": "coffee",
            "poi_selection": "automatic",
            "stop_order": "optimized",
            "minimum_stops": 2,
            "candidate_count": 3,
        }
    )
    pois = [_poi("home", -122.7, category="start")]
    pois.extend(
        _poi(chr(ord("a") + index), -122.69 + index * 0.01, rating=5 - index * 0.1)
        for index in range(6)
    )
    provider = CandidateProvider(geographic_distances=True)

    candidates = asyncio.run(DiversifiedCandidateGenerator(provider).generate(template, pois))

    winner = candidates[0]
    assert abs(winner.metrics.distance_meters - 18_000) < 1_000
    assert len(winner.stages) - 1 > template.minimum_stops
    assert len(provider.profiles) == template.candidate_count
    assert any(note.startswith("pre-route distance estimate:") for note in winner.notes)


def test_automatic_generation_requires_enough_usable_theme_pois() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Not enough coffee",
            "start": "home",
            "target_distance": "30 km",
            "theme": "coffee",
            "poi_selection": "automatic",
            "minimum_stops": 2,
        }
    )
    pois = [_poi("home", -122.7, category="start"), _poi("only", -122.69)]

    with pytest.raises(CandidateGenerationError, match="requires 2"):
        asyncio.run(DiversifiedCandidateGenerator(CandidateProvider()).generate(template, pois))
