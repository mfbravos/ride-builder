"""Interactive Folium candidate map output."""

from __future__ import annotations

import html
import os
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import Any, ClassVar, cast

from ridebuilder.corridors import CorridorError, load_corridors
from ridebuilder.models import POI, Coordinate, RideTemplate, RouteCandidate


class MapRenderError(RuntimeError):
    """An interactive map could not be rendered or written."""


class FoliumMapGenerator:
    """Render candidates as individually toggleable Leaflet layers."""

    _COLORS: ClassVar[tuple[str, ...]] = (
        "#2563eb",
        "#dc2626",
        "#16a34a",
        "#9333ea",
        "#ea580c",
        "#0891b2",
        "#4f46e5",
        "#be123c",
    )

    def render(
        self,
        template: RideTemplate,
        candidates: list[RouteCandidate],
        pois: list[POI],
        destination: Path,
        *,
        comparison: bool = True,
    ) -> Path:
        if not candidates:
            raise MapRenderError("at least one candidate is required")
        destination = Path(destination)
        if destination.suffix.lower() not in {".html", ".htm"}:
            raise MapRenderError("map destination must use an .html or .htm extension")

        import folium

        all_locations = [
            [point.latitude, point.longitude]
            for candidate in candidates
            for stage in candidate.stages
            for point in stage.geometry.points
        ]
        if not all_locations:
            raise MapRenderError("candidate geometry is empty")
        center = [
            sum(location[0] for location in all_locations) / len(all_locations),
            sum(location[1] for location in all_locations) / len(all_locations),
        ]
        route_map = folium.Map(
            location=center,
            tiles="OpenStreetMap",
            control_scale=True,
            prefer_canvas=True,
        )
        poi_names = {poi.id: poi.name for poi in pois}

        for index, candidate in enumerate(candidates):
            layer = folium.FeatureGroup(
                name=_candidate_label(index + 1, candidate, comparison=comparison),
                overlay=True,
                control=True,
                show=index == 0,
            ).add_to(route_map)
            for stage_index, stage in enumerate(candidate.stages):
                color = self._COLORS[stage_index % len(self._COLORS)]
                locations = [[point.latitude, point.longitude] for point in stage.geometry.points]
                folium.PolyLine(  # type: ignore[no-untyped-call]
                    locations=locations,
                    color=color,
                    weight=6,
                    opacity=0.85,
                    smooth_factor=0,
                    tooltip=_stage_tooltip(candidate, stage_index + 1, poi_names),
                ).add_to(layer)

        winner = candidates[0]
        primary_label = "Winner" if comparison else "Route"
        major_layer = folium.FeatureGroup(
            name=f"{primary_label}: major-road segments", overlay=True, control=True, show=False
        ).add_to(route_map)
        warning_layer = folium.FeatureGroup(
            name=f"{primary_label}: suspected artificial sections",
            overlay=True,
            control=True,
            show=True,
        ).add_to(route_map)
        low_value_diversion_layer = folium.FeatureGroup(
            name=f"{primary_label}: low-value short diversions",
            overlay=True,
            control=True,
            show=True,
        ).add_to(route_map)
        retained_diversion_layer = folium.FeatureGroup(
            name=f"{primary_label}: justified short diversions",
            overlay=True,
            control=True,
            show=True,
        ).add_to(route_map)
        alternative_low_value_layer = folium.FeatureGroup(
            name="Alternatives: low-value short diversions",
            overlay=True,
            control=True,
            show=False,
        ).add_to(route_map)
        alternative_retained_layer = folium.FeatureGroup(
            name="Alternatives: justified short diversions",
            overlay=True,
            control=True,
            show=False,
        ).add_to(route_map)
        for stage in winner.stages:
            for segment in stage.segment_scores:
                if not ({"major_arterial", "high_speed_arterial"} & set(segment.classifications)):
                    continue
                section = stage.geometry.points[segment.start_index : segment.end_index + 1]
                folium.PolyLine(  # type: ignore[no-untyped-call]
                    locations=[[point.latitude, point.longitude] for point in section],
                    color="#b91c1c",
                    weight=9,
                    opacity=0.8,
                    tooltip="Major road from provider-reported road_class",
                ).add_to(major_layer)
            for issue in stage.issues:
                section = stage.geometry.points[issue.start_index : issue.end_index + 1]
                if issue.kind.startswith("short_diversion_"):
                    retained = issue.kind != "short_diversion_low_value"
                    folium.PolyLine(  # type: ignore[no-untyped-call]
                        locations=[[point.latitude, point.longitude] for point in section],
                        color="#15803d" if retained else "#dc2626",
                        weight=11,
                        opacity=0.9,
                        dash_array="4 6" if retained else None,
                        tooltip=(
                            "Justified short diversion" if retained else "Low-value diversion"
                        ),
                        popup=folium.Popup(_diversion_popup(issue), max_width=420),
                    ).add_to(retained_diversion_layer if retained else low_value_diversion_layer)
                    continue
                folium.PolyLine(  # type: ignore[no-untyped-call]
                    locations=[[point.latitude, point.longitude] for point in section],
                    color="#f59e0b" if issue.severity == "warning" else "#7f1d1d",
                    weight=10,
                    opacity=0.9,
                    tooltip=html.escape(issue.kind),
                    popup=folium.Popup(html.escape(issue.message), max_width=360),
                ).add_to(warning_layer)

        for candidate in candidates[1:]:
            candidate_label = candidate.strategy or candidate.id
            for stage in candidate.stages:
                for issue in stage.issues:
                    if not issue.kind.startswith("short_diversion_"):
                        continue
                    retained = issue.kind != "short_diversion_low_value"
                    section = stage.geometry.points[issue.start_index : issue.end_index + 1]
                    folium.PolyLine(  # type: ignore[no-untyped-call]
                        locations=[[point.latitude, point.longitude] for point in section],
                        color="#15803d" if retained else "#dc2626",
                        weight=9,
                        opacity=0.75,
                        dash_array="4 6" if retained else None,
                        tooltip=html.escape(
                            f"{candidate_label}: "
                            + (
                                "justified short diversion"
                                if retained
                                else "low-value short diversion"
                            )
                        ),
                        popup=folium.Popup(
                            f"<strong>Candidate: {html.escape(candidate_label)}</strong><br>"
                            + _diversion_popup(issue),
                            max_width=420,
                        ),
                    ).add_to(
                        alternative_retained_layer if retained else alternative_low_value_layer
                    )

        try:
            corridors = load_corridors(template)
        except CorridorError as exc:
            raise MapRenderError(str(exc)) from exc
        if corridors:
            corridor_layer = folium.FeatureGroup(
                name="Preferred corridors", overlay=True, control=True, show=True
            ).add_to(route_map)
            for corridor in corridors.values():
                for line in corridor.lines:
                    folium.PolyLine(  # type: ignore[no-untyped-call]
                        locations=[[point.latitude, point.longitude] for point in line],
                        color="#0f766e",
                        weight=5,
                        opacity=0.55,
                        dash_array="8 8",
                        tooltip=html.escape(
                            f"{corridor.name} · {corridor.type} · {corridor.source}"
                        ),
                    ).add_to(corridor_layer)

        referenced_ids = {
            poi_id
            for candidate in candidates
            for stage in candidate.stages
            for poi_id in (stage.from_poi_id, stage.to_poi_id)
        }
        inferred_coordinates: dict[str, Coordinate] = {}
        for candidate in candidates:
            for stage in candidate.stages:
                inferred_coordinates.setdefault(stage.from_poi_id, stage.geometry.points[0])
                inferred_coordinates.setdefault(stage.to_poi_id, stage.geometry.points[-1])
        marker_layer = folium.FeatureGroup(
            name="Adventure stops", overlay=True, control=True, show=True
        ).add_to(route_map)
        stop_numbers = _stop_numbers(template, winner)
        for poi in pois:
            coordinate = poi.coordinate or inferred_coordinates.get(poi.id)
            if poi.id not in referenced_ids or coordinate is None:
                continue
            is_start = poi.id == template.start
            label = "S/F" if is_start else str(stop_numbers.get(poi.id, "?"))
            icon = folium.DivIcon(
                html=(
                    '<div style="background:#166534;color:white;border:2px solid white;'
                    "border-radius:50%;box-shadow:0 1px 4px #111;width:30px;height:30px;"
                    'line-height:26px;text-align:center;font-weight:700;font-size:12px">'
                    f"{html.escape(label)}</div>"
                )
            )
            folium.Marker(
                location=[coordinate.latitude, coordinate.longitude],
                tooltip=html.escape(poi.name),
                popup=folium.Popup(_poi_popup(poi, is_start), max_width=320),
                icon=icon,
            ).add_to(marker_layer)

        route_map.fit_bounds(all_locations, padding=(24, 24), max_zoom=15)
        cast(Any, route_map.get_root()).html.add_child(
            folium.Element(_summary_panel(winner, poi_names))
        )
        folium.LayerControl(collapsed=False).add_to(route_map)
        rendered = route_map.get_root().render()
        return _atomic_write(destination, rendered)


