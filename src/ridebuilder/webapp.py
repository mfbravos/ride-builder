"""Private localhost web interface for building and reviewing rides."""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import threading
import uuid
import webbrowser
from concurrent.futures import Future as ConcurrentFuture
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from datetime import UTC, datetime
from functools import lru_cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar, cast
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ridebuilder.cli import (
    CommandError,
    _create_provider,
    _default_rate_limit,
    _run_build,
)
from ridebuilder.config import RideTemplateLoader
from ridebuilder.exporters.common import atomic_write_text
from ridebuilder.geometry import polyline_overlap_percent, route_candidate_geometry_equivalent
from ridebuilder.importers import FilePOIImporter
from ridebuilder.models import (
    POI,
    Coordinate,
    Distance,
    DistancePriority,
    DistanceTargetingOptions,
    DistanceUnit,
    POISelection,
    RideTemplate,
    RouteCandidate,
    RouteConstraints,
    RouteStage,
    StopOrder,
)
from ridebuilder.routing import AsyncRateLimiter, CachedRoutingProvider
from ridebuilder.storage import SQLiteStore

_ASSET_ROOT = Path(__file__).with_name("web_assets")
_MAX_REQUEST_BYTES = 128 * 1024
_SAFE_ARTIFACTS = frozenset(
    {
        "comparison.html",
        "comparison.md",
        "route_decisions.md",
        "winner.gpx",
        "winner.json",
        "winner.geojson",
        "winner.csv",
    }
)
_SAFE_ALTERNATIVE_ARTIFACTS = frozenset(
    {
        "route.csv",
        "route.geojson",
        "route.gpx",
        "route.html",
        "route.json",
        "route-garmin.gpx",
        "route-komoot.gpx",
        "route-notes.md",
        "route-ride-with-gps.gpx",
        "route-staged.gpx",
    }
)
_RIDE_ID_PATTERN = re.compile(r"web-[a-f0-9]{32}")
_CANDIDATE_ID_PATTERN = re.compile(r"[A-Za-z0-9][A-Za-z0-9._:-]*")
_MAJOR_ROAD_WARNING_PERCENT = 40.0
_REPEATED_ROAD_WARNING_PERCENT = 10.0
_LOW_BIKE_INFRASTRUCTURE_PERCENT = 20.0
_MATERIAL_EXPOSURE_PERCENT = 5.0
_MATERIAL_BIKE_IMPROVEMENT_PERCENT = 10.0
_MATERIAL_OVERLAP_REDUCTION_PERCENT = 20.0
_CANONICAL_GEOCODE_LIMIT = 5
_MIME_TYPES = {
    ".css": "text/css; charset=utf-8",
    ".csv": "text/csv; charset=utf-8",
    ".geojson": "application/geo+json; charset=utf-8",
    ".gpx": "application/gpx+xml; charset=utf-8",
    ".html": "text/html; charset=utf-8",
    ".js": "text/javascript; charset=utf-8",
    ".json": "application/json; charset=utf-8",
    ".md": "text/markdown; charset=utf-8",
}


class WebStop(BaseModel):
    """One user-entered destination."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=120)
    address: str = Field(min_length=1, max_length=300)
    lat: float | None = Field(default=None, ge=-90, le=90)
    lon: float | None = Field(default=None, ge=-180, le=180)
    coordinate_source: str | None = Field(default=None, min_length=1, max_length=120)
    coordinate_verified: bool | None = None

    @model_validator(mode="after")
    def coordinates_are_paired(self) -> WebStop:
        if (self.lat is None) != (self.lon is None):
            raise ValueError("lat and lon must be provided together")
        if (self.coordinate_source is None) != (self.coordinate_verified is None):
            raise ValueError("coordinate_source and coordinate_verified must be provided together")
        if self.coordinate_source is not None and self.lat is None:
            raise ValueError("coordinate provenance requires lat and lon")
        return self


class WebBuildRequest(BaseModel):
    """Validated browser request for a private ride build."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(default="My Adventure Ride", min_length=1, max_length=120)
    start_name: str = Field(default="Start / Finish", min_length=1, max_length=120)
    start_address: str = Field(min_length=1, max_length=300)
    start_lat: float | None = Field(default=None, ge=-90, le=90)
    start_lon: float | None = Field(default=None, ge=-180, le=180)
    start_coordinate_source: str | None = Field(default=None, min_length=1, max_length=120)
    start_coordinate_verified: bool | None = None
    stops: list[WebStop] = Field(min_length=1, max_length=20)
    target_miles: float = Field(default=40, ge=3, le=300)
    preferred_minimum_miles: float | None = Field(default=None, ge=3, le=300)
    preferred_maximum_miles: float | None = Field(default=None, ge=3, le=300)
    distance_priority: DistancePriority = DistancePriority.BALANCED
    optimize_order: bool = False
    loop: bool = True
    provider: str = Field(default="graphhopper", pattern="^graphhopper$")
    preset: str | None = Field(default=None, pattern="^bakersfield-hot-chicken$")

    @model_validator(mode="after")
    def addresses_are_unique(self) -> WebBuildRequest:
        if (self.start_lat is None) != (self.start_lon is None):
            raise ValueError("start_lat and start_lon must be provided together")
        if (self.start_coordinate_source is None) != (self.start_coordinate_verified is None):
            raise ValueError(
                "start_coordinate_source and start_coordinate_verified must be provided together"
            )
        if self.start_coordinate_source is not None and self.start_lat is None:
            raise ValueError("start coordinate provenance requires start_lat and start_lon")
        addresses = [
            self.start_address.casefold(),
            *[stop.address.casefold() for stop in self.stops],
        ]
        if len(addresses) != len(set(addresses)):
            raise ValueError("start and stop addresses must be unique")
        minimum, maximum = self.preferred_bounds
        if minimum > maximum:
            raise ValueError("preferred minimum distance cannot exceed preferred maximum")
        if not minimum <= self.target_miles <= maximum:
            raise ValueError("target distance must be inside the preferred distance range")
        return self

    @property
    def preferred_bounds(self) -> tuple[float, float]:
        minimum = self.preferred_minimum_miles
        maximum = self.preferred_maximum_miles
        return (
            max(3, round(self.target_miles * 0.9, 1)) if minimum is None else minimum,
            round(self.target_miles * 1.1, 1) if maximum is None else maximum,
        )

    def to_domain(self) -> tuple[RideTemplate, list[POI]]:
        """Create a provider-neutral fixed-stop ride from browser fields."""
        used_ids: set[str] = set()
        start_id = _unique_slug(self.start_name, used_ids)
        pois = [
            POI(
                id=start_id,
                name=self.start_name,
                address=self.start_address,
                category="start",
                tags={"start", "finish"} if self.loop else {"start"},
                source="local web form",
                latitude=self.start_lat,
                longitude=self.start_lon,
            )
        ]
        stop_ids: list[str] = []
        for stop in self.stops:
            stop_id = _unique_slug(stop.name, used_ids)
            stop_ids.append(stop_id)
            pois.append(
                POI(
                    id=stop_id,
                    name=stop.name,
                    address=stop.address,
                    category="destination",
                    tags={"destination"},
                    source="local web form",
                    latitude=stop.lat,
                    longitude=stop.lon,
                )
            )
        target = Distance(value=self.target_miles, unit=DistanceUnit.MILES)
        preferred_minimum, preferred_maximum = self.preferred_bounds
        template = RideTemplate(
            name=self.name,
            start=start_id,
            loop=self.loop,
            target_distance=target,
            preferred_distance_minimum=Distance(value=preferred_minimum, unit=DistanceUnit.MILES),
            preferred_distance_maximum=Distance(value=preferred_maximum, unit=DistanceUnit.MILES),
            distance_targeting=DistanceTargetingOptions(priority=self.distance_priority),
            theme="destination",
            poi_selection=POISelection.FIXED,
            stop_order=StopOrder.OPTIMIZED if self.optimize_order else StopOrder.FIXED,
            stops=stop_ids,
            candidate_count=5,
            constraints=RouteConstraints(
                prefer_bike_paths=True,
                prefer_paved=True,
                avoid_highways=True,
                avoid_stairs=True,
            ),
        )
        return template, pois


class AddressSearchRequest(BaseModel):
    """Validated, deliberately small address-autocomplete request."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    query: str = Field(min_length=3, max_length=300)
    limit: int = Field(default=5, ge=1, le=5)
    provider_fallback: bool = True


class WebSelectionRequest(BaseModel):
    """Select one generated candidate without rebuilding the ride."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    candidateId: str = Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")


