# Release architecture

## Status

Phase 1 established stable boundaries and validation. Phase 2 implemented network-backed
geocoding/routing, normalized route construction, typed provider errors, and GPX export. Phase 3
adds stop optimization, automatic theme selection, diversified candidate generation, modular
scoring, Markdown comparisons, and interactive Folium maps. Phase 4 completes strict POI import
formats, structured route exports, offline CLI artifact workflows, examples, and end-to-end tests.
The stabilization milestone adds structured provider capabilities, durable SQLite persistence,
successful-response caching, cooperative rate limiting, and a complete build command.
The local-experience milestone adds an explicit coordinate-confirmation boundary, honest
candidate comparison and selection, per-stage review, local ride history, and
selected-candidate exports without introducing a public deployment surface.

## Dependency direction

```text
CLI -> configuration/importers/artifacts -> domain models
CLI -> storage + cached provider -> build artifacts
local web app -> confirmation/build/history APIs -> existing application services
route builder -> routing/geocoding ports -> domain models
candidate generator -> optimizer + route builder + scorer
provider adapters -> HTTP APIs + routing/geocoding ports
file exporters -> exporter port + route candidates
report/map adapters -> normalized candidates + POIs
```

The domain models do not import providers, file formats, HTTP clients, or UI libraries.
Concrete adapters depend inward on protocols; the business layer receives those
adapters through dependency injection.

## Package responsibilities

| Package | Responsibility | Current contents |
| --- | --- | --- |
| `models` | POIs, ride definitions, constraints, route result vocabulary | Pydantic models |
| `config` | Decode and validate declarative ride files | YAML/JSON loader |
| `cli` | User-facing commands | validation, conversion, report, and map artifact workflows |
| `geocoding` | Address-to-coordinate boundary | protocol, result model, Nominatim adapter |
| `routing` | Provider-neutral routing boundary | protocol, shared orchestration, GraphHopper, openrouteservice, and Valhalla adapters |
| `route_builder` | Assemble a route from an ordered adventure | protocol and geocoded/optimized builder |
| `optimization` | Choose or order stops | protocol and nearest-neighbor/2-opt implementation |
| `scoring` | Modular route-quality evaluation | segment metadata and weighted route strategy composition |
| `candidates` | Generate multiple alternatives | fixed/automatic selection and deterministic diversification |
| `quality` | Derive and classify route geometry quality | repetition, turns, loopbacks, coherence, and validation |
| `corridors` | Load externally verified shaping geometry | ordered LineString/MultiLineString selection |
| `importers` | Read POI collections | strict YAML, JSON, CSV, and GeoJSON dispatch |
| `exporters` | Write machine-readable route artifacts | GPX, JSON, GeoJSON, and CSV dispatch |
| `reporting` | Compare candidates for people | protocol and ranked Markdown report |
| `maps` | Render interactive HTML maps | protocol and toggleable Folium layers |
| `storage` | Persist POIs, runs, candidates, artifacts, and cache values | versioned SQLite schema |
| `webapp` / `web_assets` | Private ride setup, review, selection, and history | loopback HTTP boundary plus static HTML/CSS/JS |
| `utils` | Small cross-cutting helpers only | package boundary |

## Architectural decisions

### Everything is a POI

Themes remain strings and categories remain open-ended. A routing provider only receives
coordinates and constraints; it never interprets a theme such as `spicy_chicken`.

### Configuration is strict at the boundary

Unknown fields and invalid combinations fail immediately. Fixed selection requires explicit
stop IDs. Automatic selection requires `minimum_stops`. Distances carry units and are
normalized only for comparison.

### Route geometry is an output, never a guess

`RouteGeometry` requires at least two provider-returned coordinates. No fallback creates a
straight line or synthetic route when a provider fails.

### Provider responses normalize at the adapter boundary

Provider geometry, distance, duration, elevation gain, and turn counts become the same domain
models. Multi-stop routes are assembled from two-point provider stages so stage geometry and
metrics remain exact and POI IDs can be restored by the route builder. Percent metrics remain
`None` unless a provider can supply them reliably.

### Capability gaps are explicit

Adapters translate supported avoid/preference flags and attach candidate notes for preferences
they cannot guarantee. The route builder enforces hard distance, climbing, gravel, and repeated
road constraints only when the normalized result contains the needed metric. Valhalla delegates
text geocoding because its routing service accepts coordinates from a separate geocoder.
Adapters also expose `ProviderCapabilities`, allowing automation to inspect supported profiles,
avoid controls, geocoding, metrics, and native alternatives without parsing prose notes.