def _candidate_label(rank: int, candidate: RouteCandidate, *, comparison: bool) -> str:
    title = ("Recommended" if rank == 1 else f"Alternative {rank}") if comparison else "Route"
    strategy = f" · {candidate.strategy.replace('_', ' ').title()}" if candidate.strategy else ""
    score = f" · score {candidate.score:.1f}" if candidate.score is not None else ""
    distance = candidate.metrics.distance_meters / 1000
    return f"{title}{strategy} · {distance:.1f} km{score}"


def _stop_numbers(template: RideTemplate, candidate: RouteCandidate) -> dict[str, int]:
    ordered = [
        waypoint.poi_id
        for waypoint in sorted(candidate.waypoints, key=lambda waypoint: waypoint.sequence)
        if waypoint.kind == "stop"
    ]
    if not ordered:
        ordered = []
        for stage in candidate.stages:
            for poi_id in (stage.from_poi_id, stage.to_poi_id):
                if poi_id != template.start and poi_id not in ordered:
                    ordered.append(poi_id)
    if not ordered:
        ordered = list(template.stops)
    return {poi_id: index for index, poi_id in enumerate(ordered, start=1)}


def _stage_tooltip(candidate: RouteCandidate, stage_index: int, poi_names: dict[str, str]) -> str:
    stage = candidate.stages[stage_index - 1]
    from_name = poi_names.get(stage.from_poi_id, stage.from_poi_id)
    to_name = poi_names.get(stage.to_poi_id, stage.to_poi_id)
    return html.escape(
        f"Stage {stage_index}: {from_name} → {to_name} · "
        f"{stage.metrics.distance_meters / 1609.344:.2f} mi"
    )


