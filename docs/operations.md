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

## Credentials and live smoke tests

- GraphHopper: `GRAPHHOPPER_API_KEY`
- openrouteservice: `ORS_API_KEY` or `OPENROUTESERVICE_API_KEY`
- Valhalla: no key by default; use `--api-key-env NAME` for a keyed deployment

Keys are read from the environment and are not accepted as CLI values, serialized in manifests,
or included in cache keys. A minimal live smoke should use checked-in, already-geocoded POIs,
conservative `--rate-limit` settings, and a disposable output directory. CI remains offline and
uses mocked provider transports.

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