class WebStageAvoidRequest(BaseModel):
    """Request a safer existing alternative for one warned stage."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    warningId: str | None = Field(default=None, pattern=r"^[A-Za-z0-9._:-]+$")
    stageIndex: int | None = Field(default=None, ge=1)
    candidateId: str | None = Field(default=None, pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$")

    @model_validator(mode="after")
    def warning_or_stage_is_required(self) -> WebStageAvoidRequest:
        if self.warningId is None and self.stageIndex is None:
            raise ValueError("warningId or stageIndex is required")
        return self


class WebProviderConfigurationError(RuntimeError):
    """The local app cannot contact the selected provider yet."""


class WebRideStateError(RuntimeError):
    """A requested local ride or candidate cannot be changed."""


class NoSaferAlternativeError(WebRideStateError):
    """No generated candidate materially avoids a warned segment."""


@dataclass
class WebJob:
    """Thread-safe-enough state for one background build."""

    id: str
    request: WebBuildRequest
    output: Path
    status: str = "queued"
    message: str = "Waiting to start"
    run_id: str | None = None
    error: str | None = None
    result: dict[str, object] | None = None
    selected_candidate_id: str | None = None
    created_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())
    updated_at: str = field(default_factory=lambda: datetime.now(UTC).isoformat())

    def payload(self) -> dict[str, object]:
        response: dict[str, object] = {
            "id": self.id,
            "status": self.status,
            "message": self.message,
        }
        if self.error is not None:
            response["error"] = self.error
        if self.result is not None:
            response["result"] = self.result
        return response

    def history_payload(self) -> dict[str, object]:
        """Serializable local history record that survives a server restart."""
        return {
            "schemaVersion": 1,
            "id": self.id,
            "status": self.status,
            "message": self.message,
            "createdAt": self.created_at,
            "updatedAt": self.updated_at,
            "runId": self.run_id,
            "error": self.error,
            "request": self.request.model_dump(mode="json"),
            "result": self.result,
            "selectedCandidateId": self.selected_candidate_id,
        }


@dataclass
class WebApplication:
    """Application state shared by local request handlers."""

    root: Path
    output_root: Path
    database: Path
    jobs: dict[str, WebJob] = field(default_factory=dict)
    _lock: threading.Lock = field(default_factory=threading.Lock)
    _executor: ThreadPoolExecutor = field(
        default_factory=lambda: ThreadPoolExecutor(max_workers=1, thread_name_prefix="ridebuilder")
    )
    _address_search_lock: threading.Lock = field(default_factory=threading.Lock)
    _address_search_loop: asyncio.AbstractEventLoop | None = field(
        default=None, init=False, repr=False
    )
    _address_search_thread: threading.Thread | None = field(default=None, init=False, repr=False)
    _address_search_rate_limiter: AsyncRateLimiter | None = field(
        default=None, init=False, repr=False
    )
    _address_search_provider_lock: asyncio.Lock | None = field(default=None, init=False, repr=False)
    _address_search_inflight: dict[str, ConcurrentFuture[list[dict[str, object]]]] = field(
        default_factory=dict, init=False, repr=False
    )
    _closed: bool = field(default=False, init=False, repr=False)

    def configuration(self) -> dict[str, object]:
        current = self.root / "output" / "bakersfield" / "final"
        current_summary = _current_route_summary(current / "winner.json")
        return {
            "private": True,
            "provider": "graphhopper",
            "providerConfigured": bool(os.getenv("GRAPHHOPPER_API_KEY")),
            "currentRouteAvailable": (current / "comparison.html").is_file(),
            "currentRoute": current_summary,
            "preset": _bakersfield_browser_preset(),
        }

    def submit(self, request: WebBuildRequest) -> WebJob:
        job_id = f"web-{uuid.uuid4().hex}"
        job = WebJob(id=job_id, request=request, output=self.output_root / job_id)
        with self._lock:
            self.jobs[job_id] = job
        self._persist_job(job)
        self._executor.submit(self._build, job)
        return job

    def get_job(self, job_id: str) -> WebJob | None:
        with self._lock:
            return self.jobs.get(job_id)

    def list_rides(self) -> list[dict[str, object]]:
        """List locally persisted rides, newest first, without trusting stored paths."""
        rides: list[dict[str, object]] = []
        if not self.output_root.is_dir():
            return rides
        for child in self.output_root.iterdir():
            if not child.is_dir() or _RIDE_ID_PATTERN.fullmatch(child.name) is None:
                continue
            record = self.get_ride(child.name)
            if record is None or record.get("status") != "complete":
                continue
            result = record.get("result")
            selected = _selected_candidate_from_result(result, record.get("selectedCandidateId"))
            request = record.get("request") if isinstance(record.get("request"), dict) else {}
            rides.append(
                {
                    "id": record.get("id"),
                    "name": (
                        result.get("name")
                        if isinstance(result, dict)
                        else cast(dict[str, object], request).get("name")
                    ),
                    "status": record.get("status"),
                    "createdAt": record.get("createdAt"),
                    "updatedAt": record.get("updatedAt"),
                    "selectedCandidateId": record.get("selectedCandidateId"),
                    "distanceMiles": (
                        selected.get("distanceMiles") if selected is not None else None
                    ),
                    "mapUrl": selected.get("mapUrl") if selected is not None else None,
                    "gpxUrl": _selected_download(selected, "GPX (universal)"),
                    "downloads": selected.get("downloads") if selected is not None else None,
                }
            )
        return sorted(
            rides,
            key=lambda ride: str(ride.get("updatedAt") or ride.get("createdAt") or ""),
            reverse=True,
        )

    def get_ride(self, ride_id: str) -> dict[str, object] | None:
        """Read one safe local history record."""
        record_path = self._ride_path(ride_id)
        if record_path is None:
            return None
        try:
            payload = json.loads(record_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError, json.JSONDecodeError):
            return None
        if not isinstance(payload, dict) or payload.get("id") != ride_id:
            return None
        return payload

    def geocode(self, request: WebBuildRequest) -> dict[str, object]:
        """Resolve form locations through verified local data and the cached provider."""
        _, raw_pois = request.to_domain()
        locally_hydrated = _hydrate_known_poi_coordinates(self.root, raw_pois)
        unresolved = [poi for poi in locally_hydrated if poi.coordinate is None]
        if unresolved and not os.getenv("GRAPHHOPPER_API_KEY"):
            raise WebProviderConfigurationError(
                "GraphHopper is not configured. Add GRAPHHOPPER_API_KEY to .env.local."
            )
        resolved = (
            asyncio.run(self._provider_geocode(request.provider, locally_hydrated))
            if unresolved
            else locally_hydrated
        )
        locations: list[dict[str, object]] = []
        for index, poi in enumerate(resolved):
            coordinate = poi.coordinate
            if coordinate is None:
                raise ValueError(
                    f"could not geocode {'start' if index == 0 else 'stop'}: {poi.name}"
                )
            submitted_source = (
                request.start_coordinate_source
                if index == 0
                else request.stops[index - 1].coordinate_source
            )
            source, verified = _coordinate_provenance(
                raw_pois[index],
                poi,
                submitted_source=submitted_source,
                catalog_verified=_matches_verified_local_coordinate(
                    self.root,
                    poi.address,
                    coordinate,
                ),
            )
            locations.append(
                {
                    "kind": "start" if index == 0 else "stop",
                    "index": 0 if index == 0 else index - 1,
                    "name": poi.name,
                    "address": poi.address,
                    "lat": coordinate.latitude,
                    "lon": coordinate.longitude,
                    "source": source,
                    "verified": verified,
                }
            )
        return {"locations": locations}

    def address_search(self, request: AddressSearchRequest) -> dict[str, object]:
        """Find local catalog entries first and use cached GraphHopper only as fallback."""
        local = _search_local_poi_catalog(self.root, request.query, request.limit)
        if local:
            return {"suggestions": local}
        if not request.provider_fallback:
            return {"suggestions": []}
        if not os.getenv("GRAPHHOPPER_API_KEY"):
            raise WebProviderConfigurationError(
                "No local address matched and GraphHopper is not configured. "
                "Add GRAPHHOPPER_API_KEY to .env.local to search other addresses."
            )
        provider_results = self._coalesced_provider_address_search(request.query)
        return {"suggestions": _dedupe_address_suggestions(provider_results, request.limit)}

    def select_candidate(self, job_id: str, candidate_id: str) -> dict[str, object]:
        """Select an existing generated route and update local history."""
        job = self._restored_job(job_id)
        if job is None:
            raise WebRideStateError("Build not found")
        if job.status != "complete" or job.result is None:
            raise WebRideStateError("The ride must finish building before selecting a route")
        candidate = _candidate_from_result(job.result, candidate_id)
        if candidate is None:
            raise WebRideStateError("Candidate is not part of this ride")
        self._select_job_candidate(job, candidate)
        return {
            "id": job.id,
            "selectedCandidateId": candidate_id,
            "selectedCandidate": candidate,
            "downloads": candidate.get("downloads"),
            "result": job.result,
        }

    def avoid_stage(self, job_id: str, request: WebStageAvoidRequest) -> dict[str, object]:
        """Select an existing candidate that materially avoids one warned segment."""
        job = self._restored_job(job_id)
        if job is None:
            raise WebRideStateError("Build not found")
        if job.status != "complete" or job.result is None:
            raise WebRideStateError("The ride must finish building before avoiding a segment")
        current_id = request.candidateId or job.selected_candidate_id
        if current_id is None:
            raise WebRideStateError("Select a route before avoiding a segment")
        candidates = _distinct_geometry_candidates(_load_manifest_candidates(job.output))
        by_id = {candidate.id: candidate for candidate in candidates}
        current = by_id.get(current_id)
        if current is None:
            raise WebRideStateError("Selected candidate is not part of this ride")
        stage_index, warning = _requested_stage_warning(
            job.result, current_id, request.warningId, request.stageIndex
        )
        current_stage = current.stages[stage_index - 1]
        start_index = _integer(warning.get("startIndex"), default=0)
        end_index = _integer(
            warning.get("endIndex"), default=len(current_stage.geometry.points) - 1
        )
        reference_points = _geometry_section(
            current_stage.geometry.points,
            start_index=start_index,
            end_index=end_index,
        )
        current_exposure = _stage_exposure(current_stage)
        alternatives: list[tuple[float, float, float, RouteCandidate, int | None]] = []
        for candidate in candidates:
            if candidate.id == current.id:
                continue
            overlap = polyline_overlap_percent(reference_points, _candidate_points(candidate))
            matched_stage = _corresponding_stage(candidate, current_stage, reference_points)
            exposure = (
                _stage_exposure(matched_stage[1])
                if matched_stage is not None
                else _candidate_exposure(candidate)
            )
            if not _material_stage_improvement(current_exposure, exposure, overlap):
                continue
            alternatives.append(
                (
                    overlap,
                    exposure[0],
                    exposure[1],
                    candidate,
                    matched_stage[0] if matched_stage is not None else None,
                )
            )
        if not alternatives:
            stage_name = f"{current_stage.from_poi_id} to {current_stage.to_poi_id}"
            raise NoSaferAlternativeError(
                f"No generated route materially reduces both the warned-road overlap and "
                f"exposure for stage {stage_index} ({stage_name}). Try reordering stops or "
                "rebuilding with a different distance range."
            )
        overlap, _, _, selected_model, alternative_stage_index = min(
            alternatives, key=lambda item: item[:3]
        )
        selected = _candidate_from_result(job.result, selected_model.id)
        if selected is None:
            raise WebRideStateError("The safer candidate summary is unavailable")
        previous_id = current.id
        self._select_job_candidate(job, selected)
        return {
            "id": job.id,
            "avoidedWarningId": warning.get("id"),
            "stageIndex": stage_index,
            "alternativeStageIndex": alternative_stage_index,
            "stageAdjacencyRemoved": alternative_stage_index is None,
            "previousCandidateId": previous_id,
            "selectedCandidateId": selected_model.id,
            "overlapPercent": round(overlap, 2),
            "selectedCandidate": selected,
            "downloads": selected.get("downloads"),
            "result": job.result,
        }

    def _build(self, job: WebJob) -> None:
        job.status = "building"
        job.message = "Geocoding stops and comparing bicycle routes"
        self._touch_and_persist(job)
        try:
            if job.request.preset == "bakersfield-hot-chicken":
                template, pois = _load_bakersfield_preset(self.root)
                template = _apply_web_distance_preferences(template, job.request)
                pois = _apply_web_coordinates(template, pois, job.request)
            else:
                template, pois = job.request.to_domain()
                pois = _hydrate_known_poi_coordinates(self.root, pois)
            args = argparse.Namespace(
                provider=job.request.provider,
                output=job.output,
                database=self.database,
                baseline=None,
                api_key_env=None,
                base_url=None,
                nominatim_user_agent=None,
                rate_limit=None,
                no_map=False,
            )
            outcome = asyncio.run(_run_build(args, template, pois))
            candidates = _distinct_geometry_candidates(_load_manifest_candidates(job.output))
            if not candidates:
                raise ValueError("the build did not produce any route candidates")
            summaries = [
                _candidate_summary(job.id, candidate, template) for candidate in candidates
            ]
            alternatives = _recommended_alternatives(
                summaries, template.target_distance.kilometers * 1000
            )
            selected = summaries[0]
            job.run_id = outcome.run_id
            job.selected_candidate_id = str(selected["candidateId"])
            job.result = {
                "name": template.name,
                **_legacy_selected_result(selected),
                "distancePriority": template.distance_targeting.priority.value,
                "selectedCandidateId": job.selected_candidate_id,
                "selectedCandidate": selected,
                "candidates": summaries,
                "alternatives": alternatives,
                "comparisonMapUrl": f"/runs/{job.id}/comparison.html",
            }
            job.status = "complete"
            job.message = "Your ride is ready"
        except Exception as exc:  # The web boundary must turn all build failures into job state.
            job.status = "failed"
            job.message = "The route could not be built"
            job.error = str(exc)[:2000]
        finally:
            self._touch_and_persist(job)

    async def _provider_geocode(self, provider_name: str, pois: list[POI]) -> list[POI]:
        args = argparse.Namespace(
            provider=provider_name,
            api_key_env=None,
            base_url=None,
            nominatim_user_agent=None,
        )
        raw_provider = _create_provider(args)
        with SQLiteStore(self.database) as store:
            provider = CachedRoutingProvider(
                raw_provider,
                store,
                rate_limiter=AsyncRateLimiter(_default_rate_limit(provider_name)),
            )
            try:
                resolved: list[POI] = []
                for poi in pois:
                    if poi.coordinate is not None:
                        resolved.append(poi)
                        continue
                    results = await provider.geocode(
                        poi.address or poi.name,
                        limit=_CANONICAL_GEOCODE_LIMIT,
                    )
                    if not results:
                        location_kind = "fixed POI" if poi.category != "start" else "start"
                        raise ValueError(f"could not geocode {location_kind}: {poi.name}")
                    coordinate = results[0].coordinate
                    resolved.append(
                        poi.model_copy(
                            update={
                                "latitude": coordinate.latitude,
                                "longitude": coordinate.longitude,
                                "source": f"{provider.name} geocoder",
                            }
                        )
                    )
                return resolved
            finally:
                await provider.aclose()

    def _coalesced_provider_address_search(self, query: str) -> list[dict[str, object]]:
        """Run one uncancellable provider lookup per normalized query on a dedicated loop."""
        loop = self._ensure_address_search_runtime()
        key = query.strip().casefold()
        with self._address_search_lock:
            future = self._address_search_inflight.get(key)
            if future is None:
                future = asyncio.run_coroutine_threadsafe(
                    self._serialized_provider_address_search(query),
                    loop,
                )
                self._address_search_inflight[key] = future
        try:
            return future.result()
        finally:
            with self._address_search_lock:
                if self._address_search_inflight.get(key) is future and future.done():
                    self._address_search_inflight.pop(key, None)

    def _ensure_address_search_runtime(self) -> asyncio.AbstractEventLoop:
        """Create the one event loop used by every autocomplete request."""
        with self._address_search_lock:
            if self._closed:
                raise RuntimeError("The local ride application is closed")
            if self._address_search_loop is not None:
                return self._address_search_loop
            loop = asyncio.new_event_loop()
            ready = threading.Event()

            def run_loop() -> None:
                asyncio.set_event_loop(loop)
                ready.set()
                loop.run_forever()

            thread = threading.Thread(
                target=run_loop,
                name="ridebuilder-address-search",
                daemon=True,
            )
            self._address_search_loop = loop
            self._address_search_thread = thread
            self._address_search_rate_limiter = AsyncRateLimiter(_default_rate_limit("graphhopper"))
            self._address_search_provider_lock = asyncio.Lock()
            thread.start()
            ready.wait(timeout=3)
            if not thread.is_alive():
                raise RuntimeError("Could not start the address-search worker")
            return loop

    async def _serialized_provider_address_search(self, query: str) -> list[dict[str, object]]:
        provider_lock = self._address_search_provider_lock
        rate_limiter = self._address_search_rate_limiter
        if provider_lock is None or rate_limiter is None:
            raise RuntimeError("Address-search worker is not initialized")
        async with provider_lock:
            return await self._provider_address_search(query, rate_limiter)

    async def _provider_address_search(
        self,
        query: str,
        rate_limiter: AsyncRateLimiter,
    ) -> list[dict[str, object]]:
        """Search GraphHopper through the shared persistent geocoding cache."""
        args = argparse.Namespace(
            provider="graphhopper",
            api_key_env=None,
            base_url=None,
            nominatim_user_agent=None,
        )
        raw_provider = _create_provider(args)
        with SQLiteStore(self.database) as store:
            provider = CachedRoutingProvider(
                raw_provider,
                store,
                rate_limiter=rate_limiter,
            )
            try:
                results = await provider.geocode(query, limit=_CANONICAL_GEOCODE_LIMIT)
                return [
                    {
                        "label": result.label,
                        "address": _provider_suggestion_address(query, result.label),
                        "lat": result.coordinate.latitude,
                        "lon": result.coordinate.longitude,
                        "source": f"{provider.name} geocoder",
                        "verified": False,
                    }
                    for result in results
                ]
            finally:
                await provider.aclose()

    def _select_job_candidate(self, job: WebJob, candidate: dict[str, object]) -> None:
        job.selected_candidate_id = str(candidate["candidateId"])
        if job.result is not None:
            job.result.update(_legacy_selected_result(candidate))
            job.result["selectedCandidateId"] = job.selected_candidate_id
            job.result["selectedCandidate"] = candidate
        self._touch_and_persist(job)

    def _touch_and_persist(self, job: WebJob) -> None:
        job.updated_at = datetime.now(UTC).isoformat()
        self._persist_job(job)

    def _persist_job(self, job: WebJob) -> None:
        content = json.dumps(job.history_payload(), indent=2, ensure_ascii=False) + "\n"
        atomic_write_text(job.output / "ride.json", content, format_name="JSON")

    def _ride_path(self, ride_id: str) -> Path | None:
        if _RIDE_ID_PATTERN.fullmatch(ride_id) is None:
            return None
        output_root = self.output_root.resolve()
        candidate = (output_root / ride_id / "ride.json").resolve()
        try:
            candidate.relative_to(output_root)
        except ValueError:
            return None
        return candidate

    def _restored_job(self, job_id: str) -> WebJob | None:
        """Restore completed local history into memory for selection after a restart."""
        existing = self.get_job(job_id)
        if existing is not None:
            return existing
        record = self.get_ride(job_id)
        if record is None or record.get("status") != "complete":
            return None
        try:
            request = WebBuildRequest.model_validate(record["request"])
        except (KeyError, TypeError, ValueError, ValidationError):
            return None
        result = record.get("result")
        if not isinstance(result, dict):
            return None
        restored = WebJob(
            id=job_id,
            request=request,
            output=self.output_root / job_id,
            status="complete",
            message=str(record.get("message") or "Your ride is ready"),
            run_id=str(record["runId"]) if record.get("runId") is not None else None,
            result=result,
            selected_candidate_id=(
                str(record["selectedCandidateId"])
                if record.get("selectedCandidateId") is not None
                else None
            ),
            created_at=str(record.get("createdAt") or datetime.now(UTC).isoformat()),
            updated_at=str(record.get("updatedAt") or datetime.now(UTC).isoformat()),
        )
        with self._lock:
            return self.jobs.setdefault(job_id, restored)

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
        with self._address_search_lock:
            self._closed = True
            loop = self._address_search_loop
            thread = self._address_search_thread
            futures = list(self._address_search_inflight.values())
            self._address_search_inflight.clear()
            self._address_search_loop = None
            self._address_search_thread = None
        for future in futures:
            future.cancel()
        if loop is not None:
            loop.call_soon_threadsafe(loop.stop)
        if thread is not None:
            thread.join(timeout=3)
        if loop is not None and not loop.is_running():
            loop.close()


class LocalRideServer(ThreadingHTTPServer):
    """HTTP server carrying typed application state."""

    daemon_threads = True

    def __init__(self, address: tuple[str, int], application: WebApplication) -> None:
        self.application = application
        super().__init__(address, LocalRideRequestHandler)


class LocalRideRequestHandler(BaseHTTPRequestHandler):
    """Small JSON/static-file boundary for the localhost application."""

    server: LocalRideServer
    protocol_version = "HTTP/1.1"
    _ASSETS: ClassVar[dict[str, str]] = {
        "/": "index.html",
        "/assets/app.js": "app.js",
        "/assets/styles.css": "styles.css",
    }

    def do_GET(self) -> None:
        if not self._accept_local_host():
            return
        path = unquote(urlsplit(self.path).path)
        if path in self._ASSETS:
            self._serve_file(
                _ASSET_ROOT / self._ASSETS[path],
                allowed_root=_ASSET_ROOT,
            )
            return
        if path == "/api/config":
            self._send_json(self.server.application.configuration())
            return
        if path == "/api/rides":
            self._send_json({"rides": self.server.application.list_rides()})
            return
        if path.startswith("/api/rides/"):
            ride_id = path.removeprefix("/api/rides/")
            ride = self.server.application.get_ride(ride_id)
            if ride is None:
                self._send_error(HTTPStatus.NOT_FOUND, "Ride not found")
                return
            self._send_json(ride)
            return
        if path.startswith("/api/jobs/"):
            job_id = path.removeprefix("/api/jobs/")
            job = self.server.application._restored_job(job_id)
            if job is None:
                self._send_error(HTTPStatus.NOT_FOUND, "Build not found")
                return
            self._send_json(job.payload())
            return
        if path.startswith("/runs/"):
            self._serve_run_artifact(path)
            return
        if path.startswith("/current/"):
            self._serve_current_artifact(path)
            return
        self._send_error(HTTPStatus.NOT_FOUND, "Page not found")

    def do_POST(self) -> None:
        if not self._accept_json_post():
            return
        path = unquote(urlsplit(self.path).path)
        if path == "/api/build":
            self._handle_build()
            return
        if path == "/api/geocode":
            self._handle_geocode()
            return
        if path == "/api/address-search":
            self._handle_address_search()
            return
        match = re.fullmatch(r"/api/jobs/(web-[a-f0-9]{32})/(select|avoid-stage)", path)
        if match is not None:
            job_id, operation = match.groups()
            if operation == "select":
                self._handle_selection(job_id)
            else:
                self._handle_stage_avoidance(job_id)
            return
        self._send_error(HTTPStatus.NOT_FOUND, "Page not found")

    def _accept_local_host(self) -> bool:
        port = int(self.server.server_address[1])
        if _trusted_local_host(self.headers.get("Host"), port):
            return True
        self._send_error(HTTPStatus.FORBIDDEN, "Only local same-origin requests are accepted")
        return False

    def _accept_json_post(self) -> bool:
        if not self._accept_local_host():
            return False
        content_type = self.headers.get("Content-Type", "").partition(";")[0].strip().lower()
        if content_type != "application/json":
            self._send_error(
                HTTPStatus.UNSUPPORTED_MEDIA_TYPE,
                "POST requests must use application/json",
            )
            return False
        port = int(self.server.server_address[1])
        origin = self.headers.get("Origin")
        if origin is not None and not _trusted_local_origin(origin, port):
            self._send_error(HTTPStatus.FORBIDDEN, "Cross-origin requests are not accepted")
            return False
        fetch_site = self.headers.get("Sec-Fetch-Site")
        if fetch_site is not None and fetch_site not in {"same-origin", "none"}:
            self._send_error(HTTPStatus.FORBIDDEN, "Cross-site requests are not accepted")
            return False
        return True

    def _handle_build(self) -> None:
        parsed = self._read_model(WebBuildRequest)
        if parsed is None:
            return
        request = cast(WebBuildRequest, parsed)
        if not os.getenv("GRAPHHOPPER_API_KEY"):
            self._send_error(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "GraphHopper is not configured. Add GRAPHHOPPER_API_KEY to .env.local.",
            )
            return
        job = self.server.application.submit(request)
        self._send_json(job.payload(), status=HTTPStatus.ACCEPTED)

    def _handle_geocode(self) -> None:
        parsed = self._read_model(WebBuildRequest)
        if parsed is None:
            return
        try:
            result = self.server.application.geocode(cast(WebBuildRequest, parsed))
        except (CommandError, WebProviderConfigurationError) as exc:
            self._send_error(HTTPStatus.SERVICE_UNAVAILABLE, str(exc))
            return
        except Exception as exc:
            self._send_error(HTTPStatus.BAD_GATEWAY, str(exc)[:2000])
            return
        self._send_json(result)

    def _handle_address_search(self) -> None:
        parsed = self._read_model(AddressSearchRequest)
        if parsed is None:
            return
        try:
            result = self.server.application.address_search(cast(AddressSearchRequest, parsed))
        except (CommandError, WebProviderConfigurationError) as exc:
            self._send_error(HTTPStatus.SERVICE_UNAVAILABLE, str(exc))
            return
        except Exception as exc:
            self._send_error(HTTPStatus.BAD_GATEWAY, str(exc)[:2000])
            return
        self._send_json(result)

    def _handle_selection(self, job_id: str) -> None:
        parsed = self._read_model(WebSelectionRequest)
        if parsed is None:
            return
        try:
            result = self.server.application.select_candidate(
                job_id, cast(WebSelectionRequest, parsed).candidateId
            )
        except WebRideStateError as exc:
            self._send_error(HTTPStatus.CONFLICT, str(exc))
            return
        self._send_json(result)

    def _handle_stage_avoidance(self, job_id: str) -> None:
        parsed = self._read_model(WebStageAvoidRequest)
        if parsed is None:
            return
        try:
            result = self.server.application.avoid_stage(job_id, cast(WebStageAvoidRequest, parsed))
        except WebRideStateError as exc:
            self._send_error(HTTPStatus.CONFLICT, str(exc))
            return
        self._send_json(result)

    def _read_model(self, model: type[BaseModel]) -> BaseModel | None:
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length")
            return None
        if length <= 0 or length > _MAX_REQUEST_BYTES:
            self._send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request is empty or too large")
            return None
        try:
            body = self.rfile.read(length)
            return model.model_validate_json(body)
        except (ValidationError, ValueError, json.JSONDecodeError) as exc:
            self._send_error(HTTPStatus.BAD_REQUEST, _validation_message(exc))
            return None

    def _serve_run_artifact(self, path: str) -> None:
        parts = path.strip("/").split("/")
        if len(parts) == 3 and parts[0] == "runs" and parts[2] in _SAFE_ARTIFACTS:
            job_id, artifact_name = parts[1], parts[2]
            job = self.server.application.get_job(job_id)
            ride = self.server.application.get_ride(job_id)
            if (job is None or job.status != "complete") and (
                ride is None or ride.get("status") != "complete"
            ):
                self._send_error(HTTPStatus.NOT_FOUND, "Artifact not found")
                return
            output = job.output if job is not None else self.server.application.output_root / job_id
            self._serve_file(
                output / artifact_name,
                allowed_root=output,
                download=artifact_name != "comparison.html",
            )
            return
        if (
            len(parts) == 5
            and parts[0] == "runs"
            and parts[2] == "alternatives"
            and _CANDIDATE_ID_PATTERN.fullmatch(parts[3]) is not None
            and parts[4] in _SAFE_ALTERNATIVE_ARTIFACTS
        ):
            job_id, candidate_id, artifact_name = parts[1], parts[3], parts[4]
            job = self.server.application.get_job(job_id)
            ride = self.server.application.get_ride(job_id)
            record_result = job.result if job is not None else (ride or {}).get("result")
            complete = (job is not None and job.status == "complete") or (
                ride is not None and ride.get("status") == "complete"
            )
            if not complete or _candidate_from_result(record_result, candidate_id) is None:
                self._send_error(HTTPStatus.NOT_FOUND, "Artifact not found")
                return
            output = job.output if job is not None else self.server.application.output_root / job_id
            self._serve_file(
                output / "alternatives" / candidate_id / artifact_name,
                allowed_root=output / "alternatives" / candidate_id,
                download=artifact_name != "route.html",
            )
            return
        else:
            self._send_error(HTTPStatus.NOT_FOUND, "Artifact not found")
            return

    def _serve_current_artifact(self, path: str) -> None:
        name = path.removeprefix("/current/")
        if name not in _SAFE_ARTIFACTS:
            self._send_error(HTTPStatus.NOT_FOUND, "Artifact not found")
            return
        destination = self.server.application.root / "output" / "bakersfield" / "final" / name
        self._serve_file(
            destination,
            allowed_root=destination.parent,
            download=name != "comparison.html",
        )

    def _serve_file(self, path: Path, *, allowed_root: Path, download: bool = False) -> None:
        resolved = _contained_file(path, allowed_root)
        if resolved is None:
            self._send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        try:
            body = resolved.read_bytes()
        except OSError:
            self._send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        content_type = _MIME_TYPES.get(resolved.suffix.lower(), "application/octet-stream")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{resolved.name}"')
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: object, *, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        self.send_header("Referrer-Policy", "no-referrer")
        self.end_headers()
        self.wfile.write(body)

    def _send_error(self, status: HTTPStatus, message: str) -> None:
        self._send_json({"error": message}, status=status)

    def log_message(self, format: str, *args: object) -> None:
        del format, args


def create_server(
    root: Path,
    *,
    port: int = 8765,
    output: Path = Path("output/web"),
    database: Path = Path("rides.sqlite3"),
) -> LocalRideServer:
    """Create a loopback-only server; useful for the CLI and tests."""
    if not 0 <= port <= 65535:
        raise ValueError("port must be between 0 and 65535")
    root = root.resolve()
    application = WebApplication(
        root=root,
        output_root=(root / output).resolve() if not output.is_absolute() else output.resolve(),
        database=(root / database).resolve() if not database.is_absolute() else database.resolve(),
    )
    return LocalRideServer(("127.0.0.1", port), application)


def serve(
    root: Path,
    *,
    port: int = 8765,
    output: Path = Path("output/web"),
    database: Path = Path("rides.sqlite3"),
    env_file: Path | None = Path(".env.local"),
    open_browser: bool = True,
) -> None:
    """Run the private web app until interrupted."""
    root = root.resolve()
    if env_file is not None:
        resolved_env = env_file if env_file.is_absolute() else root / env_file
        _load_env_file(resolved_env)
    server = create_server(root, port=port, output=output, database=database)
    actual_port = server.server_address[1]
    url = f"http://127.0.0.1:{actual_port}"
    print(f"Adventure Ride Builder is available at {url}")
    print("Private local mode: only this computer can connect. Press Ctrl+C to stop.")
    if open_browser:
        threading.Timer(0.4, webbrowser.open, args=(url,)).start()
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping Adventure Ride Builder.")
    finally:
        server.shutdown()
        server.server_close()
        server.application.close()


def _load_env_file(path: Path) -> None:
    """Load simple KEY=VALUE entries without overwriting the caller's environment."""
    if not path.is_file():
        return
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        if line.startswith("export "):
            line = line.removeprefix("export ").lstrip()
        key, separator, value = line.partition("=")
        key = key.strip()
        if not separator or not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", key):
            continue
        value = value.strip()
        if len(value) >= 2 and value[0] == value[-1] and value[0] in {'"', "'"}:
            value = value[1:-1]
        os.environ.setdefault(key, value)