### Provider access is cached and throttled

`CachedRoutingProvider` decorates the routing port. Canonical SHA-256 request keys exclude
credentials, cached payloads are revalidated through domain models, failures are never cached,
and expired values are removed on access. Empty geocoding results receive a short negative-cache
TTL so repeated incomplete searches do not repeatedly spend quota. `AsyncRateLimiter` spaces
high-level provider operations; deployments must still configure a rate compatible with their
provider plan. The local autocomplete service coalesces identical in-flight searches and owns one
serialized provider worker and limiter, so concurrent form fields cannot bypass that spacing.

### SQLite owns durable build history

Schema version 1 stores imported POIs, run state, ranked normalized candidates, artifact paths,
and expiring cache values. Foreign keys protect run ownership, candidate ranks are unique within
a run, and run transitions require the existing state to be `running`.

The local interface also writes one bounded `ride.json` history record beside each web build's
artifacts. It records the validated request, build state, candidate summaries, and current
selection so completed rides can be reopened and their selected map/GPX survive a server restart.
Safe ride and candidate identifiers plus resolved-path containment constrain every artifact URL
to its own output directory. The HTTP boundary accepts only loopback Host values, JSON writes,
and same-origin browser requests; this prevents an unrelated website from spending local provider
quota through a cross-origin form post.

### Coordinates are confirmed before route construction

The local workflow separates location resolution from the expensive route build. Autocomplete
checks known checked-in places first; with the explicit provider-search control enabled, local
misses pass through the configured cached geocoder after typing pauses. Selecting a suggestion
carries its coordinate into confirmation without a second provider query. The browser then
displays provenance, editable latitude/longitude fields, and draggable pins. The confirmed
coordinate pairs become normal `POI` inputs for the build, so routing does not silently
reinterpret an address after the person has reviewed its location. The server—not a browser
boolean—derives verified status by matching both normalized address and coordinate against
configured local data. A verified pin therefore describes coordinate provenance, not whether the
destination or route is currently open or safe.

### Failures are typed and sanitized

Authentication, quota, invalid request, malformed response, service availability, missing route,
and unsupported capability failures have distinct exception types. Error messages do not include
request URLs or credentials. No adapter fabricates a route after failure.

### GPX is generated from normalized geometry

The GPX exporter writes GPX 1.1 using a compatibility profile. Universal navigation exports use
named waypoints and one continuous track segment, remove consecutive stage-boundary duplicates,
and omit the route element. The staged analysis profile retains one track segment per route
stage. The advanced-route profile uses dense routed geometry for both track and route elements;
sparse route validation rejects waypoint-only routes, low route-to-track point density, and
large route-point gaps that would produce straight diagonal lines. A namespaced extension
records the profile, provider, aggregate metrics, and stage POI IDs. Writes use a same-directory
temporary file and atomic replacement so a partial export does not replace an existing artifact.

### Optimization is deterministic and explainable

The default optimizer uses WGS84 great-circle distance, nearest-neighbor construction, and 2-opt
improvement. Automatic selection includes only active POIs whose category or tags match the
theme, ranks them by rating/proximity, then rotates selections to create reproducible variants.
Fixed stop order is never silently changed.

### Diversification respects service cost

Automatic candidates vary stop count from `minimum_stops` through the usable pool and rank a
bounded, deterministic local search of stop orders by estimated routed distance before contacting
the provider. Small pools receive an exhaustive permutation search; large pools use bounded
rating/proximity rotations. Provider generation still stops when the requested viable count is
reached rather than exhaustively routing every combination. If fewer distinct variants exist,
usable candidates are returned with an explicit note instead of fabricating alternatives.

### Route choices are distinct and evidence-based

The local interface derives Safer, Balanced, and Distance recommendations from the normalized
candidates that were actually routed and analyzed. Sampling-independent geometry comparison
prevents an identical path from appearing several times merely because provider profiles or point
density differ. Its narrow equivalence tolerance deliberately keeps adjacent road and bike-path
centerlines distinct. A candidate may carry more than one explanatory badge. Distinct candidates
that do not win a recommendation role remain selectable under their generation-strategy labels.
Balanced represents overall ranking, Distance represents target proximity, and Safer minimizes
worst-stage major-road exposure before route-wide exposure, bike infrastructure, and repetition
are used as tie-breakers; none is a certification of real-world safety.

