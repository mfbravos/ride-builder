# Operations and release checks

## Persistent state

`ridebuilder build` initializes a SQLite database automatically. Schema version 1 contains POIs,
build runs, ranked candidates, artifact records, and expiring provider cache entries. Keep the
database outside ephemeral output directories when build history or cache reuse matters. SQLite
WAL mode supports ordinary concurrent readers; serialize heavy write workloads at the process or
job layer.

Successful geocoding values default to a 30-day TTL and routes to seven days. Cache keys contain
normalized inputs and never API keys. Provider errors are not cached. Deleting the database is a
safe way to force fresh requests, but also removes build history.

The local web app stores each completed build under its configured output root as a `web-...`
directory containing `ride.json` and candidate artifacts. Recent-rides history is reconstructed
from completed local records, can reopen the full result, and retains the selected candidate
across server restarts. Back up or
move the complete ride directory when keeping a route; deleting it removes that ride from local
history and its download links. These files can contain names, addresses, coordinates, and route
geometry, so treat the output root as private data even though the server binds only to loopback.
The local HTTP boundary also validates the loopback Host and port, requires JSON for every write,
checks browser Origin/Fetch Metadata when present, and resolves artifact paths inside their
allow-listed roots.

## Credentials and live smoke tests

- GraphHopper: `GRAPHHOPPER_API_KEY`
- openrouteservice: `ORS_API_KEY` or `OPENROUTESERVICE_API_KEY`
- Valhalla: no key by default; use `--api-key-env NAME` for a keyed deployment

Keys are read from the environment and are not accepted as CLI values, serialized in manifests,
or included in cache keys. A minimal live smoke should use checked-in, already-geocoded POIs,
conservative `--rate-limit` settings, and a disposable output directory. CI remains offline and
uses mocked provider transports.

The web form and history never need a public network listener. Address autocomplete checks the
local Bakersfield POI catalog first, waits until typing pauses, and uses the persistent geocoding
cache before a GraphHopper request. Identical in-flight searches are coalesced, every autocomplete
field shares one provider throttle, and empty results are cached briefly. Selecting a suggestion
carries its coordinates and provenance into the confirmation step, avoiding a duplicate lookup.
The on-page control can disable provider autocomplete while retaining local suggestions. With it
enabled, partial search text, addresses, and route requests can leave the computer for GraphHopper
when they are not already satisfied by verified local coordinates or cache. Confirm the displayed
pins before building; the server derives “verified” from configured local address-and-coordinate
data only—it is not a statement about business status or route safety.

The CLI defaults GraphHopper to a conservative 0.1 requests per second so multi-stage builds
remain within free-plan enforcement. Rate limiting is applied to each underlying stage request,
not merely to the aggregate candidate operation.

The GraphHopper adapter defaults to the `bike` profile supported by free accounts and does not
send flexible-mode custom models. Applications with paid standard or custom profiles can supply
a complete `profile_map` and `enable_custom_model=True` when constructing the adapter
programmatically.

## Quality-aware live comparison

For a checked-in fixed itinerary, archive the old normalized winner and pass it explicitly:

```bash
ridebuilder build ride.yaml pois.yaml \
  --provider graphhopper \
  --output output/quality \
  --database rides.sqlite3 \
  --baseline output/baseline_distance_optimized/winner.json
```

Review `comparison.md`, `route_decisions.md`, `baseline_comparison.md`, and
`comparison.html` together. A target-range match is not sufficient by itself: repeated roads,
unexplained loops, U-turns, disconnected geometry, fixed order, and return-to-start must also be
checked. Corridor geometry must retain its cited source; do not hand-draw missing links.

For distance-targeted builds, inspect the actual routed result rather than the pre-route estimate.
Balanced/Strict corridor extensions are API-budgeted, preserve contiguous corridor order, and are
quality-gated after routing. Strict mode deliberately fails with the closest achieved mileage
when no candidate reaches the preferred range; it never silently downgrades to Flexible.

## Local experience acceptance check

Before treating a local-page change as ready:

1. Find one known local POI and one uncatalogued address by keyboard, select each suggestion, and
   verify the selected coordinates are reused during confirmation.
2. Enter a custom start and stops, resolve them, and verify that routing cannot begin until the
   displayed coordinates are confirmed.
3. Move a pin or edit its latitude/longitude and verify the confirmed value reaches the build.
4. Check that route cards contain distinct geometry and that Safer, Balanced, and Distance badges
   match measured candidate tradeoffs rather than fixed card positions.
5. Select each candidate and verify its map, route metrics, stage warnings, and downloads change
   together.
6. Exercise **Avoid this stage** once with a materially improved candidate and once without one;
   the latter must explain that no honest alternative exists.
7. Download universal, Ride with GPS, Garmin-compatible, Komoot, and staged GPX files for the
   selected candidate and inspect the expected track-segment structure.
8. Restart the local server and verify a completed ride can be reopened with its selected route,
   timestamps, mileage, map, warnings, and GPX links intact.

All generated routes require human safety review. Check the full geometry in a current map and
verify traffic, surfaces, crossings, closures, construction, legal access, weather, and personal
riding ability before using an export for navigation. A low measured major-road percentage or a
Safer badge is not a guarantee that a route is safe.

## Release gate

Run the same checks as CI:

```bash
python -m pytest
ruff check .
mypy src
python -m build
```

The tag workflow repeats all checks, builds source and wheel distributions, and uploads them as
workflow artifacts. It deliberately does not publish to a package index.
