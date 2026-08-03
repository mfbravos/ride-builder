"""Composable, provider-neutral route scoring strategies."""

from __future__ import annotations

import statistics
from typing import Protocol

from ridebuilder.models import RideTemplate, RouteCandidate
from ridebuilder.scoring.base import CandidateScore, ScoreComponent


class ScoringStrategy(Protocol):
    """Produce one score component, or skip when its metric is unavailable."""

    def evaluate(
        self, candidate: RouteCandidate, template: RideTemplate
    ) -> ScoreComponent | None: ...


class CompositeRouteScorer:
    """Combine independent scoring strategies with a weighted mean."""

    def __init__(self, strategies: tuple[ScoringStrategy, ...] | None = None) -> None:
        self._strategies = strategies or (
            DistanceTargetStrategy(),
            BikePathStrategy(),
            SurfaceStrategy(),
            ClimbingStrategy(),
            RepetitionStrategy(),
            StageBalanceStrategy(),
        )

    def score(self, candidate: RouteCandidate, template: RideTemplate) -> CandidateScore:
        components = [
            component
            for strategy in self._strategies
            if (component := strategy.evaluate(candidate, template)) is not None
        ]
        if not components:
            raise ValueError("at least one scoring strategy must produce a component")
        total_weight = sum(component.weight for component in components)
        overall = sum(component.value * component.weight for component in components) / total_weight
        return CandidateScore(overall=round(overall, 2), components=components)


class DistanceTargetStrategy:
    weight = 4.0

    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent:
        target_meters = template.target_distance.kilometers * 1000
        difference = abs(candidate.metrics.distance_meters - target_meters)
        value = _clamp(100 * (1 - difference / target_meters))
        return ScoreComponent(
            name="target_distance",
            value=value,
            weight=self.weight,
            explanation=(
                f"{candidate.metrics.distance_meters / 1000:.1f} km versus "
                f"{target_meters / 1000:.1f} km target"
            ),
        )


class BikePathStrategy:
    weight = 1.5

    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        value = candidate.metrics.bike_path_percent
        if not template.constraints.prefer_bike_paths or value is None:
            return None
        return ScoreComponent(
            name="bike_paths",
            value=value,
            weight=self.weight,
            explanation=f"{value:.1f}% bike-path coverage",
        )


class SurfaceStrategy:
    weight = 1.5

    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        gravel = candidate.metrics.gravel_percent
        if gravel is None:
            return None
        maximum = template.constraints.maximum_gravel_percent
        if maximum is not None and gravel > maximum:
            value = _clamp(100 - (gravel - maximum) * 4)
        elif template.constraints.prefer_paved:
            value = 100 - gravel
        else:
            return None
        return ScoreComponent(
            name="surface",
            value=value,
            weight=self.weight,
            explanation=f"{gravel:.1f}% gravel",
        )


class ClimbingStrategy:
    weight = 1.25

    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        gain = candidate.metrics.elevation_gain_meters
        maximum = template.constraints.maximum_climbing_meters
        if gain is None or maximum is None:
            return None
        value = (100.0 if gain == 0 else 0.0) if maximum == 0 else _clamp(100 - 40 * gain / maximum)
        return ScoreComponent(
            name="climbing",
            value=value,
            weight=self.weight,
            explanation=f"{gain:.0f} m elevation gain; {maximum:.0f} m maximum",
        )


class RepetitionStrategy:
    weight = 2.0

    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        del template
        repeated = candidate.metrics.repeated_roads_percent
        if repeated is None:
            return None
        return ScoreComponent(
            name="road_variety",
            value=100 - repeated,
            weight=self.weight,
            explanation=f"{repeated:.1f}% repeated roads",
        )


class StageBalanceStrategy:
    weight = 0.75

    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        del template
        distances = [stage.metrics.distance_meters for stage in candidate.stages]
        if len(distances) < 2 or statistics.fmean(distances) == 0:
            return None
        relative_spread = statistics.pstdev(distances) / statistics.fmean(distances)
        return ScoreComponent(
            name="stage_balance",
            value=_clamp(100 * (1 - relative_spread)),
            weight=self.weight,
            explanation="rewards similarly sized stages",
        )


def _clamp(value: float) -> float:
    return min(100.0, max(0.0, value))
