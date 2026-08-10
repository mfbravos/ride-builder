import asyncio
from itertools import pairwise

import pytest

from ridebuilder.candidates import CandidateGenerationError, DiversifiedCandidateGenerator
from ridebuilder.candidates.diversified import (
    _apply_distance_policy,
    _candidate_rank_key,
    _corridor_extension_plans,
    _corridor_flow_repair_plans,
    _deduplicate_geometry_candidates,
)
from ridebuilder.corridors import VerifiedCorridor
from ridebuilder.geocoding import GeocodingResult
from ridebuilder.models import (
    POI,
    CandidateStrategy,
    Coordinate,
    GeometryQualityMetrics,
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
    def __init__(
        self,
        *,
        geographic_distances: bool = False,
        vary_geometry_by_profile: bool = True,
    ) -> None:
        self.profiles: list[RoutingProfile] = []
        self.geographic_distances = geographic_distances
        self.vary_geometry_by_profile = vary_geometry_by_profile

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
        profile_offset = (
            list(RoutingProfile).index(profile) * 0.0001 if self.vary_geometry_by_profile else 0
        )
        stages = [
            RouteStage(
                from_poi_id=f"point-{index}",
                to_poi_id=f"point-{index + 1}",
                geometry=RouteGeometry(
                    points=[
                        Coordinate(
                            latitude=(
                                start.latitude
                                + (end.latitude - start.latitude) * step / 20
                                + profile_offset * (1 - abs(2 * step / 20 - 1))
                            ),
                            longitude=start.longitude
                            + (end.longitude - start.longitude) * step / 20,
                        )
                        for step in range(21)
                    ]
                ),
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


class MissingGeocodeProvider(CandidateProvider):
    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        del query, limit
        return []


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
    assert all(candidate.quality is not None for candidate in candidates)


def test_fixed_candidates_deduplicate_identical_provider_geometry() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "One honest route",
            "start": "home",
            "target_distance": "30 km",
            "theme": "coffee",
            "stops": ["a", "b"],
            "candidate_count": 3,
        }
    )
    pois = [_poi("home", -122.7, category="start"), _poi("a", -122.69), _poi("b", -122.68)]
    provider = CandidateProvider(vary_geometry_by_profile=False)

    candidates = asyncio.run(DiversifiedCandidateGenerator(provider).generate(template, pois))

    assert len(candidates) == 1
    assert candidates[0].quality is not None
    assert "generated 1 of 3 requested distinct candidates" in candidates[0].notes


def test_corridor_candidate_deduplication_preserves_first_ranked_geometry() -> None:
    first = _route_candidate(30_000, score=90)
    duplicate_stage = first.stages[0].model_copy(
        update={
            "geometry": RouteGeometry(
                points=[
                    first.stages[0].geometry.points[0],
                    Coordinate(latitude=45.55, longitude=-122.65),
                    first.stages[0].geometry.points[1],
                ]
            )
        }
    )
    duplicate = first.model_copy(
        update={"id": "same-geometry", "strategy": "scenic", "stages": [duplicate_stage]}
    )
    distinct = _route_candidate(31_000, score=80).model_copy(
        update={
            "id": "different-geometry",
            "stages": [
                first.stages[0].model_copy(
                    update={
                        "geometry": RouteGeometry(
                            points=[
                                Coordinate(latitude=45.5, longitude=-122.7),
                                Coordinate(latitude=45.55, longitude=-122.62),
                                Coordinate(latitude=45.6, longitude=-122.6),
                            ]
                        )
                    }
                )
            ],
        }
    )

    result = _deduplicate_geometry_candidates([first, duplicate, distinct])

    assert [candidate.id for candidate in result] == [first.id, "different-geometry"]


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


def test_fixed_stop_geocoding_error_names_stop_and_address() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Missing address",
            "start": "home",
            "target_distance": "20 km",
            "theme": "coffee",
            "stops": ["daves"],
            "candidate_count": 1,
        }
    )
    pois = [
        _poi("home", -119.08, category="start"),
        POI(
            id="daves",
            name="Dave's Hot Chicken",
            address="5291 Gosford Rd, Bakersfield, CA 93313",
            category="restaurant",
        ),
    ]

    with pytest.raises(
        CandidateGenerationError,
        match=r"Dave's Hot Chicken.*5291 Gosford Rd.*verified coordinates",
    ):
        asyncio.run(
            DiversifiedCandidateGenerator(MissingGeocodeProvider()).generate(template, pois)
        )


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


def test_balanced_distance_priority_ranks_in_range_candidate_first() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Balanced range",
            "start": "home",
            "target_distance": "30 km",
            "preferred_distance_minimum": "29 km",
            "preferred_distance_maximum": "31 km",
            "theme": "coffee",
            "stops": ["a"],
            "distance_targeting": {"priority": "balanced"},
        }
    )
    in_range = _route_candidate(30_000, score=60)
    higher_quality_but_short = _route_candidate(24_000, score=95)

    ranked = sorted(
        [higher_quality_but_short, in_range],
        key=lambda candidate: _candidate_rank_key(candidate, template),
    )

    assert ranked[0].id == in_range.id


def test_flexible_distance_priority_keeps_score_first() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Flexible range",
            "start": "home",
            "target_distance": "30 km",
            "preferred_distance_minimum": "29 km",
            "preferred_distance_maximum": "31 km",
            "theme": "coffee",
            "stops": ["a"],
            "distance_targeting": {"priority": "flexible"},
        }
    )
    in_range = _route_candidate(30_000, score=60)
    higher_quality_but_short = _route_candidate(24_000, score=95)

    ranked = sorted(
        [in_range, higher_quality_but_short],
        key=lambda candidate: _candidate_rank_key(candidate, template),
    )

    assert ranked[0].id == higher_quality_but_short.id


