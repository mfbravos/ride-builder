"""Deterministic selection and diversification of route candidates."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from itertools import combinations, pairwise, permutations

from ridebuilder.corridors import (
    CorridorError,
    VerifiedCorridor,
    load_corridors,
    select_corridor_waypoints,
    select_full_corridor_waypoints,
    select_targeted_corridor_extension,
)
from ridebuilder.geometry import route_candidate_geometry_equivalent
from ridebuilder.models import (
    POI,
    CandidateStrategy,
    Coordinate,
    DistancePriority,
    POISelection,
    RideTemplate,
    RouteCandidate,
    RouteStage,
    RouteWaypoint,
    StagePreference,
    StopOrder,
)
from ridebuilder.optimization import (
    NearestNeighborStopOptimizer,
    OptimizationError,
    StopOptimizer,
    haversine_meters,
)
from ridebuilder.providers import NoRouteError
from ridebuilder.quality import RouteQualityViolation, analyze_candidate
from ridebuilder.route_builder import DefaultRouteBuilder, RouteBuildError
from ridebuilder.routing import RoutingProfile, RoutingProvider
from ridebuilder.scoring import CompositeRouteScorer, RouteScorer


class CandidateGenerationError(RuntimeError):
    """No usable candidate set can be generated from the supplied POIs."""


_SAFE_EXTENSION_TYPES = {"bike_path", "bike_lane", "scenic_bikeway"}


@dataclass(frozen=True)
class _ExtensionOption:
    stage: tuple[str, str]
    corridor: VerifiedCorridor
    waypoints: tuple[Coordinate, ...]
    estimated_stage_distance_meters: float
    added_distance_meters: float


@dataclass(frozen=True)
class _ExtensionPlan:
    label: str
    shaping: dict[tuple[str, str], list[Coordinate]]
    selected: dict[tuple[str, str], list[VerifiedCorridor]]
    source: RouteCandidate
    estimated_distance_meters: float


class DiversifiedCandidateGenerator:
    """Select stops, vary order/profile, build routes, and rank them by score."""

    def __init__(
        self,
        provider: RoutingProvider,
        *,
        builder: DefaultRouteBuilder | None = None,
        optimizer: StopOptimizer | None = None,
        scorer: RouteScorer | None = None,
        profiles: tuple[RoutingProfile, ...] = (
            RoutingProfile.ROAD,
            RoutingProfile.TOURING,
            RoutingProfile.GRAVEL,
            RoutingProfile.MOUNTAIN,
        ),
        distance_factor: float = 1.2,
    ) -> None:
        if not profiles:
            raise ValueError("at least one routing profile is required")
        if len(set(profiles)) != len(profiles):
            raise ValueError("routing profiles must be unique")
        if not 1 <= distance_factor <= 3:
            raise ValueError("distance_factor must be between 1 and 3")
        self._provider = provider
        self._optimizer = optimizer or NearestNeighborStopOptimizer()
        self._builder = builder or DefaultRouteBuilder(self._optimizer)
        self._scorer = scorer or CompositeRouteScorer()
        self._profiles = profiles
        self._distance_factor = distance_factor

    async def generate(self, template: RideTemplate, pois: list[POI]) -> list[RouteCandidate]:
        poi_by_id = _index_pois(pois)
        start = poi_by_id.get(template.start)
        if start is None:
            raise CandidateGenerationError(f"missing start POI: {template.start}")
        resolved_start = await self._resolve(start)
        if resolved_start is None:
            raise CandidateGenerationError(_geocoding_failure("start POI", start))

        if template.poi_selection is POISelection.FIXED:
            selected = await self._fixed_stops(template, poi_by_id)
            base_orders = [self._order(template, resolved_start, selected)]
        else:
            selected = await self._automatic_pool(template, pois)
            base_orders = self._automatic_selections(template, resolved_start, selected)

        orders: list[list[POI]] = []
        seen_orders: set[tuple[str, ...]] = set()
        for base_order in base_orders:
            variations = (
                [base_order]
                if template.poi_selection is POISelection.AUTOMATIC
                else (
                    _order_variations(base_order)
                    if template.stop_order is StopOrder.OPTIMIZED
                    else [base_order]
                )
            )
            for variation in variations:
                signature = tuple(poi.id for poi in variation)
                if signature not in seen_orders:
                    orders.append(variation)
                    seen_orders.add(signature)

        selected_by_id = {poi.id: poi for order in orders for poi in order}
        resolved_pois = [resolved_start, *selected_by_id.values()]
        if template.poi_selection is POISelection.FIXED and template.corridors and template.stages:
            return await self._corridor_candidates(
                template, resolved_start, orders[0], resolved_pois
            )
        specifications = [(order, profile) for profile in self._profiles for order in orders]
        candidates: list[RouteCandidate] = []
        seen_geometry: list[RouteCandidate] = []
        failures: list[str] = []
        for order, profile in specifications:
            if len(candidates) >= template.candidate_count:
                break
            variant = template.model_copy(
                update={
                    "poi_selection": POISelection.FIXED,
                    "stop_order": StopOrder.FIXED,
                    "stops": [poi.id for poi in order],
                }
            )
            try:
                candidate = await self._builder.build(
                    variant, resolved_pois, self._provider, profile=profile
                )
                candidate = analyze_candidate(candidate, template)
            except (NoRouteError, RouteBuildError, RouteQualityViolation) as exc:
                failures.append(str(exc))
                continue
            if any(
                route_candidate_geometry_equivalent(candidate, existing)
                for existing in seen_geometry
            ):
                continue
            seen_geometry.append(candidate)
            score = self._scorer.score(candidate, template)
            notes = [
                *candidate.notes,
                f"routing profile: {profile.value}",
                f"stop order: {', '.join(poi.id for poi in order)}",
            ]
            if template.poi_selection is POISelection.AUTOMATIC:
                estimate = self._estimated_distance(template, resolved_start, order)
                notes.append(f"pre-route distance estimate: {estimate / 1000:.1f} km")
            candidates.append(
                candidate.model_copy(
                    update={
                        "id": _candidate_id(candidate, order, profile),
                        "name": template.name,
                        "score": score.overall,
                        "score_components": score.components,
                        "waypoints": _route_waypoints(template, resolved_start, order),
                        "notes": list(dict.fromkeys(notes)),
                    }
                )
            )

        if not candidates:
            detail = f"; first failure: {failures[0]}" if failures else ""
            raise CandidateGenerationError(f"no route candidates could be generated{detail}")
        candidates = _apply_distance_policy(candidates, template)
        candidates.sort(key=lambda candidate: _candidate_rank_key(candidate, template))
        if len(candidates) < template.candidate_count:
            note = (
                f"generated {len(candidates)} of {template.candidate_count} requested "
                "distinct candidates"
            )
            candidates = [
                candidate.model_copy(update={"notes": [*candidate.notes, note]})
                for candidate in candidates
            ]
        return candidates

    async def _corridor_candidates(
        self,
        template: RideTemplate,
        start: POI,
        order: list[POI],
        resolved_pois: list[POI],
    ) -> list[RouteCandidate]:
        try:
            corridors = load_corridors(template)
        except CorridorError as exc:
            raise CandidateGenerationError(str(exc)) from exc
        strategies = template.candidate_strategies[: template.candidate_count]
        if len(strategies) < template.candidate_count:
            raise CandidateGenerationError(
                f"configured {len(strategies)} strategies for {template.candidate_count} candidates"
            )
        poi_by_id = {poi.id: poi for poi in resolved_pois}
        route_ids = [template.start, *[poi.id for poi in order]]
        if template.loop:
            route_ids.append(template.start)
        elif template.out_and_back:
            route_ids.extend(reversed(route_ids[:-1]))
        candidates: list[RouteCandidate] = []
        base_candidates: dict[CandidateStrategy, RouteCandidate] = {}
        base_plans: dict[
            CandidateStrategy,
            tuple[
                dict[tuple[str, str], list[Coordinate]],
                dict[tuple[str, str], list[VerifiedCorridor]],
            ],
        ] = {}
        failures: list[str] = []
        for strategy in strategies:
            shaping, selected = _corridor_plan(template, strategy, route_ids, poi_by_id, corridors)
            base_plans[strategy] = (shaping, selected)
            try:
                candidate = await self._build_corridor_plan(
                    template,
                    start,
                    order,
                    resolved_pois,
                    strategy.value,
                    shaping,
                    selected,
                )
                candidates.append(candidate)
                base_candidates[strategy] = candidate
            except (NoRouteError, RouteBuildError, RouteQualityViolation) as exc:
                failures.append(f"{strategy.value}: {exc}")
        if not candidates:
            detail = f"; first failure: {failures[0]}" if failures else ""
            raise CandidateGenerationError(f"no quality-compliant candidates generated{detail}")

        targeting = template.distance_targeting
        if targeting.priority is not DistancePriority.FLEXIBLE:
            for plan in _corridor_flow_repair_plans(
                template,
                base_plans,
                base_candidates,
            ):
                try:
                    candidate = await self._build_corridor_plan(
                        template,
                        start,
                        order,
                        resolved_pois,
                        plan.label,
                        plan.shaping,
                        plan.selected,
                    )
                    if _extension_is_safe(candidate, plan.source, template):
                        candidates.append(candidate)
                    else:
                        failures.append(f"{plan.label}: failed flow-repair safety gate")
                except (NoRouteError, RouteBuildError, RouteQualityViolation) as exc:
                    failures.append(f"{plan.label}: {exc}")
        if (
            targeting.priority is not DistancePriority.FLEXIBLE
            and targeting.extension_candidate_limit > 0
            and not any(_inside_preferred_range(candidate, template) for candidate in candidates)
        ):
            plans = _corridor_extension_plans(
                template,
                route_ids,
                poi_by_id,
                corridors,
                base_plans,
                base_candidates,
            )
            for plan in plans:
                try:
                    candidate = await self._build_corridor_plan(
                        template,
                        start,
                        order,
                        resolved_pois,
                        plan.label,
                        plan.shaping,
                        plan.selected,
                    )
                    if _extension_is_safe(candidate, plan.source, template):
                        candidates.append(candidate)
                    else:
                        failures.append(f"{plan.label}: failed distance-extension safety gate")
                except (NoRouteError, RouteBuildError, RouteQualityViolation) as exc:
                    failures.append(f"{plan.label}: {exc}")

        candidates = _apply_distance_policy(candidates, template)
        candidates.sort(key=lambda candidate: _candidate_rank_key(candidate, template))
        candidates = _deduplicate_geometry_candidates(candidates)
        candidates = candidates[: template.candidate_count]
        if len(candidates) < template.candidate_count:
            note = (
                f"generated {len(candidates)} of {template.candidate_count} requested "
                "distinct quality-compliant candidates"
            )
            candidates = [
                candidate.model_copy(update={"notes": [*candidate.notes, note]})
                for candidate in candidates
            ]
        return candidates

    async def _build_corridor_plan(
        self,
        template: RideTemplate,
        start: POI,
        order: list[POI],
        resolved_pois: list[POI],
        label: str,
        shaping: dict[tuple[str, str], list[Coordinate]],
        selected: dict[tuple[str, str], list[VerifiedCorridor]],
    ) -> RouteCandidate:
        candidate = await self._builder.build(
            template,
            resolved_pois,
            self._provider,
            profile=RoutingProfile.ROAD,
            stage_waypoints=shaping,
        )
        selected_ids = list(
            dict.fromkeys(
                corridor.id for stage_corridors in selected.values() for corridor in stage_corridors
            )
        )
        candidate = candidate.model_copy(
            update={
                "id": _strategy_candidate_id(candidate, label, shaping),
                "name": template.name,
                "strategy": label,
                "waypoints": _route_waypoints(template, start, order),
                "notes": [
                    *candidate.notes,
                    f"candidate strategy: {label}",
                    "selected corridors: " + (", ".join(selected_ids) or "none"),
                    f"fixed stop order: {', '.join(poi.id for poi in order)}",
                ],
            }
        )
        candidate = analyze_candidate(candidate, template, selected)
        score = self._scorer.score(candidate, template)
        return candidate.model_copy(
            update={"score": score.overall, "score_components": score.components}
        )

    async def _fixed_stops(self, template: RideTemplate, poi_by_id: dict[str, POI]) -> list[POI]:
        missing = [poi_id for poi_id in template.stops if poi_id not in poi_by_id]
        if missing:
            raise CandidateGenerationError(
                f"missing fixed POIs: {', '.join(dict.fromkeys(missing))}"
            )
        resolved: list[POI] = []
        for poi_id in template.stops:
            poi = poi_by_id[poi_id]
            if not poi.active:
                raise CandidateGenerationError(f"fixed POI is inactive: {poi.id}")
            resolved_poi = await self._resolve(poi)
            if resolved_poi is None:
                raise CandidateGenerationError(_geocoding_failure("fixed POI", poi))
            resolved.append(resolved_poi)
        return resolved

    async def _automatic_pool(self, template: RideTemplate, pois: list[POI]) -> list[POI]:
        eligible = [
            poi
            for poi in pois
            if poi.id != template.start and poi.active and _matches_theme(poi, template.theme)
        ]
        resolved: list[POI] = []
        for poi in eligible:
            resolved_poi = await self._resolve(poi)
            if resolved_poi is not None:
                resolved.append(resolved_poi)
        minimum = template.minimum_stops
        if minimum is None or len(resolved) < minimum:
            raise CandidateGenerationError(
                f"theme '{template.theme}' has {len(resolved)} usable POIs; requires {minimum or 1}"
            )
        return resolved

    def _automatic_selections(
        self, template: RideTemplate, start: POI, pool: list[POI]
    ) -> list[list[POI]]:
        minimum = template.minimum_stops
        if minimum is None:
            raise CandidateGenerationError("automatic selection requires minimum_stops")
        start_coordinate = start.coordinate
        if start_coordinate is None:
            raise CandidateGenerationError("start POI is not geocoded")
        ranked = sorted(
            pool,
            key=lambda poi: (
                -(poi.rating if poi.rating is not None else -1),
                _distance_from(start_coordinate, poi),
                poi.id,
            ),
        )
        selection_limit = max(template.candidate_count * 4, 12)
        plans: list[tuple[tuple[float, float, tuple[str, ...]], list[POI]]] = []
        seen: set[tuple[str, ...]] = set()
        target_meters = template.target_distance.kilometers * 1000
        for order in _candidate_orders(ranked, minimum, selection_limit, start_coordinate):
            signature = tuple(poi.id for poi in order)
            if template.loop:
                reverse_signature = tuple(reversed(signature))
                canonical = min(signature, reverse_signature)
                if canonical in seen:
                    continue
                seen.add(canonical)
            elif signature in seen:
                continue
            else:
                seen.add(signature)
            estimated_distance = self._estimated_distance(template, start, order)
            average_rating = sum(poi.rating or 0 for poi in order) / len(order)
            key = (abs(estimated_distance - target_meters), -average_rating, signature)
            plans.append((key, list(order)))
            if len(plans) > selection_limit * 4:
                plans.sort(key=lambda item: item[0])
                del plans[selection_limit * 2 :]
        plans.sort(key=lambda item: item[0])
        return [order for _, order in plans[:selection_limit]]

    def _estimated_distance(
        self, template: RideTemplate, start: POI, stops: Sequence[POI]
    ) -> float:
        coordinates = [_required_coordinate(start), *[_required_coordinate(poi) for poi in stops]]
        distance = sum(haversine_meters(first, second) for first, second in pairwise(coordinates))
        if template.loop:
            distance += haversine_meters(coordinates[-1], coordinates[0])
        elif template.out_and_back:
            distance *= 2
        return distance * self._distance_factor

    def _order(self, template: RideTemplate, start: POI, stops: list[POI]) -> list[POI]:
        if template.stop_order is StopOrder.FIXED:
            return list(stops)
        try:
            return self._optimizer.optimize(template, stops, start=start)
        except OptimizationError as exc:
            raise CandidateGenerationError(f"could not optimize stops: {exc}") from exc

    async def _resolve(self, poi: POI) -> POI | None:
        if poi.coordinate is not None:
            return poi
        results = await self._provider.geocode(poi.address or poi.name, limit=1)
        if not results:
            return None
        coordinate = results[0].coordinate
        return poi.model_copy(
            update={"latitude": coordinate.latitude, "longitude": coordinate.longitude}
        )


def _index_pois(pois: list[POI]) -> dict[str, POI]:
    indexed: dict[str, POI] = {}
    for poi in pois:
        if poi.id in indexed:
            raise CandidateGenerationError(f"duplicate POI ID: {poi.id}")
        indexed[poi.id] = poi
    return indexed


def _geocoding_failure(kind: str, poi: POI) -> str:
    query = poi.address or poi.name
    return (
        f"could not geocode {kind} '{poi.name}' ({poi.id}) from {query!r}; "
        "check the street address or load a saved ride with verified coordinates"
    )


def _matches_theme(poi: POI, theme: str) -> bool:
    theme_key = _key(theme)
    return theme_key == _key(poi.category) or theme_key in {_key(tag) for tag in poi.tags}


def _key(value: str) -> str:
    return value.casefold().replace("-", "_").replace(" ", "_")


def _distance_from(start: Coordinate, poi: POI) -> float:
    if poi.coordinate is None:
        return float("inf")
    return haversine_meters(start, poi.coordinate)


def _candidate_orders(
    ranked: list[POI],
    minimum: int,
    selection_limit: int,
    start: Coordinate,
) -> Iterable[tuple[POI, ...]]:
    if len(ranked) <= 8:
        for stop_count in range(minimum, len(ranked) + 1):
            yield from permutations(ranked, stop_count)
        return

    maximum_offsets = min(len(ranked), selection_limit)
    by_distance = sorted(
        ranked,
        key=lambda poi: (_distance_from(start, poi), poi.id),
    )
    for stop_count in range(minimum, len(ranked) + 1):
        for source in (ranked, list(reversed(ranked)), by_distance, list(reversed(by_distance))):
            for offset in range(maximum_offsets):
                rotated = [*source[offset:], *source[:offset]]
                yield tuple(rotated[:stop_count])


def _required_coordinate(poi: POI) -> Coordinate:
    coordinate = poi.coordinate
    if coordinate is None:
        raise CandidateGenerationError(f"POI '{poi.id}' is not geocoded")
    return coordinate


def _order_variations(order: list[POI]) -> list[list[POI]]:
    if len(order) < 2:
        return [order]
    variations = [order, list(reversed(order))]
    variations.extend([*order[offset:], *order[:offset]] for offset in range(1, len(order)))
    return variations


def _candidate_id(candidate: RouteCandidate, order: list[POI], profile: RoutingProfile) -> str:
    signature = "|".join([candidate.id, profile.value, *[poi.id for poi in order]])
    digest = hashlib.sha256(signature.encode()).hexdigest()[:10]
    return f"{candidate.id}-{profile.value}-{digest}"


def _corridor_plan(
    template: RideTemplate,
    strategy: CandidateStrategy,
    route_ids: list[str],
    pois: dict[str, POI],
    corridors: dict[str, VerifiedCorridor],
) -> tuple[
    dict[tuple[str, str], list[Coordinate]],
    dict[tuple[str, str], list[VerifiedCorridor]],
]:
    strategy_rules: dict[CandidateStrategy, tuple[set[str], int, float]] = {
        CandidateStrategy.BALANCED: (
            {"bike_path", "bike_lane", "scenic_road", "scenic_bikeway", "residential"},
            1,
            1.9,
        ),
        CandidateStrategy.BIKE_INFRASTRUCTURE: ({"bike_path", "bike_lane"}, 3, 3.0),
        CandidateStrategy.SCENIC: (
            {"scenic_road", "scenic_bikeway", "bike_path", "bike_lane"},
            3,
            2.6,
        ),
        CandidateStrategy.LOW_STRESS: ({"residential", "bike_lane"}, 2, 2.1),
        CandidateStrategy.DISTANCE_TARGET: (
            {"bike_path", "bike_lane", "scenic_road", "scenic_bikeway", "residential"},
            4,
            4.0,
        ),
    }
    allowed_types, point_count, maximum_ratio = strategy_rules[strategy]
    preferences: dict[tuple[str, str], list[StagePreference]] = {}
    for stage in template.stages:
        preferences.setdefault((stage.from_poi_id, stage.to_poi_id), []).append(stage)
    shaping: dict[tuple[str, str], list[Coordinate]] = {}
    selected: dict[tuple[str, str], list[VerifiedCorridor]] = {}
    for from_id, to_id in pairwise(route_ids):
        start = _required_coordinate(pois[from_id])
        end = _required_coordinate(pois[to_id])
        for preference in preferences.get((from_id, to_id), []):
            if (
                preference.candidate_strategies is not None
                and strategy not in preference.candidate_strategies
            ):
                continue
            for corridor_id in preference.preferred_corridors:
                corridor = corridors[corridor_id]
                if corridor.type not in allowed_types:
                    continue
                stage_point_count = (
                    point_count
                    if preference.maximum_shaping_points is None
                    else min(point_count, preference.maximum_shaping_points)
                )
                if preference.distance_extension:
                    choice = select_full_corridor_waypoints(
                        corridor,
                        start,
                        end,
                        maximum_points=max(2, stage_point_count),
                        maximum_detour_ratio=preference.maximum_extension_ratio,
                    )
                else:
                    choice = select_corridor_waypoints(
                        corridor,
                        start,
                        end,
                        maximum_points=stage_point_count,
                        maximum_detour_ratio=maximum_ratio,
                    )
                if choice is None:
                    continue
                waypoints, _ = choice
                shaping[(from_id, to_id)] = waypoints
                selected[(from_id, to_id)] = [corridor]
                break
            if (from_id, to_id) in shaping:
                break
    return shaping, selected


def _corridor_flow_repair_plans(
    template: RideTemplate,
    base_plans: dict[
        CandidateStrategy,
        tuple[
            dict[tuple[str, str], list[Coordinate]],
            dict[tuple[str, str], list[VerifiedCorridor]],
        ],
    ],
    base_candidates: dict[CandidateStrategy, RouteCandidate],
) -> list[_ExtensionPlan]:
    """Replace confusing stages with cleaner verified-corridor stages from other candidates."""

    target = template.target_distance.kilometers * 1000
    maximum = (
        template.constraints.maximum_distance.kilometers * 1000
        if template.constraints.maximum_distance is not None
        else float("inf")
    )
    source_order = (
        CandidateStrategy.DISTANCE_TARGET,
        CandidateStrategy.BIKE_INFRASTRUCTURE,
        CandidateStrategy.BALANCED,
        CandidateStrategy.SCENIC,
        CandidateStrategy.LOW_STRESS,
    )
    ranked: list[tuple[tuple[float, float, str], _ExtensionPlan]] = []
    seen: set[tuple[tuple[str, str, tuple[tuple[float, float], ...]], ...]] = set()
    for source_strategy in source_order:
        source = base_candidates.get(source_strategy)
        source_plan = base_plans.get(source_strategy)
        if source is None or source_plan is None:
            continue
        shaping = {stage: list(points) for stage, points in source_plan[0].items()}
        selected = {
            stage: list(stage_corridors) for stage, stage_corridors in source_plan[1].items()
        }
        estimated = source.metrics.distance_meters
        improvements = 0
        for source_stage in source.stages:
            stage_key = (source_stage.from_poi_id, source_stage.to_poi_id)
            source_cost = _stage_navigation_cost(source_stage)
            source_quality = source_stage.quality
            if source_quality is None or (
                source_quality.low_value_short_diversion_count
                <= template.distance_targeting.maximum_low_value_short_diversions
                and source_quality.zigzag_count
                < max(3, template.distance_targeting.maximum_zigzags // 3)
            ):
                continue
            alternatives: list[
                tuple[
                    tuple[int, int, int, float],
                    RouteCandidate,
                    dict[tuple[str, str], list[Coordinate]],
                    dict[tuple[str, str], list[VerifiedCorridor]],
                ]
            ] = []
            for alternative_strategy, alternative in base_candidates.items():
                if alternative_strategy is source_strategy:
                    continue
                alternative_plan = base_plans.get(alternative_strategy)
                if alternative_plan is None:
                    continue
                alternative_stage = next(
                    (
                        stage
                        for stage in alternative.stages
                        if (stage.from_poi_id, stage.to_poi_id) == stage_key
                    ),
                    None,
                )
                stage_corridors = alternative_plan[1].get(stage_key, [])
                if alternative_stage is None or not any(
                    corridor.type in _SAFE_EXTENSION_TYPES for corridor in stage_corridors
                ):
                    continue
                alternative_cost = _stage_navigation_cost(alternative_stage)
                if alternative_cost >= source_cost:
                    continue
                alternatives.append(
                    (alternative_cost, alternative, alternative_plan[0], alternative_plan[1])
                )
            if not alternatives:
                continue
            _, alternative, alternative_shaping, alternative_selected = min(
                alternatives,
                key=lambda item: (
                    item[0],
                    abs(
                        estimated
                        - source_stage.metrics.distance_meters
                        + _candidate_stage(item[1], stage_key).metrics.distance_meters
                        - target
                    ),
                    item[1].id,
                ),
            )
            alternative_stage = _candidate_stage(alternative, stage_key)
            if stage_key in alternative_shaping:
                shaping[stage_key] = list(alternative_shaping[stage_key])
            else:
                shaping.pop(stage_key, None)
            if stage_key in alternative_selected:
                selected[stage_key] = list(alternative_selected[stage_key])
            else:
                selected.pop(stage_key, None)
            estimated += (
                alternative_stage.metrics.distance_meters - source_stage.metrics.distance_meters
            )
            improvements += 1
        if improvements == 0 or estimated > maximum:
            continue
        signature = _shaping_signature(shaping)
        if signature in seen:
            continue
        seen.add(signature)
        label = f"corridor_flow_repair_{source_strategy.value}"
        repair_plan = _ExtensionPlan(
            label=label,
            shaping=shaping,
            selected=selected,
            source=source,
            estimated_distance_meters=estimated,
        )
        ranked.append(
            (
                (_distance_band_gap(estimated, template), abs(estimated - target), label),
                repair_plan,
            )
        )
    ranked.sort(key=lambda item: item[0])
    return [plan for _, plan in ranked[:2]]


def _stage_navigation_cost(stage: RouteStage) -> tuple[int, int, int, float]:
    quality = stage.quality
    if quality is None:
        return (1_000_000, 1_000_000, 1_000_000, float("inf"))
    return (
        quality.low_value_short_diversion_count,
        quality.zigzag_count,
        quality.turns_within_0_2_miles,
        -quality.bike_infrastructure_percent
        if quality.bike_infrastructure_percent is not None
        else 0,
    )


def _candidate_stage(candidate: RouteCandidate, stage_key: tuple[str, str]) -> RouteStage:
    return next(
        stage for stage in candidate.stages if (stage.from_poi_id, stage.to_poi_id) == stage_key
    )


def _corridor_extension_plans(
    template: RideTemplate,
    route_ids: list[str],
    pois: dict[str, POI],
    corridors: dict[str, VerifiedCorridor],
    base_plans: dict[
        CandidateStrategy,
        tuple[
            dict[tuple[str, str], list[Coordinate]],
            dict[tuple[str, str], list[VerifiedCorridor]],
        ],
    ],
    base_candidates: dict[CandidateStrategy, RouteCandidate],
) -> list[_ExtensionPlan]:
    preferred_minimum = template.preferred_distance_minimum
    preferred_maximum = template.preferred_distance_maximum
    if preferred_minimum is None or preferred_maximum is None:
        return []
    target_meters = template.target_distance.kilometers * 1000
    minimum_added = template.distance_targeting.minimum_extension_miles * 1609.344
    source_order = (
        CandidateStrategy.BIKE_INFRASTRUCTURE,
        CandidateStrategy.DISTANCE_TARGET,
        CandidateStrategy.BALANCED,
        CandidateStrategy.SCENIC,
        CandidateStrategy.LOW_STRESS,
    )
    ranked_plans: list[tuple[tuple[float, float, int, str], _ExtensionPlan]] = []
    seen: set[tuple[tuple[str, str, tuple[tuple[float, float], ...]], ...]] = set()
    for strategy in source_order:
        source = base_candidates.get(strategy)
        base_plan = base_plans.get(strategy)
        if source is None or base_plan is None or source.metrics.distance_meters >= target_meters:
            continue
        options = _extension_options(
            template,
            route_ids,
            pois,
            corridors,
            source,
            base_plan[0],
        )
        maximum = min(template.distance_targeting.maximum_extension_corridors, len(options))
        for count in range(1, maximum + 1):
            for chosen in combinations(options, count):
                stages = [option.stage for option in chosen]
                corridor_ids = [option.corridor.id for option in chosen]
                if len(stages) != len(set(stages)) or len(corridor_ids) != len(set(corridor_ids)):
                    continue
                estimated = source.metrics.distance_meters + sum(
                    option.added_distance_meters for option in chosen
                )
                if estimated - source.metrics.distance_meters < minimum_added:
                    continue
                if estimated > preferred_maximum.kilometers * 1000 * 1.2:
                    continue
                shaping = {stage: list(points) for stage, points in base_plan[0].items()}
                selected = {
                    stage: list(stage_corridors) for stage, stage_corridors in base_plan[1].items()
                }
                for option in chosen:
                    shaping[option.stage] = list(option.waypoints)
                    selected[option.stage] = [option.corridor]
                signature = _shaping_signature(shaping)
                if signature in seen:
                    continue
                seen.add(signature)
                gap = _distance_band_gap(estimated, template)
                corridor_label = "-".join(option.corridor.id for option in chosen)
                label = f"corridor_extension_{strategy.value}_{corridor_label}"
                plan = _ExtensionPlan(
                    label=label,
                    shaping=shaping,
                    selected=selected,
                    source=source,
                    estimated_distance_meters=estimated,
                )
                ranked_plans.append(
                    (
                        (gap, abs(estimated - target_meters), count, label),
                        plan,
                    )
                )
    ranked_plans.sort(key=lambda item: item[0])
    limit = template.distance_targeting.extension_candidate_limit
    return [plan for _, plan in ranked_plans[:limit]]


def _extension_options(
    template: RideTemplate,
    route_ids: list[str],
    pois: dict[str, POI],
    corridors: dict[str, VerifiedCorridor],
    source: RouteCandidate,
    base_shaping: dict[tuple[str, str], list[Coordinate]],
) -> list[_ExtensionOption]:
    target_meters = template.target_distance.kilometers * 1000
    desired_added = max(0.0, target_meters - source.metrics.distance_meters)
    minimum_added = template.distance_targeting.minimum_extension_miles * 1609.344
    stages = {(stage.from_poi_id, stage.to_poi_id): stage for stage in source.stages}
    preferences: dict[tuple[str, str], list[StagePreference]] = {}
    for preference in template.stages:
        preferences.setdefault((preference.from_poi_id, preference.to_poi_id), []).append(
            preference
        )
    options: list[_ExtensionOption] = []
    for stage_key in pairwise(route_ids):
        source_stage = stages.get(stage_key)
        if source_stage is None:
            continue
        start = _required_coordinate(pois[stage_key[0]])
        end = _required_coordinate(pois[stage_key[1]])
        for preference in preferences.get(stage_key, []):
            for corridor_id in preference.preferred_corridors:
                corridor = corridors[corridor_id]
                if corridor.type not in _SAFE_EXTENSION_TYPES:
                    continue
                maximum_points = max(2, min(preference.maximum_shaping_points or 4, 4))
                choice = select_targeted_corridor_extension(
                    corridor,
                    start,
                    end,
                    target_stage_distance_meters=(
                        source_stage.metrics.distance_meters + desired_added
                    ),
                    maximum_points=maximum_points,
                    maximum_detour_ratio=template.distance_targeting.maximum_extension_ratio,
                )
                if choice is None:
                    continue
                waypoints, _, estimated_stage_distance = choice
                added = estimated_stage_distance - source_stage.metrics.distance_meters
                if added < minimum_added:
                    continue
                if _coordinate_signature(waypoints) == _coordinate_signature(
                    base_shaping.get(stage_key, [])
                ):
                    continue
                options.append(
                    _ExtensionOption(
                        stage=stage_key,
                        corridor=corridor,
                        waypoints=tuple(waypoints),
                        estimated_stage_distance_meters=estimated_stage_distance,
                        added_distance_meters=added,
                    )
                )
    options.sort(
        key=lambda option: (
            abs(option.added_distance_meters - desired_added),
            option.corridor.id,
            option.stage,
        )
    )
    return options


def _extension_is_safe(
    candidate: RouteCandidate, source: RouteCandidate, template: RideTemplate
) -> bool:
    quality = candidate.quality
    source_quality = source.quality
    if quality is None or source_quality is None:
        return False
    targeting = template.distance_targeting
    minimum_added = targeting.minimum_extension_miles * 1609.344
    if candidate.metrics.distance_meters - source.metrics.distance_meters < minimum_added:
        return False
    if quality.low_value_short_diversion_count > min(
        targeting.maximum_low_value_short_diversions,
        source_quality.low_value_short_diversion_count,
    ):
        return False
    if quality.zigzag_count > targeting.maximum_zigzags:
        return False
    candidate_miles = candidate.metrics.distance_meters / 1609.344
    source_miles = source.metrics.distance_meters / 1609.344
    candidate_zigzag_density = quality.zigzag_count / max(candidate_miles, 0.001)
    source_zigzag_density = source_quality.zigzag_count / max(source_miles, 0.001)
    if candidate_zigzag_density > source_zigzag_density:
        return False
    if quality.repeated_edge_percent > targeting.maximum_repeated_road_percent:
        return False
    minimum_bike = targeting.minimum_bike_infrastructure_percent
    if (
        minimum_bike is not None
        and quality.bike_infrastructure_percent is not None
        and quality.bike_infrastructure_percent < minimum_bike
    ):
        return False
    if (
        quality.major_road_percent is not None
        and quality.major_road_percent > template.quality_limits.max_major_arterial_percent
    ):
        return False
    return not quality.disconnected and not quality.straight_line_fallback


def _apply_distance_policy(
    candidates: list[RouteCandidate], template: RideTemplate
) -> list[RouteCandidate]:
    if template.distance_targeting.priority is not DistancePriority.STRICT:
        return candidates
    in_range = [
        candidate for candidate in candidates if _inside_preferred_range(candidate, template)
    ]
    if in_range:
        return in_range
    closest = min(
        candidates,
        key=lambda candidate: _distance_band_gap(candidate.metrics.distance_meters, template),
    )
    raise CandidateGenerationError(
        "strict distance priority found no route inside the preferred range; "
        f"closest candidate was {closest.metrics.distance_meters / 1609.344:.2f} mi"
    )


def _candidate_rank_key(
    candidate: RouteCandidate, template: RideTemplate
) -> tuple[int, float, float, str]:
    band_rank = (
        0
        if template.distance_targeting.priority is DistancePriority.FLEXIBLE
        or _inside_preferred_range(candidate, template)
        else 1
    )
    return (
        band_rank,
        -(candidate.score if candidate.score is not None else -1),
        abs(candidate.metrics.distance_meters - template.target_distance.kilometers * 1000),
        candidate.id,
    )


def _inside_preferred_range(candidate: RouteCandidate, template: RideTemplate) -> bool:
    return _distance_band_gap(candidate.metrics.distance_meters, template) == 0


def _distance_band_gap(distance_meters: float, template: RideTemplate) -> float:
    minimum = template.preferred_distance_minimum
    maximum = template.preferred_distance_maximum
    if minimum is None or maximum is None:
        return float("inf")
    low = minimum.kilometers * 1000
    high = maximum.kilometers * 1000
    if distance_meters < low:
        return low - distance_meters
    if distance_meters > high:
        return distance_meters - high
    return 0.0


def _shaping_signature(
    shaping: dict[tuple[str, str], list[Coordinate]],
) -> tuple[tuple[str, str, tuple[tuple[float, float], ...]], ...]:
    return tuple(
        (stage[0], stage[1], _coordinate_signature(points))
        for stage, points in sorted(shaping.items())
    )


def _coordinate_signature(points: Sequence[Coordinate]) -> tuple[tuple[float, float], ...]:
    signature: list[tuple[float, float]] = []
    for point in points:
        coordinate = (round(point.latitude, 6), round(point.longitude, 6))
        if not signature or signature[-1] != coordinate:
            signature.append(coordinate)
    return tuple(signature)


def _deduplicate_geometry_candidates(
    candidates: list[RouteCandidate],
) -> list[RouteCandidate]:
    """Preserve ranked generation order while removing identical routed geometry."""
    distinct: list[RouteCandidate] = []
    for candidate in candidates:
        if any(route_candidate_geometry_equivalent(candidate, existing) for existing in distinct):
            continue
        distinct.append(candidate)
    return distinct


def _route_waypoints(template: RideTemplate, start: POI, order: list[POI]) -> list[RouteWaypoint]:
    route = [start, *order]
    waypoints = [
        RouteWaypoint(
            poi_id=poi.id,
            name=poi.name,
            coordinate=_required_coordinate(poi),
            kind="start" if index == 0 else "stop",
            address=poi.address,
            sequence=index,
        )
        for index, poi in enumerate(route)
    ]
    if template.loop or template.out_and_back:
        waypoints.append(
            RouteWaypoint(
                poi_id=start.id,
                name=start.name,
                coordinate=_required_coordinate(start),
                kind="finish",
                address=start.address,
                sequence=len(waypoints),
            )
        )
    return waypoints


def _strategy_candidate_id(
    candidate: RouteCandidate,
    strategy: CandidateStrategy | str,
    shaping: dict[tuple[str, str], list[Coordinate]],
) -> str:
    strategy_name = strategy.value if isinstance(strategy, CandidateStrategy) else strategy
    coordinates = [
        f"{point.latitude:.6f},{point.longitude:.6f}"
        for key in sorted(shaping)
        for point in shaping[key]
    ]
    digest = hashlib.sha256(
        "|".join([candidate.id, strategy_name, *coordinates]).encode()
    ).hexdigest()[:10]
    return f"{candidate.provider}-{strategy_name}-{digest}"
