import pytest

from ridebuilder.models import (
    POI,
    Coordinate,
    RideTemplate,
    RouteCandidate,
    RouteGeometry,
    RouteMetrics,
    RouteStage,
)
from ridebuilder.optimization import NearestNeighborStopOptimizer, OptimizationError
from ridebuilder.scoring import CompositeRouteScorer


def _poi(poi_id: str, longitude: float) -> POI:
    return POI(
        id=poi_id,
        name=poi_id,
        category="coffee",
        latitude=0,
        longitude=longitude,
    )


def _template(**updates: object) -> RideTemplate:
    raw: dict[str, object] = {
        "name": "Scored ride",
        "start": "home",
        "target_distance": "30 km",
        "theme": "coffee",
        "stops": ["a", "b"],
        "constraints": {"maximum_climbing_meters": 1000},
    }
    raw.update(updates)
    return RideTemplate.model_validate(raw)


def _candidate(distance_meters: float) -> RouteCandidate:
    first = RouteStage(
        from_poi_id="home",
        to_poi_id="a",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=0, longitude=0),
                Coordinate(latitude=0, longitude=0.1),
            ]
        ),
        metrics=RouteMetrics(distance_meters=15_000),
    )
    second = first.model_copy(update={"from_poi_id": "a", "to_poi_id": "home"})
    return RouteCandidate(
        id=f"candidate-{distance_meters:.0f}",
        provider="fake",
        stages=[first, second],
        metrics=RouteMetrics(
            distance_meters=distance_meters,
            elevation_gain_meters=500,
            bike_path_percent=80,
            gravel_percent=10,
            repeated_roads_percent=20,
        ),
    )


def test_nearest_neighbor_optimizer_is_deterministic_and_start_aware() -> None:
    template = _template(stop_order="optimized", stops=["far", "near", "middle"])
    start = _poi("home", 0)
    stops = [_poi("far", 0.03), _poi("near", 0.01), _poi("middle", 0.02)]

    result = NearestNeighborStopOptimizer().optimize(template, stops, start=start)

    assert [poi.id for poi in result] == ["near", "middle", "far"]


def test_optimizer_rejects_ungeocoded_stops() -> None:
    template = _template(stops=["a"])
    start = _poi("home", 0)
    stop = POI(id="a", name="A", category="coffee")

    with pytest.raises(OptimizationError, match="must be geocoded"):
        NearestNeighborStopOptimizer().optimize(template, [stop], start=start)


def test_composite_scorer_uses_available_metrics_and_rewards_target_fit() -> None:
    scorer = CompositeRouteScorer()
    template = _template()

    exact = scorer.score(_candidate(30_000), template)
    off_target = scorer.score(_candidate(45_000), template)

    assert exact.overall > off_target.overall
    target = next(
        component for component in exact.components if component.name == "target_distance"
    )
    assert target.value == pytest.approx(100)
    assert {component.name for component in exact.components} == {
        "target_distance",
        "bike_paths",
        "climbing",
        "road_variety",
        "stage_balance",
    }


def test_composite_scorer_skips_metrics_the_provider_did_not_supply() -> None:
    candidate = _candidate(30_000).model_copy(
        update={"metrics": RouteMetrics(distance_meters=30_000)}
    )

    score = CompositeRouteScorer().score(candidate, _template())

    assert {component.name for component in score.components} == {
        "target_distance",
        "stage_balance",
    }


def test_distance_priority_changes_target_component_weight() -> None:
    scorer = CompositeRouteScorer()
    common = {
        "preferred_distance_minimum": "27 km",
        "preferred_distance_maximum": "33 km",
    }
    flexible = scorer.score(
        _candidate(30_000),
        _template(**common, distance_targeting={"priority": "flexible"}),
    )
    balanced = scorer.score(
        _candidate(30_000),
        _template(**common, distance_targeting={"priority": "balanced"}),
    )
    strict = scorer.score(
        _candidate(30_000),
        _template(**common, distance_targeting={"priority": "strict"}),
    )

    weights = [
        next(
            component.weight
            for component in score.components
            if component.name == "target_distance"
        )
        for score in (flexible, balanced, strict)
    ]
    assert weights == pytest.approx([0.08, 0.16, 0.32])