def test_strict_distance_priority_reports_closest_candidate() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Strict range",
            "start": "home",
            "target_distance": "30 km",
            "preferred_distance_minimum": "29 km",
            "preferred_distance_maximum": "31 km",
            "theme": "coffee",
            "stops": ["a"],
            "distance_targeting": {"priority": "strict"},
        }
    )

    with pytest.raises(CandidateGenerationError, match=r"closest candidate was 14\.91 mi"):
        _apply_distance_policy([_route_candidate(24_000, score=95)], template)


def test_corridor_extension_planner_targets_preferred_band() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Verified extension",
            "start": "home",
            "loop": False,
            "target_distance": "10 km",
            "preferred_distance_minimum": "9 km",
            "preferred_distance_maximum": "11 km",
            "theme": "coffee",
            "stops": ["a"],
            "candidate_count": 1,
            "corridors": {
                "greenway": {
                    "name": "Greenway",
                    "type": "bike_path",
                    "geometry_file": "unused.geojson",
                    "source": "fixture",
                }
            },
            "stages": [
                {
                    "from": "home",
                    "to": "a",
                    "preferred_corridors": ["greenway"],
                }
            ],
        }
    )
    home = _poi("home", 0, category="start")
    destination = _poi("a", 0.03)
    source = _route_candidate(6000, score=80)
    source = source.model_copy(
        update={
            "stages": [
                source.stages[0].model_copy(
                    update={
                        "geometry": RouteGeometry(points=[home.coordinate, destination.coordinate])
                    }
                )
            ]
        }
    )
    line = tuple(Coordinate(latitude=45.5, longitude=-0.03 + index * 0.01) for index in range(10))
    corridor = VerifiedCorridor(
        id="greenway",
        name="Greenway",
        type="bike_path",
        bonus=10,
        source="fixture",
        lines=(line,),
    )

    plans = _corridor_extension_plans(
        template,
        ["home", "a"],
        {"home": home, "a": destination},
        {"greenway": corridor},
        {CandidateStrategy.BIKE_INFRASTRUCTURE: ({}, {})},
        {CandidateStrategy.BIKE_INFRASTRUCTURE: source},
    )

    assert plans
    assert 9000 <= plans[0].estimated_distance_meters <= 11_000
    assert ("home", "a") in plans[0].shaping


def test_flow_repair_replaces_confusing_stage_with_verified_corridor() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Flow repair",
            "start": "home",
            "loop": False,
            "target_distance": "24 km",
            "preferred_distance_minimum": "23 km",
            "preferred_distance_maximum": "25 km",
            "theme": "coffee",
            "stops": ["a"],
            "candidate_count": 1,
        }
    )
    source = _quality_candidate("distance_target", 20_000, low=1, zigzags=6, bike=35)
    alternative = _quality_candidate("bike_infrastructure", 24_000, low=0, zigzags=1, bike=80)
    corridor = VerifiedCorridor(
        id="greenway",
        name="Greenway",
        type="bike_path",
        bonus=10,
        source="fixture",
        lines=(
            (
                Coordinate(latitude=45.5, longitude=-122.7),
                Coordinate(latitude=45.6, longitude=-122.6),
            ),
        ),
    )
    stage_key = ("home", "a")
    shaping = [
        Coordinate(latitude=45.53, longitude=-122.67),
        Coordinate(latitude=45.57, longitude=-122.63),
    ]

    plans = _corridor_flow_repair_plans(
        template,
        {
            CandidateStrategy.DISTANCE_TARGET: ({}, {}),
            CandidateStrategy.BIKE_INFRASTRUCTURE: (
                {stage_key: shaping},
                {stage_key: [corridor]},
            ),
        },
        {
            CandidateStrategy.DISTANCE_TARGET: source,
            CandidateStrategy.BIKE_INFRASTRUCTURE: alternative,
        },
    )

    assert len(plans) == 1
    assert plans[0].source is source
    assert plans[0].estimated_distance_meters == 24_000
    assert plans[0].shaping[stage_key] == shaping


def _route_candidate(distance_meters: float, *, score: float) -> RouteCandidate:
    stage = RouteStage(
        from_poi_id="home",
        to_poi_id="a",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=45.5, longitude=-122.7),
                Coordinate(latitude=45.6, longitude=-122.6),
            ]
        ),
        metrics=RouteMetrics(distance_meters=distance_meters),
    )
    return RouteCandidate(
        id=f"route-{distance_meters:.0f}",
        provider="fixture",
        stages=[stage],
        metrics=stage.metrics,
        score=score,
    )


def _quality_candidate(
    strategy: str, distance_meters: float, *, low: int, zigzags: int, bike: float
) -> RouteCandidate:
    candidate = _route_candidate(distance_meters, score=80)
    quality = GeometryQualityMetrics(
        direct_distance_meters=distance_meters * 0.9,
        detour_ratio=1.1,
        net_progress_ratio=0.9,
        repeated_edge_percent=5,
        loopback_distance_meters=0,
        parallel_return_count=0,
        u_turn_count=0,
        sharp_turn_count=4,
        sharp_turn_density=0.2,
        short_diversion_count=low,
        low_value_short_diversion_count=low,
        zigzag_count=zigzags,
        turns_within_0_2_miles=zigzags,
        rectangular_loop_count=0,
        artificial_detour_count=low + zigzags,
        metadata_coverage_percent=100,
        bike_infrastructure_percent=bike,
    )
    stages = [stage.model_copy(update={"quality": quality}) for stage in candidate.stages]
    return candidate.model_copy(update={"strategy": strategy, "stages": stages, "quality": quality})
