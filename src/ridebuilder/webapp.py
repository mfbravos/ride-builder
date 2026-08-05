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
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import ClassVar
from urllib.parse import unquote, urlsplit

from pydantic import BaseModel, ConfigDict, Field, ValidationError, model_validator

from ridebuilder.cli import _run_build
from ridebuilder.config import RideTemplateLoader
from ridebuilder.importers import FilePOIImporter
from ridebuilder.models import (
    POI,
    Distance,
    DistancePriority,
    DistanceTargetingOptions,
    DistanceUnit,
    POISelection,
    RideTemplate,
    RouteConstraints,
    StopOrder,
)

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


class WebBuildRequest(BaseModel):
    """Validated browser request for a private ride build."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(default="My Adventure Ride", min_length=1, max_length=120)
    start_name: str = Field(default="Start / Finish", min_length=1, max_length=120)
    start_address: str = Field(min_length=1, max_length=300)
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
            candidate_count=1,
            constraints=RouteConstraints(
                prefer_bike_paths=True,
                prefer_paved=True,
                avoid_highways=True,
                avoid_stairs=True,
            ),
        )
        return template, pois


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
        self._executor.submit(self._build, job)
        return job

    def get_job(self, job_id: str) -> WebJob | None:
        with self._lock:
            return self.jobs.get(job_id)

    def _build(self, job: WebJob) -> None:
        job.status = "building"
        job.message = "Geocoding stops and comparing bicycle routes"
        try:
            if job.request.preset == "bakersfield-hot-chicken":
                template, pois = _load_bakersfield_preset(self.root)
                template = _apply_web_distance_preferences(template, job.request)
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
            winner = json.loads((job.output / "winner.json").read_text(encoding="utf-8"))
            metrics = winner["metrics"]
            quality = winner.get("quality") or {}
            job.run_id = outcome.run_id
            job.result = {
                "name": template.name,
                "distanceMiles": round(float(metrics["distance_meters"]) / 1609.344, 2),
                "climbingFeet": _optional_rounded_feet(metrics.get("elevation_gain_meters")),
                "score": winner.get("score"),
                "bikeInfrastructurePercent": quality.get("bike_infrastructure_percent"),
                "majorRoadPercent": quality.get("major_road_percent"),
                "distancePriority": template.distance_targeting.priority.value,
                "mapUrl": f"/runs/{job.id}/comparison.html",
                "downloads": {
                    "GPX": f"/runs/{job.id}/winner.gpx",
                    "JSON": f"/runs/{job.id}/winner.json",
                    "GeoJSON": f"/runs/{job.id}/winner.geojson",
                    "CSV": f"/runs/{job.id}/winner.csv",
                    "Ride notes": f"/runs/{job.id}/route_decisions.md",
                },
            }
            job.status = "complete"
            job.message = "Your ride is ready"
        except Exception as exc:  # The web boundary must turn all build failures into job state.
            job.status = "failed"
            job.message = "The route could not be built"
            job.error = str(exc)[:2000]

    def close(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)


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
        path = unquote(urlsplit(self.path).path)
        if path in self._ASSETS:
            self._serve_file(_ASSET_ROOT / self._ASSETS[path])
            return
        if path == "/api/config":
            self._send_json(self.server.application.configuration())
            return
        if path.startswith("/api/jobs/"):
            job_id = path.removeprefix("/api/jobs/")
            job = self.server.application.get_job(job_id)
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
        path = unquote(urlsplit(self.path).path)
        if path != "/api/build":
            self._send_error(HTTPStatus.NOT_FOUND, "Page not found")
            return
        try:
            length = int(self.headers.get("Content-Length", "0"))
        except ValueError:
            self._send_error(HTTPStatus.BAD_REQUEST, "Invalid Content-Length")
            return
        if length <= 0 or length > _MAX_REQUEST_BYTES:
            self._send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE, "Request is empty or too large")
            return
        try:
            body = self.rfile.read(length)
            request = WebBuildRequest.model_validate_json(body)
        except (ValidationError, ValueError, json.JSONDecodeError) as exc:
            self._send_error(HTTPStatus.BAD_REQUEST, _validation_message(exc))
            return
        if not os.getenv("GRAPHHOPPER_API_KEY"):
            self._send_error(
                HTTPStatus.SERVICE_UNAVAILABLE,
                "GraphHopper is not configured. Add GRAPHHOPPER_API_KEY to .env.local.",
            )
            return
        job = self.server.application.submit(request)
        self._send_json(job.payload(), status=HTTPStatus.ACCEPTED)

    def _serve_run_artifact(self, path: str) -> None:
        parts = path.strip("/").split("/")
        if len(parts) != 3 or parts[0] != "runs" or parts[2] not in _SAFE_ARTIFACTS:
            self._send_error(HTTPStatus.NOT_FOUND, "Artifact not found")
            return
        job = self.server.application.get_job(parts[1])
        if job is None or job.status != "complete":
            self._send_error(HTTPStatus.NOT_FOUND, "Artifact not found")
            return
        self._serve_file(job.output / parts[2], download=parts[2] != "comparison.html")

    def _serve_current_artifact(self, path: str) -> None:
        name = path.removeprefix("/current/")
        if name not in _SAFE_ARTIFACTS:
            self._send_error(HTTPStatus.NOT_FOUND, "Artifact not found")
            return
        destination = self.server.application.root / "output" / "bakersfield" / "final" / name
        self._serve_file(destination, download=name != "comparison.html")

    def _serve_file(self, path: Path, *, download: bool = False) -> None:
        try:
            body = path.read_bytes()
        except OSError:
            self._send_error(HTTPStatus.NOT_FOUND, "File not found")
            return
        content_type = _MIME_TYPES.get(path.suffix.lower(), "application/octet-stream")
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Content-Security-Policy", "frame-ancestors 'self'")
        if download:
            self.send_header("Content-Disposition", f'attachment; filename="{path.name}"')
        self.end_headers()
        self.wfile.write(body)

    def _send_json(self, payload: object, *, status: HTTPStatus = HTTPStatus.OK) -> None:
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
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


def _load_bakersfield_preset(root: Path) -> tuple[RideTemplate, list[POI]]:
    ride = root / "examples" / "rides" / "bakersfield_spicy_sandwich.yaml"
    pois = root / "examples" / "pois" / "bakersfield_hot_chicken.yaml"
    if not ride.is_file() or not pois.is_file():
        raise ValueError("the Bakersfield preset files are not available in this workspace")
    return RideTemplateLoader().load(ride), FilePOIImporter().import_pois(pois)


def _hydrate_known_poi_coordinates(root: Path, pois: list[POI]) -> list[POI]:
    """Reuse verified local coordinates when a form address matches the POI catalog."""
    catalog_path = root / "examples" / "pois" / "bakersfield_hot_chicken.yaml"
    if not catalog_path.is_file():
        return pois
    catalog = FilePOIImporter().import_pois(catalog_path)
    known_by_address = {
        _normalized_address_key(known.address): known
        for known in catalog
        if known.address and known.coordinate is not None
    }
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
