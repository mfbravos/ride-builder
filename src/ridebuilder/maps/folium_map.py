"""Interactive Folium candidate map output."""

from __future__ import annotations

import html
import os
import tempfile
from contextlib import suppress
from pathlib import Path
from typing import ClassVar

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

        for index, candidate in enumerate(candidates):
            color = self._COLORS[index % len(self._COLORS)]
            layer = folium.FeatureGroup(
                name=_candidate_label(index + 1, candidate),
                overlay=True,
                control=True,
                show=index == 0,
            ).add_to(route_map)
            for stage in candidate.stages:
                locations = [[point.latitude, point.longitude] for point in stage.geometry.points]
                folium.PolyLine(  # type: ignore[no-untyped-call]
                    locations=locations,
                    color=color,
                    weight=6,
                    opacity=0.85,
                    smooth_factor=0,
                    tooltip=_stage_tooltip(candidate, stage.from_poi_id, stage.to_poi_id),
                ).add_to(layer)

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
        for poi in pois:
            coordinate = poi.coordinate or inferred_coordinates.get(poi.id)
            if poi.id not in referenced_ids or coordinate is None:
                continue
            is_start = poi.id == template.start
            icon = folium.Icon(
                color="green" if is_start else "cadetblue",
                icon="home" if is_start else "flag",
                prefix="fa",
            )
            folium.Marker(
                location=[coordinate.latitude, coordinate.longitude],
                tooltip=html.escape(poi.name),
                popup=folium.Popup(_poi_popup(poi, is_start), max_width=320),
                icon=icon,
            ).add_to(marker_layer)

        route_map.fit_bounds(all_locations, padding=(24, 24), max_zoom=15)
        folium.LayerControl(collapsed=False).add_to(route_map)
        rendered = route_map.get_root().render()
        return _atomic_write(destination, rendered)


def _candidate_label(rank: int, candidate: RouteCandidate) -> str:
    score = f" · {candidate.score:.1f}" if candidate.score is not None else ""
    distance = candidate.metrics.distance_meters / 1000
    return f"{rank}. {candidate.id} · {distance:.1f} km{score}"


def _stage_tooltip(candidate: RouteCandidate, from_id: str, to_id: str) -> str:
    return html.escape(f"{candidate.id}: {from_id} → {to_id}")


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