def _trusted_local_host(value: str | None, port: int) -> bool:
    if value is None:
        return False
    try:
        parsed = urlsplit(f"//{value}")
        return parsed.hostname in {"127.0.0.1", "localhost"} and parsed.port == port
    except ValueError:
        return False


def _trusted_local_origin(value: str, port: int) -> bool:
    try:
        parsed = urlsplit(value)
        return (
            parsed.scheme == "http"
            and parsed.hostname in {"127.0.0.1", "localhost"}
            and parsed.port == port
            and not parsed.username
            and not parsed.password
            and parsed.path in {"", "/"}
            and not parsed.query
            and not parsed.fragment
        )
    except ValueError:
        return False


def _contained_file(path: Path, allowed_root: Path) -> Path | None:
    try:
        root = allowed_root.resolve(strict=True)
        candidate = path.resolve(strict=True)
        candidate.relative_to(root)
    except (OSError, ValueError):
        return None
    return candidate if candidate.is_file() else None


def _load_bakersfield_preset(root: Path) -> tuple[RideTemplate, list[POI]]:
    ride = root / "examples" / "rides" / "bakersfield_spicy_sandwich.yaml"
    pois = root / "examples" / "pois" / "bakersfield_hot_chicken.yaml"
    if not ride.is_file() or not pois.is_file():
        raise ValueError("the Bakersfield preset files are not available in this workspace")
    return RideTemplateLoader().load(ride), FilePOIImporter().import_pois(pois)


