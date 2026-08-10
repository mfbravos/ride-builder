# Adventure Ride Builder

Adventure Ride Builder is a provider-agnostic Python platform for designing cycling
adventures around points of interest. The completed four-phase foundation provides strict
domain/configuration models, geocoding, three routing adapters, route construction and
diversification, modular scoring, human reports, interactive maps, typed provider failures,
multi-format POI imports and route exports, durable SQLite run/cache storage, and a complete
build CLI.

## Private local web app

The easiest way to use the project is the localhost-only web interface. It reads an existing
`.env.local`, keeps provider credentials on the server side, and never binds to the public
network:

```bash
source .venv/bin/activate
ridebuilder web
```

Open <http://127.0.0.1:8765> if the browser does not open automatically. The page provides a
guided start/stops form, a checked-in Bakersfield preset, explicit preferred minimum/maximum
mileage, and Flexible, Balanced, or Strict distance priority. Start typing a place name or street
address to get keyboard-accessible suggestions. Known Bakersfield stops are matched immediately
from the local catalog; other searches use GraphHopper and its persistent cache. Selecting a
suggestion reuses its coordinates instead of geocoding the same place again, and selecting a
known stop also fills an empty stop-name field. Before routing, the page shows every resolved
coordinate for confirmation. Pins can be dragged (or adjusted with the coordinate fields and
keyboard) so a restaurant, trailhead, or park entrance can be corrected before provider quota is
spent on route alternatives.

Every preset and custom build receives the same geometry and provider-metadata quality analysis.
After a build, the page presents only geometry-distinct alternatives and assigns explanatory
Safer, Balanced, and Distance badges where those roles are supported by the generated results.
The labels describe measured tradeoffs among the available candidates; they are not safety
certifications. Any remaining genuinely different candidates stay available under their
generation-strategy names, while duplicate paths never become cosmetic choices. Selecting an
option updates its map, route metrics, stage-by-stage warnings, and downloads. **Avoid this
stage** searches every stage of each existing candidate, including reordered stops, and switches
only when the warned segment's geometry overlap and measured exposure materially improve; when
no such candidate exists, the page says so instead of claiming it created a safer reroute.

Completed builds and the selected candidate are retained in local ride history and can be reopened
after restarting the server. Each candidate
has universal, Ride with GPS, Garmin-compatible, Komoot, and staged GPX downloads, plus JSON,
GeoJSON, CSV, a map, and route notes. Press `Ctrl+C` in the terminal to stop the server. Use
`ridebuilder web --no-open --port 9000` to choose a different local port.

The interface and ride history stay on this computer, but autocomplete text, addresses, and
confirmed coordinates are sent to the selected geocoding/routing provider when a local or cached
match is unavailable. Provider credentials remain server-side. The server accepts only loopback
Host values and same-origin JSON writes. Generated
routes are planning aids, not safety approvals: inspect every warning and
the complete route against current traffic, closures, construction, access rules, and riding
conditions before riding.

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

The default `universal` GPX contains named Start/Finish and POI waypoints plus the complete
routed geometry in one continuous, deduplicated track segment. It deliberately omits the GPX
route element because cycling sites can connect sparse route points with diagonal straight
lines. Provider/route-metric extensions remain namespaced, and point elevations are preserved
when the routing provider supplies them. No timestamps are fabricated.

Compatibility profiles can be selected without another provider request:

```bash
ridebuilder export winner.json --format gpx --profile ride_with_gps
ridebuilder export-route winner.json staged.gpx --profile staged
ridebuilder export-route winner.json advanced.gpx --profile advanced_route
```

`universal`, `ride_with_gps`, and `komoot` all use one merged track and no route element.
`staged` keeps one track segment per stage for analysis. `advanced_route` includes a route
element, but populates it with the full routed geometry and runs sparse-route validation first.
The local Garmin download uses the same conservative merged-track structure as `universal`.
Adapter tests use mocked HTTP transports and do not consume provider quota.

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
directly. Strategies cover provider road quality, bicycle infrastructure, corridor continuity,
navigation simplicity, the soft distance range, stage balance, route coherence, repeated roads,
artificial detours, and climbing. Distance is not allowed to hide weak route quality in the
breakdown.

Create comparison outputs with:

```python
from pathlib import Path

from ridebuilder.maps import FoliumMapGenerator
from ridebuilder.reporting import MarkdownReportGenerator

report = MarkdownReportGenerator().render(template, candidates)
FoliumMapGenerator().render(template, candidates, pois, Path("candidates.html"))
```

The map uses toggleable candidates, distinct stage colors, numbered POI markers, preferred
corridor overlays, highlighted major/repeated/suspicious segments, and a quality summary panel.
Folium is kept in the `phase3` extra so routing-only installations do not pull in its
visualization stack.

