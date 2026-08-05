"""Composable, provider-neutral route scoring strategies."""

from __future__ import annotations

import statistics
from typing import Protocol

from ridebuilder.models import DistancePriority, RideTemplate, RouteCandidate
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
            RoadQualityStrategy(),
            BikePathStrategy(),
            CorridorContinuityStrategy(),
            NavigationSimplicityStrategy(),
            DistanceTargetStrategy(),
            StageBalanceStrategy(),
            RouteCoherenceStrategy(),
            RepetitionStrategy(),
            ArtificialDetourStrategy(),
            ClimbingStrategy(),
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
    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        multiplier = {
            DistancePriority.FLEXIBLE: 1.0,
            DistancePriority.BALANCED: 2.0,
            DistancePriority.STRICT: 4.0,
        }[template.distance_targeting.priority]
        weight = template.route_scoring.distance_target_weight * multiplier
        if weight == 0:
            return None
        target_meters = template.target_distance.kilometers * 1000
        distance = candidate.metrics.distance_meters
        preferred_min = template.preferred_distance_minimum
        preferred_max = template.preferred_distance_maximum
        if preferred_min is not None and preferred_max is not None:
            low = preferred_min.kilometers * 1000
            high = preferred_max.kilometers * 1000
            if low <= distance <= high:
                value = 100.0
            else:
                difference = low - distance if distance < low else distance - high
                value = _clamp(100 - 100 * difference / max(target_meters * 0.2, 1))
        else:
            difference = abs(distance - target_meters)
            value = _clamp(100 * (1 - difference / target_meters))
        return ScoreComponent(
            name="target_distance",
            value=value,
            weight=weight,
            explanation=(
                f"{candidate.metrics.distance_meters / 1000:.1f} km versus "
                f"{target_meters / 1000:.1f} km target; "
                f"{template.distance_targeting.priority.value} distance priority"
            ),
        )


class BikePathStrategy:
    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        weight = template.route_scoring.bike_infrastructure_weight
        value = (
            candidate.quality.bike_infrastructure_percent
            if candidate.quality is not None
            else candidate.metrics.bike_path_percent
        )
        if weight == 0 or not template.constraints.prefer_bike_paths or value is None:
            return None
        return ScoreComponent(
            name="bike_paths",
            value=value,
            weight=weight,
            explanation=(
                f"{value:.1f}% provider-reported or externally verified bicycle "
                "infrastructure/network"
            ),
        )


class RoadQualityStrategy:
    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        weight = template.route_scoring.road_quality_weight
        value = candidate.quality.road_quality_score if candidate.quality is not None else None
        if weight == 0 or value is None:
            return None
        return ScoreComponent(
            name="road_quality",
            value=value,
            weight=weight,
            explanation="distance-weighted score from provider-reported path details",
        )


class CorridorContinuityStrategy:
    """Reward long logical corridors and penalize low-value flow interruptions."""

    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        weight = template.route_scoring.corridor_continuity_weight
        quality = candidate.quality
        if weight == 0 or quality is None:
            return None
        return ScoreComponent(
            name="corridor_continuity",
            value=quality.corridor_continuity_score,
            weight=weight,
            explanation=(
                f"{quality.low_value_short_diversion_count} low-value short diversions; "
                f"{quality.zigzag_count} neighborhood zigzags; "
                f"{quality.turns_within_0_2_miles} closely spaced turns"
            ),
        )


class NavigationSimplicityStrategy:
    """Penalize confusing turn clusters without optimizing for zero turns."""

    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        weight = template.route_scoring.navigation_simplicity_weight
        quality = candidate.quality
        if weight == 0 or quality is None:
            return None
        return ScoreComponent(
            name="navigation_simplicity",
            value=quality.navigation_simplicity_score,
            weight=weight,
            explanation=(
                f"{quality.turn_density_per_mile:.1f} significant turns/mi; "
                f"{quality.turns_within_0_1_miles} turn pairs within 0.1 mi; "
                f"{quality.justified_short_diversion_count} justified short diversions"
            ),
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
    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        weight = template.route_scoring.elevation_weight
        gain = candidate.metrics.elevation_gain_meters
        maximum = template.constraints.maximum_climbing_meters
        if weight == 0 or gain is None or maximum is None:
            return None
        value = (100.0 if gain == 0 else 0.0) if maximum == 0 else _clamp(100 - 40 * gain / maximum)
        return ScoreComponent(
            name="climbing",
            value=value,
            weight=weight,
            explanation=f"{gain:.0f} m elevation gain; {maximum:.0f} m maximum",
        )


class RepetitionStrategy:
    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        weight = template.route_scoring.repeated_roads_weight
        repeated = (
            candidate.quality.repeated_edge_percent
            if candidate.quality is not None
            else candidate.metrics.repeated_roads_percent
        )
        if weight == 0 or repeated is None:
            return None
        return ScoreComponent(
            name="road_variety",
            value=100 - repeated,
            weight=weight,
            explanation=f"{repeated:.1f}% repeated roads",
        )


class StageBalanceStrategy:
    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        weight = template.route_scoring.stage_balance_weight
        distances = [stage.metrics.distance_meters for stage in candidate.stages]
        if weight == 0 or len(distances) < 2 or statistics.fmean(distances) == 0:
            return None
        relative_spread = statistics.pstdev(distances) / statistics.fmean(distances)
        return ScoreComponent(
            name="stage_balance",
            value=_clamp(100 * (1 - relative_spread)),
            weight=weight,
            explanation="rewards similarly sized stages",
        )


class RouteCoherenceStrategy:
    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        weight = template.route_scoring.route_coherence_weight
        quality = candidate.quality
        if weight == 0 or quality is None:
            return None
        corridor_overlap = min(100.0, quality.corridor_overlap_percent or 0.0) / 100
        effective_progress = (
            quality.net_progress_ratio + (1 - quality.net_progress_ratio) * corridor_overlap
        )
        value = _clamp(
            effective_progress * 100 - quality.u_turn_count * 8 - quality.parallel_return_count * 4
        )
        return ScoreComponent(
            name="route_coherence",
            value=value,
            weight=weight,
            explanation=(
                f"net progress {quality.net_progress_ratio:.2f}; "
                f"verified overlap {corridor_overlap * 100:.1f}%; "
                f"{quality.u_turn_count} U-turns; {quality.parallel_return_count} parallel returns"
            ),
        )


class ArtificialDetourStrategy:
    def evaluate(self, candidate: RouteCandidate, template: RideTemplate) -> ScoreComponent | None:
        weight = template.route_scoring.artificial_detours_weight
        quality = candidate.quality
        if weight == 0 or quality is None:
            return None
        corridor_overlap = quality.corridor_overlap_percent or 0.0
        unexplained_fraction = 1 - min(100.0, corridor_overlap) / 100
        detour_penalty = max(0.0, quality.detour_ratio - 1.5) * 15 * unexplained_fraction
        value = _clamp(
            100
            - quality.rectangular_loop_count * 20
            - quality.parallel_return_count * 5
            - quality.u_turn_count * 8
            - detour_penalty
        )
        return ScoreComponent(
            name="artificial_detours",
            value=value,
            weight=weight,
            explanation=(
                f"detour ratio {quality.detour_ratio:.2f}; "
                f"{quality.rectangular_loop_count} rectangular loops; "
                f"{corridor_overlap:.1f}% verified-corridor overlap"
            ),
        )


def _clamp(value: float) -> float:
    return min(100.0, max(0.0, value))
