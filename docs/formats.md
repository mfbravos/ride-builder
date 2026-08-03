# File formats

All file boundaries use UTF-8, reject unsupported suffixes, and wrap decode/validation failures
in a format-specific error. Domain validation remains strict: unknown POI fields, incomplete
coordinate pairs, invalid URLs, and out-of-range values are rejected.

## Ride templates

`RideTemplateLoader` accepts `.yaml`, `.yml`, and `.json`. The root is one ride-template object;
the same Pydantic schema and cross-field rules apply to both encodings.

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
| `.gpx` | GPX 1.1 track; one segment per route stage, with namespaced metrics/extensions |
| `.json` | Complete normalized `RouteCandidate`, suitable for lossless reload |
| `.geojson` | FeatureCollection with one LineString per stage, bbox, and candidate metadata |
| `.csv` | One row per geometry point with candidate, stage, POI, coordinate, and metric fields |

All exporters write a same-directory temporary file and atomically replace the destination, so
serialization or write failures do not leave a partially replaced artifact.

## Normalized route JSON

The CLI treats JSON route inputs as serialized `RouteCandidate` objects, not raw provider
responses. Provider payloads must first pass through a routing adapter so geometry and units are
normalized and credentials/provider diagnostics cannot leak into exported artifacts.
