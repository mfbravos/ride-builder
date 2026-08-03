"""Measurable stage-by-stage route decision reporting."""

from __future__ import annotations

from ridebuilder.models import POI, RideTemplate, RouteCandidate, RouteStage


class RouteDecisionReportGenerator:
    """Explain why the winning full route and each stage outrank alternatives."""

    def render(
        self,
        template: RideTemplate,
        candidates: list[RouteCandidate],
        pois: list[POI],
    ) -> str:
        if not candidates:
            raise ValueError("at least one candidate is required")
        ranked = sorted(candidates, key=lambda candidate: (-(candidate.score or 0), candidate.id))
        winner = ranked[0]
        names = {poi.id: poi.name for poi in pois}
        lines = [
            f"# {template.name} — Route Decisions",
            "",
            f"Selected **{winner.strategy or winner.id}** with score **{winner.score or 0:.1f}**.",
            "Distance is a soft objective; road quality, bicycle infrastructure, and "
            "coherence carry more weight.",
            "",
        ]
        for index, selected in enumerate(winner.stages, start=1):
            lines.extend(
                [
                    f"## Stage {index}: "
                    f"{names.get(selected.from_poi_id, selected.from_poi_id)} to "
                    f"{names.get(selected.to_poi_id, selected.to_poi_id)}",
                    "",
                    f"Selected: **{winner.strategy or 'provider-default'}**",
                    "",
                    _stage_summary(selected),
                    "",
                    "Alternatives considered:",
                    "",
                    "| Strategy | Distance | Detour | Bike infra | Residential | Major roads | "
                    "Repeated | Turns/mi | Continuity | Short detours | Zigzags | Loops |",
                    "| --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: | "
                    "---: | ---: |",
                ]
            )
            for candidate in ranked:
                if index <= len(candidate.stages):
                    lines.append(
                        _stage_row(candidate.strategy or candidate.id, candidate.stages[index - 1])
                    )
            diversion_reviews = [
                line
                for candidate in ranked
                if index <= len(candidate.stages)
                for line in _diversion_reviews(
                    candidate.stages[index - 1], candidate.strategy or candidate.id
                )
            ]
            lines.extend(["", _tradeoff(selected), "", *diversion_reviews])
        return "\n".join(lines).rstrip() + "\n"


def _stage_summary(stage: RouteStage) -> str:
    quality = stage.quality
    if quality is None:
        return (
            f"Distance: {stage.metrics.distance_meters / 1609.344:.2f} mi; "
            "quality metadata unavailable."
        )
    corridors = ", ".join(quality.selected_corridors) or "none"
    return "\n".join(
        (
            f"- Distance: {stage.metrics.distance_meters / 1609.344:.2f} mi",
            f"- Detour ratio: {quality.detour_ratio:.2f}",
            f"- Selected corridors: {corridors}",
            f"- Bike infrastructure: {_percent(quality.bike_infrastructure_percent)}",
            f"- Residential roads: {_percent(quality.residential_percent)}",
            f"- Major roads: {_percent(quality.major_road_percent)}",
            f"- Repeated roads: {quality.repeated_edge_percent:.1f}%",
            f"- Sharp turns: {quality.sharp_turn_count}",
            f"- Significant-turn density: {quality.turn_density_per_mile:.1f}/mi",
            f"- Turns within 0.2 mi: {quality.turns_within_0_2_miles}",
            f"- Corridor continuity: {quality.corridor_continuity_score:.1f}/100",
            f"- Navigation simplicity: {quality.navigation_simplicity_score:.1f}/100",
            f"- Low-value short diversions: {quality.low_value_short_diversion_count}",
            f"- Justified short diversions: {quality.justified_short_diversion_count}",
            f"- Neighborhood zigzags: {quality.zigzag_count}",
            f"- Suspected rectangular loops: {quality.rectangular_loop_count}",
        )
    )


def _stage_row(strategy: str, stage: RouteStage) -> str:
    quality = stage.quality
    if quality is None:
        values = (
            strategy,
            f"{stage.metrics.distance_meters / 1609.344:.2f} mi",
            "—",
            "—",
            "—",
            "—",
            "—",
            "—",
            "—",
            "—",
            "—",
            "—",
        )
    else:
        values = (
            strategy,
            f"{stage.metrics.distance_meters / 1609.344:.2f} mi",
            f"{quality.detour_ratio:.2f}",
            _percent(quality.bike_infrastructure_percent),
            _percent(quality.residential_percent),
            _percent(quality.major_road_percent),
            f"{quality.repeated_edge_percent:.1f}%",
            f"{quality.turn_density_per_mile:.1f}",
            f"{quality.corridor_continuity_score:.1f}",
            str(quality.low_value_short_diversion_count),
            str(quality.zigzag_count),
            str(quality.rectangular_loop_count),
        )
    return "| " + " | ".join(values) + " |"


def _tradeoff(stage: RouteStage) -> str:
    quality = stage.quality
    if quality is None:
        return "Tradeoff: provider metadata was unavailable, so no road classification was claimed."
    warnings = [issue.message for issue in stage.issues]
    measured = (
        f"Measured tradeoff: {stage.metrics.distance_meters / 1609.344:.2f} mi at "
        f"{quality.detour_ratio:.2f}x direct distance; "
        f"{_percent(quality.bike_infrastructure_percent)} bike infrastructure, "
        f"{_percent(quality.major_road_percent)} major roads, "
        f"{quality.repeated_edge_percent:.1f}% repeated roads, and "
        f"{quality.rectangular_loop_count} unexplained rectangular loops."
    )
    return measured + ((" Documented flags: " + "; ".join(warnings)) if warnings else "")


def _percent(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.1f}%"


def _diversion_reviews(stage: RouteStage, candidate_label: str) -> list[str]:
    reviews: list[str] = []
    diversions = [issue for issue in stage.issues if issue.kind.startswith("short_diversion_")]
    for issue in diversions:
        details = issue.details
        crossings = details.get("extra_crossings")
        bypass = details.get("dangerous_intersection_bypassed")
        reviews.extend(
            [
                "### Short diversion review",
                "",
                f"**Candidate:** {candidate_label}",
                "",
                f"**Location:** {details.get('location', 'unavailable')}",
                "",
                f"**Diversion:** {_miles(details.get('diversion_length_meters'))} through "
                "local streets",
                "",
                "Effects:",
                "",
                f"- Road left: {details.get('road_left', 'unavailable')}",
                f"- Road rejoined: {details.get('road_rejoined', 'unavailable')}",
                f"- Added turns: {details.get('added_turns', 'unavailable')}",
                f"- Extra crossings: {crossings if crossings is not None else 'unavailable'}",
                f"- Main-road distance avoided: "
                f"{_miles(details.get('main_road_distance_avoided_meters'))} (direct estimate)",
                f"- Bike facility gained: "
                f"{'yes' if details.get('protected_facility_gained') else 'none reported'}",
                f"- Traffic-stress improvement: "
                f"{details.get('traffic_stress_improvement', 'unavailable')}",
                f"- Dangerous intersection bypassed: {bypass or 'unavailable'}",
                f"- Corridor identity: "
                f"{details.get('corridor_identity_reliability', 'unavailable')}",
                "",
                f"**Decision:** {details.get('decision', issue.message)}.",
                "",
            ]
        )
    return reviews


def _miles(value: object) -> str:
    return "unavailable" if not isinstance(value, int | float) else f"{value / 1609.344:.2f} mi"
