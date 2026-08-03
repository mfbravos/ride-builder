"""Archived baseline versus quality-aware winner comparison."""

from ridebuilder.models import RideTemplate, RouteCandidate


class BaselineComparisonReportGenerator:
    """Compare only measured fields and identify score-component comparability."""

    def render(
        self,
        template: RideTemplate,
        baseline: RouteCandidate,
        winner: RouteCandidate,
    ) -> str:
        quality_components = {
            "road_variety",
            "route_coherence",
            "artificial_detours",
            "stage_balance",
        }
        common = (
            {component.name for component in baseline.score_components}
            & {component.name for component in winner.score_components}
            & quality_components
        )
        baseline_common = _common_score(baseline, common)
        winner_common = _common_score(winner, common)
        common_improved = winner_common > baseline_common
        total_improved = (winner.score or 0) > (baseline.score or 0)
        return "\n".join(
            (
                f"# {template.name} — Baseline Comparison",
                "",
                "Baseline label: **baseline_distance_optimized**",
                "",
                "| Metric | Baseline | New winner |",
                "| --- | ---: | ---: |",
                _row("Distance", _miles(baseline), _miles(winner)),
                _row(
                    "Total route score",
                    _optional(baseline.score, ""),
                    _optional(winner.score, ""),
                ),
                _row(
                    "Common quality-component score",
                    f"{baseline_common:.1f}",
                    f"{winner_common:.1f}",
                ),
                _quality_row(
                    "Bike infrastructure", baseline, winner, "bike_infrastructure_percent", "%"
                ),
                _quality_row("Residential roads", baseline, winner, "residential_percent", "%"),
                _quality_row("Major roads", baseline, winner, "major_road_percent", "%"),
                _quality_row("Repeated roads", baseline, winner, "repeated_edge_percent", "%"),
                _quality_row("Detour ratio", baseline, winner, "detour_ratio", ""),
                _quality_row(
                    "Significant turns per mile", baseline, winner, "turn_density_per_mile", ""
                ),
                _quality_row(
                    "Turns spaced under 0.2 mi",
                    baseline,
                    winner,
                    "turns_within_0_2_miles",
                    "",
                ),
                _quality_row(
                    "Low-value short diversions",
                    baseline,
                    winner,
                    "low_value_short_diversion_count",
                    "",
                ),
                _quality_row(
                    "Justified short diversions",
                    baseline,
                    winner,
                    "justified_short_diversion_count",
                    "",
                ),
                _quality_row("Neighborhood zigzags", baseline, winner, "zigzag_count", ""),
                _quality_row(
                    "Corridor continuity",
                    baseline,
                    winner,
                    "corridor_continuity_score",
                    "/100",
                ),
                _quality_row(
                    "Navigation simplicity",
                    baseline,
                    winner,
                    "navigation_simplicity_score",
                    "/100",
                ),
                _quality_row("Rectangular loops", baseline, winner, "rectangular_loop_count", ""),
                _quality_row("Artificial detours", baseline, winner, "artificial_detour_count", ""),
                _quality_row("U-turns", baseline, winner, "u_turn_count", ""),
                _row(
                    "Stage balance score",
                    _optional(_component_value(baseline, "stage_balance"), ""),
                    _optional(_component_value(winner, "stage_balance"), ""),
                ),
                _row(
                    "Climbing",
                    _optional(baseline.metrics.elevation_gain_meters, " m"),
                    _optional(winner.metrics.elevation_gain_meters, " m"),
                ),
                "",
                f"Common quality score components: {', '.join(sorted(common)) or 'none'}.",
                "",
                _result(total_improved, common_improved),
                "",
                "Provider road percentages are shown as unavailable for the archived "
                "artifact when it did not contain path-detail metadata.",
                "",
            )
        )


def _common_score(candidate: RouteCandidate, names: set[str]) -> float:
    components = [component for component in candidate.score_components if component.name in names]
    weight = sum(component.weight for component in components)
    return (
        0.0
        if weight == 0
        else sum(component.value * component.weight for component in components) / weight
    )


def _component_value(candidate: RouteCandidate, name: str) -> float | None:
    return next(
        (component.value for component in candidate.score_components if component.name == name),
        None,
    )


def _result(total_improved: bool, common_improved: bool) -> str:
    overall = (
        "the new winner scores better overall under the configured route-quality model"
        if total_improved
        else "the new winner does not beat the archived baseline overall"
    )
    comparable = (
        "and also improves the directly comparable geometry components"
        if common_improved
        else "while its geometry-only subscore remains lower"
    )
    return f"Result: {overall}, {comparable}."


def _quality_row(
    label: str,
    baseline: RouteCandidate,
    winner: RouteCandidate,
    field: str,
    suffix: str,
) -> str:
    old = getattr(baseline.quality, field) if baseline.quality is not None else None
    new = getattr(winner.quality, field) if winner.quality is not None else None
    return _row(label, _optional(old, suffix), _optional(new, suffix))


def _row(label: str, baseline: str, winner: str) -> str:
    return f"| {label} | {baseline} | {winner} |"


def _miles(candidate: RouteCandidate) -> str:
    return f"{candidate.metrics.distance_meters / 1609.344:.2f} mi"


def _optional(value: float | int | None, suffix: str) -> str:
    if value is None:
        return "unavailable"
    return f"{value:.1f}{suffix}" if isinstance(value, float) else f"{value}{suffix}"