def _hydrate_known_poi_coordinates(root: Path, pois: list[POI]) -> list[POI]:
    """Reuse verified local coordinates when a form address matches the POI catalog."""
    known_by_address = {
        _normalized_address_key(known.address): known
        for known in _local_poi_catalog(root)
        if known.address and known.coordinate is not None
    }
    if not known_by_address:
        return pois
    hydrated: list[POI] = []
    for poi in pois:
        known = known_by_address.get(_normalized_address_key(poi.address)) if poi.address else None
        if poi.coordinate is not None or known is None:
            hydrated.append(poi)
            continue
        hydrated.append(
            poi.model_copy(
                update={
                    "latitude": known.latitude,
                    "longitude": known.longitude,
                    "source": f"{poi.source or 'local web form'}; verified local POI catalog",
                }
            )
        )
    return hydrated


def _search_local_poi_catalog(root: Path, query: str, limit: int) -> list[dict[str, object]]:
    """Return quick, deterministic name/address matches from checked-in local POIs."""
    needle = _normalized_search_text(query)
    address_needle = _normalized_address_key(query)
    if not needle:
        return []
    matches: list[tuple[tuple[int, int, str], dict[str, object]]] = []
    for poi in _local_poi_catalog(root):
        coordinate = poi.coordinate
        if coordinate is None or not poi.address:
            continue
        name = _normalized_search_text(poi.name)
        address = _normalized_search_text(poi.address)
        combined = f"{name} {address}"
        token_match = all(token in combined for token in needle.split())
        normalized_address_match = bool(
            address_needle and address_needle in _normalized_address_key(poi.address)
        )
        if (
            needle not in name
            and needle not in address
            and not token_match
            and not normalized_address_match
        ):
            continue
        rank = (
            0 if name.startswith(needle) else 1 if needle in name else 2,
            min(
                name.find(needle) if needle in name else len(name),
                address.find(needle) if needle in address else len(address),
            ),
            poi.name.casefold(),
        )
        matches.append(
            (
                rank,
                {
                    "label": poi.name,
                    "address": poi.address,
                    "lat": coordinate.latitude,
                    "lon": coordinate.longitude,
                    "source": "local catalog",
                    "verified": True,
                },
            )
        )
    ordered = [suggestion for _, suggestion in sorted(matches, key=lambda item: item[0])]
    return _dedupe_address_suggestions(ordered, limit)


