"""Deterministic selection and diversification of route candidates."""

from __future__ import annotations

import hashlib
from collections.abc import Iterable, Sequence
from itertools import pairwise, permutations

from ridebuilder.models import (
    POI,
    Coordinate,
    POISelection,
    RideTemplate,
    RouteCandidate,
    StopOrder,
)
from ridebuilder.optimization import (
    NearestNeighborStopOptimizer,
    OptimizationError,
    StopOptimizer,
    haversine_meters,
)
from ridebuilder.providers import NoRouteError
from ridebuilder.route_builder import DefaultRouteBuilder, RouteBuildError
from ridebuilder.routing import RoutingProfile, RoutingProvider
from ridebuilder.scoring import CompositeRouteScorer, RouteScorer


class CandidateGenerationError(RuntimeError):
    """No usable candidate set can be generated from the supplied POIs."""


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
            raise CandidateGenerationError(f"could not geocode start POI: {template.start}")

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
        specifications = [(order, profile) for profile in self._profiles for order in orders]
        candidates: list[RouteCandidate] = []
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
            except (NoRouteError, RouteBuildError) as exc:
                failures.append(str(exc))
                continue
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
                        "score": score.overall,
                        "notes": list(dict.fromkeys(notes)),
                    }
                )
            )

        if not candidates:
            detail = f"; first failure: {failures[0]}" if failures else ""
            raise CandidateGenerationError(f"no route candidates could be generated{detail}")
        candidates.sort(
            key=lambda candidate: (
                -(candidate.score if candidate.score is not None else -1),
                abs(candidate.metrics.distance_meters - template.target_distance.kilometers * 1000),
                candidate.id,
            )
        )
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
                raise CandidateGenerationError(f"could not geocode fixed POI: {poi.id}")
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
        distance = sum(
            haversine_meters(first, second)
            for first, second in pairwise(coordinates)
        )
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