def _poi_popup(poi: POI, is_start: bool) -> str:
    kind = "Start / finish" if is_start else poi.category
    parts = [f"<strong>{html.escape(poi.name)}</strong>", html.escape(kind)]
    if poi.address:
        parts.append(html.escape(poi.address))
    if poi.rating is not None:
        parts.append(f"Rating: {poi.rating:.1f}/5")
    return "<br>".join(parts)


def _atomic_write(destination: Path, rendered: str) -> Path:
    temporary_name: str | None = None
    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(
            mode="w",
            encoding="utf-8",
            prefix=f".{destination.name}.",
            dir=destination.parent,
            delete=False,
        ) as temporary:
            temporary_name = temporary.name
            temporary.write(rendered)
        os.replace(temporary_name, destination)
    except OSError as exc:
        if temporary_name is not None:
            with suppress(OSError):
                Path(temporary_name).unlink(missing_ok=True)
        raise MapRenderError(f"could not write map '{destination}': {exc}") from exc
    return destination


def _summary_panel(candidate: RouteCandidate, poi_names: dict[str, str]) -> str:
    components = "".join(
        f"<li>{html.escape(component.name)}: {component.value:.1f} "
        f"(weight {component.weight:.2f})</li>"
        for component in candidate.score_components
    )
    stages = "".join(
        _stage_summary_row(index, stage, poi_names)
        for index, stage in enumerate(candidate.stages, start=1)
    )
    quality = candidate.quality
    warnings = [issue.message for stage in candidate.stages for issue in stage.issues]
    warning_html = (
        "".join(f"<li>{html.escape(warning)}</li>" for warning in warnings)
        or "<li>None detected</li>"
    )
    quality_line = (
        f"Repeated {quality.repeated_edge_percent:.1f}% · "
        f"Major {_map_percent(quality.major_road_percent)} · "
        f"Bike infra {_map_percent(quality.bike_infrastructure_percent)} · "
        f"Flow {quality.corridor_continuity_score:.0f} · "
        f"Simplicity {quality.navigation_simplicity_score:.0f} · "
        f"Short detours {quality.low_value_short_diversion_count}"
        if quality
        else "Quality metrics unavailable"
    )
    return f"""
    <div style="position:fixed;top:12px;right:12px;z-index:9999;background:white;
      border:2px solid #334155;border-radius:8px;padding:12px;max-width:460px;
      max-height:55vh;overflow:auto;font:12px/1.35 system-ui;box-shadow:0 2px 12px #0004">
      <strong>{html.escape(candidate.name or candidate.id)}</strong><br>
      Strategy: {html.escape(candidate.strategy or "provider-default")} ·
      Score {candidate.score or 0:.1f}<br>
      {quality_line}
      <details><summary>Score components</summary><ul>{components}</ul></details>
      <details><summary>Stage distances</summary><table>{stages}</table></details>
      <details><summary>Warnings</summary><ul>{warning_html}</ul></details>
      <details><summary>Technical details</summary>
        Route ID: <code>{html.escape(candidate.id)}</code>
      </details>
    </div>
    """