def _local_poi_catalog(root: Path) -> tuple[POI, ...]:
    catalog_path = (root / "examples" / "pois" / "bakersfield_hot_chicken.yaml").resolve()
    return _load_local_poi_catalog(catalog_path)


@lru_cache(maxsize=8)
def _load_local_poi_catalog(catalog_path: Path) -> tuple[POI, ...]:
    """Load immutable local suggestions once per server workspace."""
    if not catalog_path.is_file():
        return ()
    return tuple(FilePOIImporter().import_pois(catalog_path))


def _matches_verified_local_coordinate(
    root: Path,
    address: str | None,
    coordinate: Coordinate,
) -> bool:
    """Verify a submitted pin only against the configured address-and-coordinate pair."""
    if not address:
        return False
    key = _normalized_address_key(address)
    for poi in _local_poi_catalog(root):
        known = poi.coordinate
        if known is None or not poi.address or _normalized_address_key(poi.address) != key:
            continue
        return (
            abs(known.latitude - coordinate.latitude) <= 0.00001
            and abs(known.longitude - coordinate.longitude) <= 0.00001
        )
    return False


def _dedupe_address_suggestions(
    suggestions: list[dict[str, object]], limit: int
) -> list[dict[str, object]]:
    """Remove repeated provider/catalog hits by normalized address or nearby coordinate."""
    deduped: list[dict[str, object]] = []
    seen_addresses: set[str] = set()
    seen_coordinates: set[tuple[float, float]] = set()
    for suggestion in suggestions:
        address_value = suggestion.get("address")
        lat_value = suggestion.get("lat")
        lon_value = suggestion.get("lon")
        if not isinstance(address_value, str) or not isinstance(lat_value, int | float):
            continue
        if not isinstance(lon_value, int | float):
            continue
        address = _normalized_address_key(address_value)
        coordinate = (round(float(lat_value), 5), round(float(lon_value), 5))
        if address in seen_addresses or coordinate in seen_coordinates:
            continue
        seen_addresses.add(address)
        seen_coordinates.add(coordinate)
        deduped.append(suggestion)
        if len(deduped) >= limit:
            break
    return deduped


