"""Command-line entry point."""

import argparse
import asyncio
import json
import os
import sqlite3
import sys
from collections.abc import Sequence
from pathlib import Path

from pydantic import ValidationError

from ridebuilder.candidates import CandidateGenerationError, DiversifiedCandidateGenerator
from ridebuilder.config import ConfigurationError, RideTemplateLoader
from ridebuilder.exporters import ExportError, RouteFileExporter
from ridebuilder.exporters.common import atomic_write_text
from ridebuilder.geocoding import NominatimGeocoder
from ridebuilder.importers import FilePOIImporter, POIImportError
from ridebuilder.maps import FoliumMapGenerator, MapRenderError
from ridebuilder.models import POI, RideTemplate, RouteCandidate
from ridebuilder.providers import ProviderError
from ridebuilder.reporting import MarkdownReportGenerator
from ridebuilder.routing import (
    AsyncRateLimiter,
    CachedRoutingProvider,
    GraphHopperProvider,
    OpenRouteServiceProvider,
    RoutingProvider,
    ValhallaProvider,
)
from ridebuilder.storage import SQLiteStore


class CommandError(RuntimeError):
    """A CLI input or artifact is invalid."""


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="ridebuilder")
    subcommands = parser.add_subparsers(dest="command", required=True)
    validate = subcommands.add_parser("validate", help="validate a ride YAML or JSON file")
    validate.add_argument("ride", type=Path)

    validate_pois = subcommands.add_parser(
        "validate-pois", help="validate a YAML, JSON, CSV, or GeoJSON POI collection"
    )
    validate_pois.add_argument("pois", type=Path)

    export_route = subcommands.add_parser(
        "export-route", help="convert a normalized route JSON artifact"
    )
    export_route.add_argument("route", type=Path, help="normalized RouteCandidate JSON")
    export_route.add_argument("destination", type=Path, help=".gpx, .geojson, .csv, or .json")

    report = subcommands.add_parser("report", help="compare normalized route JSON artifacts")
    report.add_argument("ride", type=Path)
    report.add_argument("routes", type=Path, nargs="+")
    report.add_argument("--output", "-o", type=Path)

    map_command = subcommands.add_parser("map", help="render route JSON artifacts as HTML")
    map_command.add_argument("ride", type=Path)
    map_command.add_argument("pois", type=Path)
    map_command.add_argument("routes", type=Path, nargs="+")
    map_command.add_argument("--output", "-o", type=Path, required=True)

    build = subcommands.add_parser(
        "build", help="generate, rank, persist, and export route candidates"
    )
    build.add_argument("ride", type=Path)
    build.add_argument("pois", type=Path)
    build.add_argument(
        "--provider",
        required=True,
        choices=("graphhopper", "openrouteservice", "valhalla"),
    )
    build.add_argument("--output", "-o", type=Path, required=True)
    build.add_argument("--database", type=Path, default=Path(".ridebuilder.sqlite3"))
    build.add_argument(
        "--api-key-env",
        help="environment variable containing the provider key (never pass a key directly)",
    )
    build.add_argument("--base-url", help="override the routing provider base URL")
    build.add_argument(
        "--nominatim-user-agent",
        help="enable Nominatim geocoding for Valhalla with this identifying user agent",
    )
    build.add_argument(
        "--rate-limit",
        type=_positive_float,
        help="maximum provider operations per second",
    )
    build.add_argument("--no-map", action="store_true", help="skip interactive HTML map")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        if args.command == "validate":
            template = RideTemplateLoader().load(args.ride)
            print(f"Valid ride template: {template.name}")
            return 0
        if args.command == "validate-pois":
            pois = FilePOIImporter().import_pois(args.pois)
            active = sum(poi.active for poi in pois)
            categories = len({poi.category for poi in pois})
            print(f"Valid POIs: {len(pois)} total, {active} active, {categories} categories")
            return 0
        if args.command == "export-route":
            candidate = _load_candidate(args.route)
            destination = RouteFileExporter().export(candidate, args.destination)
            print(f"Exported route: {destination}")
            return 0
        if args.command == "report":
            template = RideTemplateLoader().load(args.ride)
            candidates = [_load_candidate(route) for route in args.routes]
            rendered = MarkdownReportGenerator().render(template, candidates)
            if args.output is None:
                print(rendered, end="")
            else:
                if args.output.suffix.lower() not in {".md", ".markdown"}:
                    raise CommandError("report output must use .md or .markdown")
                atomic_write_text(args.output, rendered, format_name="Markdown")
                print(f"Wrote report: {args.output}")
            return 0
        if args.command == "map":
            template = RideTemplateLoader().load(args.ride)
            pois = FilePOIImporter().import_pois(args.pois)
            candidates = [_load_candidate(route) for route in args.routes]
            destination = FoliumMapGenerator().render(template, candidates, pois, args.output)
            print(f"Wrote map: {destination}")
            return 0
        if args.command == "build":
            template = RideTemplateLoader().load(args.ride)
            pois = FilePOIImporter().import_pois(args.pois)
            result = asyncio.run(_run_build(args, template, pois))
            print(
                f"Built {result.candidate_count} candidates with {result.provider}; "
                f"run {result.run_id}; artifacts: {result.output}"
            )
            return 0
    except (
        CandidateGenerationError,
        CommandError,
        ConfigurationError,
        ExportError,
        MapRenderError,
        POIImportError,
        ProviderError,
        sqlite3.Error,
    ) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except ImportError:
        print("error: map rendering requires the 'phase3' dependency extra", file=sys.stderr)
        return 2
    return 2