Candidate selection is durable UI state, not a mutation of route geometry. Maps, metrics,
stage-level warnings, and downloads all resolve from the selected candidate's own artifact
directory. The default score-ranked winner remains available, but selection cannot cause a file
from one candidate to be labeled as another.

### Avoid-stage actions fail honestly

A warned stage is compared with the complete geometry of every other already-generated candidate,
so a matching leg can move to a different stage when stop order changes. The action switches
candidates only when geometry overlap and measured road exposure improve by material thresholds.
If no such candidate exists, the API returns an explicit explanation and suggests changing stop
order or distance preferences. It does not splice a straight line,
fabricate a routing constraint, or promise that an unmeasured road is safe.

### Distance extensions remain bounded and evidence-backed

If corridor-aware base candidates all miss a configured preferred range, Balanced and Strict
policies derive a small candidate beam from longer contiguous sections of stage-specific,
externally sourced bicycle corridors. Cumulative-distance sampling retains interior geometry so
the routing provider cannot shortcut a long LineString using only its endpoints. Estimates only
prioritize API calls; actual routed distance and quality decide acceptance. Before extending, a
flow-repair pass may replace a confusing stage with a cleaner verified-corridor version already
routed by another base strategy. Extensions that add low-value diversions, increase zigzag
density, exceed repetition/major-road limits, or fall below configured bicycle-infrastructure
coverage are discarded. Strict filters to actual in-range results, while Balanced may return the
best transparent fallback.

### Missing metrics are not invented

Scoring strategies return components only when their required provider metric and user
preference exist. The weighted mean therefore compares available evidence without treating
unknown bike-path, gravel, climbing, or repetition values as zero. Distance fit is always
available and anchors every score.

Configured corridor overlap is the sole exception to provider-only bicycle-infrastructure
classification: it is accepted only from an explicitly sourced GeoJSON corridor. Geometry-based
loop, turn, parallel-return, repetition, and zigzag metrics are inferences, kept separate from
reported road metadata. GraphHopper street-name path details provide exact corridor identity;
road-class identity is clearly labeled as inferred when names are unavailable. Short
leave-and-rejoin sections are penalized only when navigation cost outweighs measured bicycle,
safety, corridor, stress, or destination-access benefit. Documented endpoint access and verified
corridor circuits remain visible in artifacts but do not count as artificial mileage.

### Human outputs consume normalized candidates

Markdown reports rank routes and show normalized metrics, stage order, and notes. Folium maps
place each candidate in a toggleable feature group, infer missing geocoded marker locations from
route-stage endpoints, escape user text, fit all geometry, and write atomically.

Preset and custom web rides pass through the same candidate-quality analysis before summaries are
created. The browser exposes distance, score, bicycle-infrastructure, major-road, repeated-road,
and zigzag metrics together with stage warnings, preserving `unavailable` when evidence is
missing. Human review remains mandatory because geometry and provider classifications do not
establish current traffic, construction, legal access, or personal suitability.

### File formats converge at domain models

YAML, JSON, CSV, and GeoJSON POI records all validate through `POI`; raw provider data never
enters the importer contract. RouteCandidate JSON is the lossless artifact handoff, while GPX,
GeoJSON, and CSV are projections for navigation, GIS, and tabular tools. Suffix dispatch is
explicit and unknown formats fail before writing.

### Artifact writes are recoverable

Every machine artifact and Folium map is first written to a temporary file in the destination
directory, then atomically replaced. The CLI performs reporting and conversion from normalized
JSON without contacting a provider, making post-routing steps repeatable and safe to automate.

### End-to-end tests remain offline

Integration tests load checked-in examples, build and score multiple routes through an explicit
offline provider, then render every output format. This tests the same ports as production while
guaranteeing that CI does not consume provider quota or mistake invented geometry for a fallback.

### Protocols isolate replaceable adapters

GraphHopper, OpenRouteService, and Valhalla implement the same `RoutingProvider`
protocol. Import/export formats and scoring strategies use equivalent ports, keeping future
SQLite and AI-based components replaceable.

## Post-0.1 opportunities

- Add opt-in, redacted raw-response diagnostics without leaking provider payloads into domain
  models.
- Add provider-native alternative-route parameters when the routing port gains capability
  metadata, allowing more than four distinct fixed-order/profile variants.
- Persist component score breakdowns alongside candidates for richer historical comparisons.