def _normalized_search_text(value: str) -> str:
    collapsed_possessive = re.sub(r"['\u2019]", "", value.casefold())
    return " ".join(re.findall(r"[a-z0-9]+", collapsed_possessive))


def _provider_suggestion_address(query: str, label: str) -> str:
    """Keep a precise typed street number when a provider label omits it."""
    match = re.search(r"(?:^|,\s*)(\d{1,6}[a-z]?)\s+(?=[a-z0-9])", query, flags=re.IGNORECASE)
    if match is None:
        return label
    house_number = match.group(1)
    if re.search(rf"\b{re.escape(house_number)}\b", label, flags=re.IGNORECASE):
        return label
    return query.strip()


def _normalized_address_key(address: str) -> str:
    """Create a conservative match key while ignoring suite spelling and punctuation."""
    without_unit = re.sub(
        r"(?:\b(?:apartment|apt|suite|ste|unit)\b|#)\s*[a-z0-9-]+",
        " ",
        address.casefold(),
    )
    aliases = {
        "avenue": "ave",
        "boulevard": "blvd",
        "california": "ca",
        "drive": "dr",
        "highway": "hwy",
        "lane": "ln",
        "road": "rd",
        "street": "st",
    }
    tokens = re.findall(r"[a-z0-9]+", without_unit)
    return " ".join(aliases.get(token, token) for token in tokens)


def _apply_web_distance_preferences(
    template: RideTemplate, request: WebBuildRequest
) -> RideTemplate:
    minimum, maximum = request.preferred_bounds
    return template.model_copy(
        update={
            "target_distance": Distance(value=request.target_miles, unit=DistanceUnit.MILES),
            "preferred_distance_minimum": Distance(value=minimum, unit=DistanceUnit.MILES),
            "preferred_distance_maximum": Distance(value=maximum, unit=DistanceUnit.MILES),
            "distance_targeting": template.distance_targeting.model_copy(
                update={"priority": request.distance_priority}
            ),
        }
    )


def _apply_web_coordinates(
    template: RideTemplate, pois: list[POI], request: WebBuildRequest
) -> list[POI]:
    """Apply user-confirmed preset pin positions without changing preset metadata."""
    submitted: dict[str, tuple[float, float]] = {}
    if request.start_lat is not None and request.start_lon is not None:
        submitted[template.start] = (request.start_lat, request.start_lon)
    for poi_id, stop in zip(template.stops, request.stops, strict=False):
        if stop.lat is not None and stop.lon is not None:
            submitted[poi_id] = (stop.lat, stop.lon)
    return [
        poi.model_copy(
            update={
                "latitude": submitted[poi.id][0],
                "longitude": submitted[poi.id][1],
                "source": f"{poi.source or 'preset'}; user-confirmed web pin",
            }
        )
        if poi.id in submitted
        else poi
        for poi in pois
    ]


def _bakersfield_browser_preset() -> dict[str, object]:
    return {
        "id": "bakersfield-hot-chicken",
        "name": "Bakersfield Spicy Chicken Sandwich Loop",
        "startName": "Quailwood Park",
        "startAddress": "7400 Quailwood Dr, Bakersfield, CA 93309",
        "targetMiles": 39,
        "preferredMinimumMiles": 35,
        "preferredMaximumMiles": 43,
        "distancePriority": "balanced",
        "loop": True,
        "optimizeOrder": False,
        "stops": [
            {
                "name": "Angry Chickz - Calloway",
                "address": "2765 Calloway Dr, Suite 100, Bakersfield, CA 93312",
            },
            {
                "name": "Dave's Hot Chicken",
                "address": "5291 Gosford Rd, Bakersfield, CA 93313",
            },
            {
                "name": "Stupid Wings",
                "address": "2625 Mount Vernon Ave, Suite 106, Bakersfield, CA 93306",
            },
            {
                "name": "Jollibee",
                "address": "5520 Stockdale Hwy, Bakersfield, CA 93309",
            },
            {
                "name": "Chick-fil-A",
                "address": "5260 Stockdale Hwy, Bakersfield, CA 93309",
            },
        ],
    }


def _unique_slug(name: str, used: set[str]) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.casefold()).strip("-") or "stop"
    candidate = base
    suffix = 2
    while candidate in used:
        candidate = f"{base}-{suffix}"
        suffix += 1
    used.add(candidate)
    return candidate


def _optional_rounded_feet(value: object) -> int | None:
    return round(float(value) * 3.28084) if isinstance(value, int | float) else None


def _load_manifest_candidates(output: Path) -> list[RouteCandidate]:
    """Load only candidates named by this build's manifest, never stale glob matches."""
    output = output.resolve()
    try:
        manifest = json.loads((output / "manifest.json").read_text(encoding="utf-8"))
        candidate_ids = manifest["candidate_ids"]
        artifacts = manifest.get("artifacts", [])
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError) as exc:
        raise ValueError("the route manifest is missing or invalid") from exc
    if not isinstance(candidate_ids, list) or not all(
        isinstance(candidate_id, str) and _CANDIDATE_ID_PATTERN.fullmatch(candidate_id) is not None
        for candidate_id in candidate_ids
    ):
        raise ValueError("the route manifest contains invalid candidate IDs")
    artifact_paths: dict[str, Path] = {}
    if isinstance(artifacts, list):
        for artifact in artifacts:
            if not isinstance(artifact, dict) or artifact.get("kind") != "candidate-json":
                continue
            raw_path = artifact.get("path")
            if not isinstance(raw_path, str):
                continue
            path = Path(raw_path).resolve()
            try:
                path.relative_to(output)
            except ValueError:
                continue
            try:
                candidate = RouteCandidate.model_validate_json(path.read_text(encoding="utf-8"))
            except (OSError, TypeError, ValueError, ValidationError):
                continue
            artifact_paths[candidate.id] = path
    candidates: list[RouteCandidate] = []
    for candidate_id in candidate_ids:
        route_path = output / "alternatives" / candidate_id / "route.json"
        if not route_path.is_file():
            route_path = artifact_paths.get(candidate_id, route_path)
        try:
            candidate = RouteCandidate.model_validate_json(route_path.read_text(encoding="utf-8"))
        except (OSError, TypeError, ValueError, ValidationError) as exc:
            raise ValueError(f"candidate artifact is missing or invalid: {candidate_id}") from exc
        if candidate.id != candidate_id:
            raise ValueError(f"candidate artifact ID does not match manifest: {candidate_id}")
        candidates.append(candidate)
    return candidates


