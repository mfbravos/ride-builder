# Adventure Ride Builder

Adventure Ride Builder is a provider-agnostic Python platform for designing cycling
adventures around points of interest. The completed four-phase foundation provides strict
domain/configuration models, geocoding, three routing adapters, route construction and
diversification, modular scoring, human reports, interactive maps, typed provider failures,
multi-format POI imports and route exports, durable SQLite run/cache storage, and a complete
build CLI.

## Requirements

- Python 3.12+

## Development setup

```bash
python -m venv .venv
source .venv/bin/activate
python -m pip install -e '.[dev,phase3]'
pytest
ruff check .
mypy src
```

Validate a ride template:

```bash
ridebuilder validate tests/fixtures/valid_fixed_ride.yaml
```

Validate an example POI collection:

```bash
ridebuilder validate-pois examples/pois/portland_coffee.csv
```

## Phase 2 API

The routing adapters are:

- `GraphHopperProvider(api_key=...)`
- `OpenRouteServiceProvider(api_key=...)`
- `ValhallaProvider(base_url=..., geocoder=...)`

Valhalla does not include text geocoding; inject any `Geocoder`, such as
`NominatimGeocoder(user_agent=...)`. All network adapters accept an `httpx.AsyncClient` for
connection ownership, test transports, and application-level policies. Provider failures are
reported through typed exceptions in `ridebuilder.providers`.

GraphHopper defaults every application cycling profile to its free-plan-compatible `bike`
profile and omits flexible-mode custom models. Paid accounts can inject a complete `profile_map`
and set `enable_custom_model=True` to use `racingbike`, `mtb`, custom profile IDs, and dynamic
avoidance rules while keeping the provider-neutral application profiles.

`DefaultRouteBuilder` resolves missing POI coordinates, optimizes stops when requested, builds
open, loop, and out-and-back routes, restores POI IDs onto normalized provider stages, and
enforces hard constraints when the required metrics are available.

Export a normalized route candidate with:

```python
from pathlib import Path

from ridebuilder.exporters import GPXExporter

GPXExporter().export(candidate, Path("ride.gpx"))
```

The GPX contains one track segment per route stage plus provider and route-metric extensions.
Adapter tests use mocked HTTP transports; they do not consume provider quota.

## Phase 3 API

`DiversifiedCandidateGenerator` selects fixed or automatic theme-matched stops, creates
deterministic stop-count/order and routing-profile variants, rejects failed or
constraint-violating routes, scores the survivors, and returns them best-first. Automatic rides
rank a bounded local distance search before provider calls, using a configurable road-distance
factor so API quota is spent on orders most likely to match the target:

```python
from ridebuilder.candidates import DiversifiedCandidateGenerator

generator = DiversifiedCandidateGenerator(provider)
candidates = await generator.generate(template, pois)
```

`CompositeRouteScorer` exposes the complete weighted component breakdown when scoring a route
directly. Strategies currently cover target distance, bike paths, surface, climbing, road
variety, and stage balance; metrics a provider does not supply are omitted rather than guessed.

Create comparison outputs with:

```python
from pathlib import Path

from ridebuilder.maps import FoliumMapGenerator
from ridebuilder.reporting import MarkdownReportGenerator

report = MarkdownReportGenerator().render(template, candidates)
FoliumMapGenerator().render(template, candidates, pois, Path("candidates.html"))
```

The map uses toggleable candidate layers, route-stage tooltips, fitted bounds, and escaped POI
markers. Folium is kept in the `phase3` extra so routing-only installations do not pull in its
visualization stack.

## Phase 4 formats and CLI

`FilePOIImporter` reads strict YAML, JSON, CSV, and GeoJSON collections. `RouteFileExporter`
dispatches normalized candidates to GPX 1.1, JSON, GeoJSON, or CSV according to the destination
suffix:

```python
from pathlib import Path

from ridebuilder.exporters import RouteFileExporter
from ridebuilder.importers import FilePOIImporter

pois = FilePOIImporter().import_pois(Path("examples/pois/portland_coffee.csv"))
RouteFileExporter().export(candidates[0], Path("winner.geojson"))
```

Once a normalized route JSON artifact exists, post-routing operations are available from the
CLI without API keys or provider calls:

```bash
ridebuilder export-route winner.json winner.gpx
ridebuilder report ride.yaml winner.json alternate.json --output comparison.md
ridebuilder map ride.yaml pois.csv winner.json alternate.json --output comparison.html
```

Three complete, illustrative Portland adventures live under [`examples/`](examples). Business
names are fictional and coordinates are for development/demo use, not operational navigation.

## Complete build workflow

Provider credentials are read only from environment variables. A build generates ranked
candidates, exports a winner in every supported format, renders comparison artifacts, and records
the run, candidates, artifacts, POIs, and reusable provider cache in SQLite:

```bash
export GRAPHHOPPER_API_KEY="..."
ridebuilder build \
  examples/rides/portland_coffee_roulette.yaml \
  examples/pois/portland_coffee.csv \
  --provider graphhopper \
  --output output/coffee \
  --database rides.sqlite3
```

Use `ORS_API_KEY` (or `OPENROUTESERVICE_API_KEY`) with `--provider openrouteservice`.
Valhalla can run without a key; pass `--nominatim-user-agent 'your-app/contact'` only when POIs
need text geocoding. `--rate-limit` overrides conservative per-provider defaults, and `--no-map`
avoids the optional Folium dependency. Every build writes `manifest.json` for automation.

`ProviderCapabilities` describes profiles, geocoding, avoid flags, returned metrics, and native
alternative support. `CachedRoutingProvider` adds schema-validated success caching and an async
rate limiter to any routing adapter.

See [`docs/architecture.md`](docs/architecture.md) for package boundaries, capability notes,
and implementation decisions. See [`docs/quickstart.md`](docs/quickstart.md) for a complete API
workflow, [`docs/formats.md`](docs/formats.md) for schemas, and
[`docs/operations.md`](docs/operations.md) for persistence and release checks.