def _stage_summary_row(index: int, stage: Any, poi_names: dict[str, str]) -> str:
    from_name = html.escape(poi_names.get(stage.from_poi_id, stage.from_poi_id))
    to_name = html.escape(poi_names.get(stage.to_poi_id, stage.to_poi_id))
    distance = stage.metrics.distance_meters / 1609.344
    return f"<tr><td>{index}</td><td>{from_name} → {to_name}</td><td>{distance:.2f} mi</td></tr>"


def _diversion_popup(issue: Any) -> str:
    details = issue.details
    length = details.get("diversion_length_meters")
    length_text = f"{float(length) / 1609.344:.2f} mi" if isinstance(length, int | float) else "—"
    crossings = details.get("extra_crossings")
    crossings_text = crossings if crossings is not None else "unavailable"
    return "<br>".join(
        (
            f"<strong>{html.escape(str(details.get('decision', issue.kind)))}</strong>",
            f"Corridor: {html.escape(str(details.get('road_left', 'unavailable')))}",
            f"Length: {length_text}",
            f"Added turns: {html.escape(str(details.get('added_turns', 'unavailable')))}",
            f"Extra crossings: {html.escape(str(crossings_text))}",
            "Bike facility gained: "
            + ("yes" if details.get("protected_facility_gained") else "none reported"),
            "Traffic-stress improvement: "
            + html.escape(str(details.get("traffic_stress_improvement", "unavailable"))),
        )
    )


def _map_percent(value: float | None) -> str:
    return "unavailable" if value is None else f"{value:.1f}%"