def _candidate_summary(
    job_id: str, candidate: RouteCandidate, template: RideTemplate
) -> dict[str, object]:
    quality = candidate.quality
    waypoint_names = {waypoint.poi_id: waypoint.name for waypoint in candidate.waypoints}
    stages = [
        _stage_summary(index, stage, waypoint_names)
        for index, stage in enumerate(candidate.stages, start=1)
    ]
    warnings: list[str] = []
    if quality is None:
        warnings.append("Route-wide quality metrics are unavailable")
    else:
        limits = template.quality_limits
        if quality.major_road_percent is not None and (
            quality.major_road_percent > limits.max_major_arterial_percent
        ):
            warnings.append(
                f"Major-road exposure is {quality.major_road_percent:.1f}% "
                f"(preferred maximum {limits.max_major_arterial_percent:.1f}%)"
            )
        if quality.repeated_edge_percent > limits.max_repeated_road_percent:
            warnings.append(
                f"Repeated roadway is {quality.repeated_edge_percent:.1f}% "
                f"(preferred maximum {limits.max_repeated_road_percent:.1f}%)"
            )
        if quality.disconnected:
            warnings.append("The route geometry is disconnected")
        if quality.straight_line_fallback:
            warnings.append("The route contains straight-line fallback geometry")
    warning_stages = [stage for stage in stages if stage["warnings"]]
    base = f"/runs/{job_id}/alternatives/{candidate.id}"
    downloads = {
        "GPX (universal)": f"{base}/route.gpx",
        "GPX (Ride with GPS)": f"{base}/route-ride-with-gps.gpx",
        "GPX (Garmin)": f"{base}/route-garmin.gpx",
        "GPX (Komoot)": f"{base}/route-komoot.gpx",
        "GPX (staged)": f"{base}/route-staged.gpx",
        "JSON": f"{base}/route.json",
        "GeoJSON": f"{base}/route.geojson",
        "CSV": f"{base}/route.csv",
        "Ride notes": f"{base}/route-notes.md",
    }
    strategy = candidate.strategy or "route"
    return {
        "candidateId": candidate.id,
        "name": _strategy_label(strategy),
        "strategy": strategy,
        "score": candidate.score,
        "distanceMiles": round(candidate.metrics.distance_meters / 1609.344, 2),
        "climbingFeet": _optional_rounded_feet(candidate.metrics.elevation_gain_meters),
        "bikeInfrastructurePercent": _optional_float(
            quality.bike_infrastructure_percent if quality is not None else None
        ),
        "majorRoadPercent": _optional_float(
            quality.major_road_percent if quality is not None else None
        ),
        "repeatedRoadPercent": _optional_float(
            quality.repeated_edge_percent if quality is not None else None
        ),
        "maxStageMajorRoadPercent": _maximum_stage_major_road(candidate),
        "zigzagCount": quality.zigzag_count if quality is not None else None,
        "navigationSimplicityScore": (
            quality.navigation_simplicity_score if quality is not None else None
        ),
        "warnings": warnings,
        "stages": stages,
        "stageWarnings": warning_stages,
        "recommendationBadges": [],
        "mapUrl": f"{base}/route.html",
        "comparisonMapUrl": f"/runs/{job_id}/comparison.html",
        "geojsonUrl": f"{base}/route.geojson",
        "downloads": downloads,
    }


def _stage_summary(
    stage_index: int, stage: RouteStage, waypoint_names: dict[str, str]
) -> dict[str, object]:
    quality = stage.quality
    warnings: list[dict[str, object]] = []
    for issue_index, issue in enumerate(stage.issues, start=1):
        warnings.append(
            {
                "id": f"stage-{stage_index}-issue-{issue_index}",
                "kind": issue.kind,
                "message": issue.message,
                "severity": issue.severity,
                "startIndex": issue.start_index,
                "endIndex": issue.end_index,
                "details": issue.details,
            }
        )
    point_count = len(stage.geometry.points)
    major = quality.major_road_percent if quality is not None else None
    repeated = quality.repeated_edge_percent if quality is not None else None
    bike = quality.bike_infrastructure_percent if quality is not None else None
    if major is not None and major >= _MAJOR_ROAD_WARNING_PERCENT:
        warnings.append(
            _synthetic_stage_warning(
                stage_index,
                "major-road",
                f"{major:.1f}% of this stage uses major roads",
                point_count,
                {"majorRoadPercent": major},
            )
        )
    if repeated is not None and repeated >= _REPEATED_ROAD_WARNING_PERCENT:
        warnings.append(
            _synthetic_stage_warning(
                stage_index,
                "repeated-road",
                f"{repeated:.1f}% of this stage repeats roadway",
                point_count,
                {"repeatedRoadPercent": repeated},
            )
        )
    if bike is not None and bike <= _LOW_BIKE_INFRASTRUCTURE_PERCENT:
        warnings.append(
            _synthetic_stage_warning(
                stage_index,
                "low-bike-infrastructure",
                f"Only {bike:.1f}% of this stage uses bike infrastructure",
                point_count,
                {"bikeInfrastructurePercent": bike},
            )
        )
    return {
        "stageIndex": stage_index,
        "fromPoiId": stage.from_poi_id,
        "toPoiId": stage.to_poi_id,
        "fromName": waypoint_names.get(stage.from_poi_id, stage.from_poi_id),
        "toName": waypoint_names.get(stage.to_poi_id, stage.to_poi_id),
        "distanceMiles": round(stage.metrics.distance_meters / 1609.344, 2),
        "bikeInfrastructurePercent": _optional_float(bike),
        "majorRoadPercent": _optional_float(major),
        "repeatedRoadPercent": _optional_float(repeated),
        "warnings": warnings,
    }


def _synthetic_stage_warning(
    stage_index: int,
    kind: str,
    message: str,
    point_count: int,
    details: dict[str, float],
) -> dict[str, object]:
    return {
        "id": f"stage-{stage_index}-{kind}",
        "kind": kind,
        "message": message,
        "severity": "warning",
        "startIndex": 0,
        "endIndex": max(point_count - 1, 1),
        "details": details,
    }


def _recommended_alternatives(
    candidates: list[dict[str, object]], target_distance_meters: float
) -> list[dict[str, object]]:
    """Assign recommendation badges without inventing duplicate route choices."""
    if not candidates:
        return []
    safer = min(candidates, key=_safer_candidate_key)
    balanced = candidates[0]
    target_miles = target_distance_meters / 1609.344
    distance_focused = min(
        candidates,
        key=lambda candidate: abs(
            _numeric(candidate.get("distanceMiles"), default=float("inf")) - target_miles
        ),
    )
    badges_by_id: dict[str, list[str]] = {}
    role_winners = (
        ("Safer", safer),
        ("Balanced", balanced),
        ("Distance-focused", distance_focused),
    )
    for badge, candidate in role_winners:
        badges_by_id.setdefault(str(candidate["candidateId"]), []).append(badge)
    for candidate in candidates:
        candidate["recommendationBadges"] = badges_by_id.get(str(candidate["candidateId"]), [])
    alternatives: list[dict[str, object]] = []
    added: set[str] = set()
    for _, winner in role_winners:
        candidate_id = str(winner["candidateId"])
        if candidate_id in added:
            continue
        added.add(candidate_id)
        card = dict(winner)
        badges = badges_by_id[candidate_id]
        card["name"] = badges[0]
        card["label"] = badges[0]
        card["badges"] = badges
        card["description"] = _recommendation_description(badges)
        card["recommendationBadges"] = badges
        alternatives.append(card)
    for candidate in candidates:
        candidate_id = str(candidate["candidateId"])
        if candidate_id in added:
            continue
        added.add(candidate_id)
        card = dict(candidate)
        label = str(candidate.get("name") or _strategy_label(str(candidate.get("strategy"))))
        card["label"] = label
        card["badges"] = [label]
        card["description"] = (
            f"Generated with the {label} strategy; compare its measured route quality "
            "before selecting it."
        )
        alternatives.append(card)
    return alternatives


def _recommendation_description(badges: list[str]) -> str:
    descriptions = {
        "Safer": (
            "Lowest worst-stage major-road exposure; ties favor lower route-wide exposure, "
            "more bike infrastructure, then less repeated roadway."
        ),
        "Balanced": "Top range-aware overall ranking among the distinct routes found.",
        "Distance-focused": (
            "Closest to your requested ride distance among the distinct routes found."
        ),
    }
    return " ".join(descriptions[badge] for badge in badges)


def _safer_candidate_key(candidate: dict[str, object]) -> tuple[float, float, float, float]:
    """Prefer worst-stage safety first, then route exposure, infrastructure, repetition."""
    return (
        _numeric(candidate.get("maxStageMajorRoadPercent"), default=float("inf")),
        _numeric(candidate.get("majorRoadPercent"), default=float("inf")),
        -_numeric(candidate.get("bikeInfrastructurePercent"), default=float("-inf")),
        _numeric(candidate.get("repeatedRoadPercent"), default=float("inf")),
    )


