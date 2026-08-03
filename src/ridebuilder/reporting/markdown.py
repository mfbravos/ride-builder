"""Human-readable Markdown candidate comparison."""

from __future__ import annotations

from ridebuilder.models import RideTemplate, RouteCandidate


class MarkdownReportGenerator:
    """Render a ranked candidate summary without provider-specific assumptions."""

    def render(self, template: RideTemplate, candidates: list[RouteCandidate]) -> str:
        if not candidates:
            raise ValueError("at least one candidate is required")
        ranked = sorted(
            candidates,
            key=lambda candidate: (
                -(candidate.score if candidate.score is not None else -1),
                candidate.id,
            ),
        )
        lines = [
            f"# {_escape(template.name)} — Route Candidates",
            "",
            f"Target: **{template.target_distance.kilometers:.1f} km** · "
            f"Theme: **{_escape(template.theme)}** · Candidates: **{len(ranked)}**",
            "",
            "| Rank | Candidate | Provider | Score | Distance | Climbing | Duration | Stages |",
            "| ---: | --- | --- | ---: | ---: | ---: | ---: | ---: |",
        ]
        for rank, candidate in enumerate(ranked, start=1):
            lines.append(
                "| "
                + " | ".join(
                    (
                        str(rank),
                        f"`{_escape(candidate.id)}`",
                        _escape(candidate.provider),
                        _score(candidate),
                        f"{candidate.metrics.distance_meters / 1000:.1f} km",
                        _meters(candidate.metrics.elevation_gain_meters),
                        _duration(candidate.metrics.estimated_duration_seconds),
                        str(len(candidate.stages)),
                    )
                )
                + " |"
            )

        lines.extend(["", "## Candidate details", ""])
        for rank, candidate in enumerate(ranked, start=1):
            lines.extend(
                [
                    f"### {rank}. `{_escape(candidate.id)}`",
                    "",
                    f"Route: {_route(candidate)}",
                    "",
                ]
            )
            if candidate.notes:
                lines.extend(["Notes:", ""])
                lines.extend(f"- {_escape(note)}" for note in candidate.notes)
                lines.append("")
        return "\n".join(lines).rstrip() + "\n"


def _route(candidate: RouteCandidate) -> str:
    ids = [candidate.stages[0].from_poi_id]
    ids.extend(stage.to_poi_id for stage in candidate.stages)
    return " → ".join(f"`{_escape(poi_id)}`" for poi_id in ids)


def _score(candidate: RouteCandidate) -> str:
    return f"{candidate.score:.1f}" if candidate.score is not None else "—"


def _meters(value: float | None) -> str:
    return f"{value:.0f} m" if value is not None else "—"


def _duration(seconds: float | None) -> str:
    if seconds is None:
        return "—"
    total_minutes = round(seconds / 60)
    hours, minutes = divmod(total_minutes, 60)
    return f"{hours}h {minutes:02d}m" if hours else f"{minutes}m"


def _escape(value: str) -> str:
    return value.replace("|", r"\|").replace("\n", " ")
