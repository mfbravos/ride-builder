# File formats

All file boundaries use UTF-8, reject unsupported suffixes, and wrap decode/validation failures
in a format-specific error. Domain validation remains strict: unknown POI fields, incomplete
coordinate pairs, invalid URLs, and out-of-range values are rejected.

## Ride templates

`RideTemplateLoader` accepts `.yaml`, `.yml`, and `.json`. The root is one ride-template object;
the same Pydantic schema and cross-field rules apply to both encodings.

Distance-aware templates may provide a preferred range and a targeting policy:

```yaml
preferred_distance_minimum: 58 miles
target_distance: 62 miles
preferred_distance_maximum: 66 miles
distance_targeting:
  priority: balanced # flexible, balanced, or strict
  extension_candidate_limit: 4
  maximum_extension_corridors: 2
```

The target must lie inside the preferred range. `flexible` keeps quality-first ordering,
`balanced` prefers an in-range quality-compliant candidate but permits a fallback, and `strict`
requires an in-range result. Automatic mileage extensions use only explicitly configured
verified bicycle/scenic-bikeway corridors; arbitrary geometry is never fabricated.

## POI imports

`FilePOIImporter` dispatches by suffix:

| Suffix | Root/record shape |
| --- | --- |
| `.yaml`, `.yml` | Array of POI objects, or an object containing only `pois: [...]` |
| `.json` | Array of POI objects, or an object containing only `"pois": [...]` |
| `.csv` | Header row using fields from the POI model |
| `.geojson` | `FeatureCollection` of `Point` features; POI fields live in `properties` |

CSV uses `longitude` and `latitude` columns. `tags` is a semicolon- or pipe-separated list;
`opening_hours` is a JSON object encoded in one cell. Boolean `active` values accept
`true/false`, `yes/no`, or `1/0`. Empty optional cells use domain defaults.

For GeoJSON, `[longitude, latitude]` comes from the Point geometry. `id` may be in properties or
the Feature's top-level `id`. Properties win when both are present. Non-Point features are
rejected rather than approximated.

Every importer rejects empty collections and duplicate POI IDs.

## Route exports

`RouteFileExporter` dispatches by destination suffix:

| Suffix | Output |
| --- | --- |
| `.gpx` | GPX 1.1 named waypoints plus one merged track by default, with selectable compatibility profiles and namespaced metrics/extensions |
| `.json` | Complete normalized `RouteCandidate`, suitable for lossless reload |
| `.geojson` | FeatureCollection with one LineString per stage, bbox, and candidate metadata |
| `.csv` | One row per geometry point with candidate, stage, POI, coordinate, and metric fields |

All exporters write a same-directory temporary file and atomically replace the destination, so
serialization or write failures do not leave a partially replaced artifact.

### GPX compatibility profiles

| Profile | Waypoints | Track segments | Route element |
| --- | --- | --- | --- |
| `universal` (default) | Named stops | One merged, deduplicated segment | No |
| `ride_with_gps` | Named stops | One merged, deduplicated segment | No |
| `komoot` | Named stops | One merged, deduplicated segment | No |
| `staged` | Named stops | One segment per route stage | No |
| `advanced_route` | Named stops | One merged, deduplicated segment | Dense routed geometry |

The exporter never creates timestamps. Track-point elevation is included only when present in
normalized provider geometry. Before any route element is written, validation rejects a route
that consists only of POIs, is much sparser than the track, or has suspiciously large gaps.

The local interface exports every generated candidate independently. `route.gpx` is the
candidate's universal file, `route-ride-with-gps.gpx` uses `ride_with_gps`,
`route-komoot.gpx` uses `komoot`, and `route-staged.gpx` uses `staged`.
`route-garmin.gpx` intentionally uses the conservative `universal` structure rather than
introducing a nominal profile with different geometry. Selecting a route changes the browser's
download targets to that candidate's directory; it does not rewrite or relabel the ranked winner.

## Local ride history

Each local web build writes a UTF-8 `ride.json` record beside its artifacts. The object includes a
schema version, safe local ride ID, build status and timestamps, the validated form request,
candidate result summaries, and `selectedCandidateId`. Candidate summaries link only to
allow-listed artifacts under that ride directory. The record is local application state rather
than a portable route format; use normalized candidate JSON for lossless route interchange.

Custom form rides and checked-in presets both produce normalized `RouteCandidate` JSON with
attached route and stage quality analysis. Unknown provider classifications remain null or
unavailable and are never converted into favorable values for display or export.

## Normalized route JSON

The CLI treats JSON route inputs as serialized `RouteCandidate` objects, not raw provider
responses. Provider payloads must first pass through a routing adapter so geometry and units are
normalized and credentials/provider diagnostics cannot leak into exported artifacts.