def _legacy_selected_result(candidate: dict[str, object]) -> dict[str, object]:
    return {
        key: candidate.get(key)
        for key in (
            "distanceMiles",
            "climbingFeet",
            "score",
            "bikeInfrastructurePercent",
            "majorRoadPercent",
            "repeatedRoadPercent",
            "warnings",
            "stageWarnings",
            "mapUrl",
            "comparisonMapUrl",
            "geojsonUrl",
            "downloads",
        )
    }


def _candidate_from_result(result: object, candidate_id: object) -> dict[str, object] | None:
    if not isinstance(result, dict) or not isinstance(candidate_id, str):
        return None
    candidates = result.get("candidates")
    if not isinstance(candidates, list):
        return None
    for candidate in candidates:
        if isinstance(candidate, dict) and candidate.get("candidateId") == candidate_id:
            return candidate
    return None


def _selected_candidate_from_result(
    result: object, candidate_id: object
) -> dict[str, object] | None:
    selected = _candidate_from_result(result, candidate_id)
    if selected is not None:
        return selected
    if isinstance(result, dict) and isinstance(result.get("selectedCandidate"), dict):
        return cast(dict[str, object], result["selectedCandidate"])
    return None


def _selected_download(selected: dict[str, object] | None, label: str) -> str | None:
    if selected is None or not isinstance(selected.get("downloads"), dict):
        return None
    value = cast(dict[str, object], selected["downloads"]).get(label)
    return value if isinstance(value, str) else None


def _distinct_geometry_candidates(candidates: list[RouteCandidate]) -> list[RouteCandidate]:
    """Keep ranked candidates only when their complete routed geometry differs."""
    distinct: list[RouteCandidate] = []
    for candidate in candidates:
        if any(route_candidate_geometry_equivalent(candidate, existing) for existing in distinct):
            continue
        distinct.append(candidate)
    return distinct


def _requested_stage_warning(
    result: dict[str, object],
    candidate_id: str,
    warning_id: str | None,
    stage_index: int | None,
) -> tuple[int, dict[str, object]]:
    candidate = _candidate_from_result(result, candidate_id)
    if candidate is None or not isinstance(candidate.get("stages"), list):
        raise WebRideStateError("Candidate stage details are unavailable")
    stages = cast(list[object], candidate["stages"])
    if warning_id is not None:
        for stage in stages:
            if not isinstance(stage, dict) or not isinstance(stage.get("warnings"), list):
                continue
            for warning in cast(list[object], stage["warnings"]):
                if isinstance(warning, dict) and warning.get("id") == warning_id:
                    return int(stage["stageIndex"]), cast(dict[str, object], warning)
        raise WebRideStateError("Warning is not part of the selected route")
    if stage_index is None or stage_index > len(stages):
        raise WebRideStateError("Stage is not part of the selected route")
    stage = stages[stage_index - 1]
    if not isinstance(stage, dict):
        raise WebRideStateError("Candidate stage details are unavailable")
    return stage_index, {
        "id": f"stage-{stage_index}-full",
        "kind": "stage",
        "startIndex": 0,
        "endIndex": 1_000_000,
    }


def _stage_exposure(stage: RouteStage) -> tuple[float, float, float]:
    quality = stage.quality
    if quality is None:
        return 100.0, 100.0, 0.0
    return (
        quality.major_road_percent if quality.major_road_percent is not None else 100.0,
        quality.repeated_edge_percent,
        quality.bike_infrastructure_percent
        if quality.bike_infrastructure_percent is not None
        else 0.0,
    )


def _candidate_exposure(candidate: RouteCandidate) -> tuple[float, float, float]:
    quality = candidate.quality
    if quality is None:
        return 100.0, 100.0, 0.0
    return (
        quality.major_road_percent if quality.major_road_percent is not None else 100.0,
        quality.repeated_edge_percent,
        quality.bike_infrastructure_percent
        if quality.bike_infrastructure_percent is not None
        else 0.0,
    )


def _corresponding_stage(
    candidate: RouteCandidate,
    current: RouteStage,
    reference_points: list[Coordinate],
) -> tuple[int, RouteStage] | None:
    exact = [
        (index, stage)
        for index, stage in enumerate(candidate.stages, start=1)
        if stage.from_poi_id == current.from_poi_id and stage.to_poi_id == current.to_poi_id
    ]
    reversed_matches = [
        (index, stage)
        for index, stage in enumerate(candidate.stages, start=1)
        if stage.from_poi_id == current.to_poi_id and stage.to_poi_id == current.from_poi_id
    ]
    matches = exact or reversed_matches
    if matches:
        return min(
            matches,
            key=lambda item: (
                -polyline_overlap_percent(reference_points, item[1].geometry.points),
                *_stage_exposure(item[1])[:2],
            ),
        )
    overlapping = [
        (
            polyline_overlap_percent(reference_points, stage.geometry.points),
            index,
            stage,
        )
        for index, stage in enumerate(candidate.stages, start=1)
    ]
    if not overlapping:
        return None
    overlap, index, stage = max(overlapping, key=lambda item: item[0])
    return (index, stage) if overlap > 0 else None


def _material_stage_improvement(
    current: tuple[float, float, float],
    alternative: tuple[float, float, float],
    overlap_percent: float,
) -> bool:
    major_improvement = current[0] - alternative[0]
    repeated_improvement = current[1] - alternative[1]
    bike_improvement = alternative[2] - current[2]
    overlap_reduction = 100.0 - overlap_percent
    exposure_improved = (
        major_improvement >= _MATERIAL_EXPOSURE_PERCENT
        or repeated_improvement >= _MATERIAL_EXPOSURE_PERCENT
        or bike_improvement >= _MATERIAL_BIKE_IMPROVEMENT_PERCENT
    )
    no_material_regression = (
        alternative[0] <= current[0] + 2
        and alternative[1] <= current[1] + 2
        and alternative[2] >= current[2] - 5
    )
    return (
        overlap_reduction >= _MATERIAL_OVERLAP_REDUCTION_PERCENT
        and exposure_improved
        and no_material_regression
    )


def _geometry_section(
    points: list[Coordinate], *, start_index: int = 0, end_index: int | None = None
) -> list[Coordinate]:
    if len(points) < 2:
        return list(points)
    start = max(0, min(start_index, len(points) - 2))
    end = len(points) - 1 if end_index is None else max(start + 1, min(end_index, len(points) - 1))
    return points[start : end + 1]


def _candidate_points(candidate: RouteCandidate) -> list[Coordinate]:
    points: list[Coordinate] = []
    for stage in candidate.stages:
        stage_points = list(stage.geometry.points)
        if (
            points
            and stage_points
            and points[-1].latitude == stage_points[0].latitude
            and points[-1].longitude == stage_points[0].longitude
        ):
            stage_points = stage_points[1:]
        points.extend(stage_points)
    return points


def _coordinate_provenance(
    original: POI,
    resolved: POI,
    *,
    submitted_source: str | None = None,
    catalog_verified: bool = False,
) -> tuple[str, bool]:
    if original.coordinate is not None:
        if catalog_verified:
            return "local catalog", True
        if submitted_source and submitted_source.casefold() != "local catalog":
            return submitted_source, False
        return "submitted", False
    if "verified local POI catalog" in (resolved.source or ""):
        return "local catalog", True
    return resolved.source or "routing provider", False


def _maximum_stage_major_road(candidate: RouteCandidate) -> float | None:
    values = [
        stage.quality.major_road_percent
        for stage in candidate.stages
        if stage.quality is not None and stage.quality.major_road_percent is not None
    ]
    return max(values) if values else None


def _strategy_label(strategy: str) -> str:
    return strategy.replace("-", " ").replace("_", " ").title()


def _optional_float(value: object) -> float | None:
    return float(value) if isinstance(value, int | float) else None


def _numeric(value: object, *, default: float) -> float:
    return float(value) if isinstance(value, int | float) else default


def _integer(value: object, *, default: int) -> int:
    return int(value) if isinstance(value, int | float) else default


def _current_route_summary(path: Path) -> dict[str, object] | None:
    try:
        candidate = json.loads(path.read_text(encoding="utf-8"))
        metrics = candidate["metrics"]
        stages = candidate["stages"]
        return {
            "distanceMiles": round(float(metrics["distance_meters"]) / 1609.344, 2),
            "stageCount": len(stages),
        }
    except (KeyError, OSError, TypeError, ValueError, json.JSONDecodeError):
        return None


def _validation_message(exc: Exception) -> str:
    if isinstance(exc, ValidationError):
        first = exc.errors(include_url=False)[0]
        location = ".".join(str(part) for part in first["loc"])
        return f"{location}: {first['msg']}" if location else str(first["msg"])
    return "The request is not valid JSON"