def _load_candidate(path: Path) -> RouteCandidate:
    try:
        raw_text = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise CommandError(f"could not read route artifact '{path}': {exc}") from exc
    try:
        return RouteCandidate.model_validate_json(raw_text)
    except ValidationError as exc:
        raise CommandError(f"invalid route artifact '{path}':\n{exc}") from exc


class _BuildResult:
    def __init__(self, run_id: str, provider: str, candidate_count: int, output: Path) -> None:
        self.run_id = run_id
        self.provider = provider
        self.candidate_count = candidate_count
        self.output = output


async def _run_build(
    args: argparse.Namespace, template: RideTemplate, pois: list[POI]
) -> _BuildResult:
    raw_provider = _create_provider(args)
    rate = args.rate_limit or _default_rate_limit(args.provider)
    with SQLiteStore(args.database) as store:
        provider = CachedRoutingProvider(
            raw_provider,
            store,
            rate_limiter=AsyncRateLimiter(rate),
        )
        store.upsert_pois(pois)
        run = store.create_run(template, provider.name)
        try:
            candidates = await DiversifiedCandidateGenerator(provider).generate(template, pois)
            artifacts = _write_build_artifacts(
                args.output,
                template,
                pois,
                candidates,
                include_map=not args.no_map,
            )
            for kind, path in artifacts:
                store.add_artifact(run.id, kind, path)
            manifest_path = _write_manifest(
                args.output,
                run.id,
                provider,
                candidates,
                artifacts,
                args.database,
            )
            store.add_artifact(run.id, "manifest", manifest_path)
            store.complete_run(run.id, candidates)
            return _BuildResult(run.id, provider.name, len(candidates), args.output.resolve())
        except Exception as exc:
            store.fail_run(run.id, str(exc))
            raise
        finally:
            await provider.aclose()


def _write_build_artifacts(
    output: Path,
    template: RideTemplate,
    pois: list[POI],
    candidates: list[RouteCandidate],
    *,
    include_map: bool,
) -> list[tuple[str, Path]]:
    output = output.resolve()
    exporter = RouteFileExporter()
    artifacts: list[tuple[str, Path]] = []
    for rank, candidate in enumerate(candidates, start=1):
        path = exporter.export(candidate, output / "candidates" / f"{rank:02d}-{candidate.id}.json")
        artifacts.append(("candidate-json", path))

    winner = candidates[0]
    for suffix in (".gpx", ".json", ".geojson", ".csv"):
        path = exporter.export(winner, output / f"winner{suffix}")
        artifacts.append((f"winner-{suffix.removeprefix('.')}", path))

    report = MarkdownReportGenerator().render(template, candidates)
    report_path = atomic_write_text(
        output / "comparison.md", report, format_name="Markdown"
    )
    artifacts.append(("comparison-markdown", report_path))
    if include_map:
        map_path = FoliumMapGenerator().render(
            template, candidates, pois, output / "comparison.html"
        )
        artifacts.append(("comparison-map", map_path))
    return artifacts


def _write_manifest(
    output: Path,
    run_id: str,
    provider: CachedRoutingProvider,
    candidates: list[RouteCandidate],
    artifacts: list[tuple[str, Path]],
    database: Path,
) -> Path:
    payload = {
        "schema_version": 1,
        "run_id": run_id,
        "provider": provider.name,
        "provider_capabilities": provider.capabilities.model_dump(mode="json"),
        "database": str(database.resolve()),
        "winner_id": candidates[0].id,
        "candidate_ids": [candidate.id for candidate in candidates],
        "artifacts": [
            {"kind": kind, "path": str(path.resolve())} for kind, path in artifacts
        ],
    }
    content = json.dumps(payload, indent=2, ensure_ascii=False, sort_keys=True) + "\n"
    return atomic_write_text(output.resolve() / "manifest.json", content, format_name="JSON")


def _create_provider(args: argparse.Namespace) -> RoutingProvider:
    if args.provider == "graphhopper":
        key = _provider_key(args.api_key_env or "GRAPHHOPPER_API_KEY")
        options = {"base_url": args.base_url} if args.base_url else {}
        return GraphHopperProvider(key, **options)
    if args.provider == "openrouteservice":
        environment_name = args.api_key_env or "ORS_API_KEY"
        ors_key = os.getenv(environment_name)
        if ors_key is None and args.api_key_env is None:
            environment_name = "OPENROUTESERVICE_API_KEY"
            ors_key = os.getenv(environment_name)
        if not ors_key:
            raise CommandError(f"provider credential is missing: set {environment_name}")
        options = {"base_url": args.base_url} if args.base_url else {}
        return OpenRouteServiceProvider(ors_key, **options)

    geocoder = (
        NominatimGeocoder(user_agent=args.nominatim_user_agent)
        if args.nominatim_user_agent
        else None
    )
    options = {"base_url": args.base_url} if args.base_url else {}
    valhalla_key = _provider_key(args.api_key_env) if args.api_key_env else None
    return ValhallaProvider(api_key=valhalla_key, geocoder=geocoder, **options)


def _provider_key(environment_name: str) -> str:
    key = os.getenv(environment_name)
    if not key:
        raise CommandError(f"provider credential is missing: set {environment_name}")
    return key


def _default_rate_limit(provider: str) -> float:
    if provider == "graphhopper":
        return 0.1
    return 5.0 if provider == "openrouteservice" else 2.0


def _positive_float(value: str) -> float:
    parsed = float(value)
    if parsed <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return parsed


if __name__ == "__main__":
    raise SystemExit(main())