The local page builds the same normalized candidates. It does not create cosmetic alternatives:
duplicate geometry is collapsed before route choices are labeled, and every displayed metric,
warning, map, and export comes from the selected candidate itself.

## Quality-aware fixed routes

Fixed-order rides can declare verified LineString or MultiLineString corridors and restrict each
stage preference to selected candidate strategies. Multi-segment corridors preserve their real
sections and use the routing provider only to connect gaps; no straight-line geometry is emitted.
Five named strategies (`balanced`, `bike_infrastructure`, `scenic`, `low_stress`, and
`distance_target`) can therefore compare direct stages against meaningful corridor alternatives
without changing stop order.

When every base candidate misses the preferred mileage range, Balanced and Strict modes can
plan a bounded number of longer, contiguous sections on explicitly configured `bike_path`,
`bike_lane`, or `scenic_bikeway` corridors. Interior shaping points keep the provider on the
verified geometry. Each routed extension is discarded if it introduces low-value short
diversions, increases zigzag density, exceeds the configured repetition/major-road limits, or
misses the requested bicycle-infrastructure floor. A stage-level flow repair can substitute a
cleaner verified-corridor stage from another base strategy before adding mileage. Flexible remains quality-first;
Balanced ranks an in-range compliant route ahead of out-of-range fallbacks; Strict returns an
error when no compliant route reaches the range.

```yaml
preferred_distance_minimum: 58 miles
target_distance: 62 miles
preferred_distance_maximum: 66 miles
distance_targeting:
  priority: balanced
  extension_candidate_limit: 4
  maximum_extension_corridors: 2
  maximum_repeated_road_percent: 20
  maximum_low_value_short_diversions: 0
  maximum_zigzags: 12
  minimum_bike_infrastructure_percent: 40
```

The quality analyzer distinguishes evidence sources:

- GraphHopper `road_class`, `surface`, `road_environment`, and `bike_network` path details are
  provider-reported when present.
- Bicycle infrastructure from configured corridors is counted only where the routed geometry
  overlaps externally verified bikeway geometry.
- Detour ratio, net progress, repeated edges, U-turns, parallel returns, sharp turns, and loop
  shapes are geometry-derived inferences and are labeled as such.
- Protected-lane status, posted speed, and scenic value are not claimed unless a configured
  source explicitly verifies them. Missing classifications remain unavailable.

Endpoint access patterns and deliberate corridor circuits remain visible as documented flags,
but are not counted as artificial mileage. Unexplained loops and returns still reduce route
coherence and can trigger configurable warnings or rejection.

Short leave-and-rejoin diversions are evaluated as explicit navigation decisions. By default, a
section under 0.5 miles that leaves a named road or inferred corridor, adds at least two turns,
and rejoins it within 0.75 miles is penalized unless it gains a bicycle facility, overlaps a
verified corridor, bypasses a reported hazard, materially lowers estimated traffic stress, or is
necessary within 0.25 miles of a destination. Missing crossing or hazard evidence is reported as
unavailable rather than invented. Configure the behavior in ride YAML:

```yaml
route_simplicity:
  minimum_useful_diversion_miles: 0.5
  short_diversion_turn_limit: 2
  same_corridor_return_distance_miles: 0.75
route_flow:
  reward_same_corridor_per_mile: 1.5
  penalty_turns_within_0_2_miles: -2
  penalty_same_road_rejoin: -5
  penalty_zigzag: -6
  reward_continuous_bike_path: 3
destination_access:
  exemption_radius_miles: 0.25
```

Decision reports list turn density, nearby-turn clusters, corridor continuity, navigation
simplicity, and a review for every detected short diversion. The comparison map places
low-value diversions in red and retained safety/access diversions in green, with separate winner
and alternative-candidate layers.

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
ridebuilder export winner.json --format gpx --profile ride_with_gps
ridebuilder report ride.yaml winner.json alternate.json --output comparison.md
ridebuilder map ride.yaml pois.csv winner.json alternate.json --output comparison.html
```

Ride templates may make the default explicit and override named profiles:

```yaml
gpx:
  compatibility_mode: universal
  include_waypoints: true
  merge_track_segments: true
  include_route_element: false
gpx_profiles:
  staged:
    include_waypoints: true
    merge_track_segments: false
    include_route_element: false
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

Pass `--baseline path/to/winner.json` to generate `baseline_comparison.md`. Every build also
writes `route_decisions.md`, up to the requested number of geometry-distinct ranked candidates,
an interactive comparison map, and the winner in GPX, JSON, GeoJSON, and CSV. Each candidate has
its own directory under `alternatives/` with its map, notes, normalized data, and universal,
Ride with GPS, Garmin-compatible, Komoot, and staged GPX files. The local page points downloads
at the currently selected candidate rather than silently exporting the score-ranked winner.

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
