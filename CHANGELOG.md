# Changelog

## 0.1.0 — 2026-08-03

- Add strict ride, POI, route, and constraint models.
- Add GraphHopper, openrouteservice, Valhalla, and Nominatim adapters with typed failures.
- Add route construction, optimization, diversification, modular scoring, reports, and maps.
- Add YAML, JSON, CSV, and GeoJSON POI imports plus GPX, JSON, CSV, and GeoJSON exports.
- Add structured provider capabilities, SQLite run/cache persistence, and rate limiting.
- Add the complete `ridebuilder build` workflow, examples, offline integration tests, and CI.
- Rank automatic stop counts and orders by estimated target distance before provider calls.
- Allow a single candidate for explicitly prescribed itineraries.
- Add provider path-detail normalization and configurable segment/route quality scoring.
- Detect repeated edges, U-turns, parallel returns, disconnected/fallback geometry, and
  unexplained rectangular loops while documenting verified corridor and endpoint-access cases.
- Add strategy-specific, ordered LineString/MultiLineString corridor shaping without changing
  fixed stop order.
- Add quality-aware comparison maps, measurable route-decision and baseline reports, and named
  GPX 1.1 POI/Start/Finish waypoints.
- Add the live Bakersfield hot-chicken fixture using Quailwood Park, verified Kern River,
  Riverlakes, Panorama, and City bikeway geometry.
- Make pytest source-first so installed wheels cannot mask current source changes.
- Add a loopback-only web app with a guided ride form, background builds, an embedded map,
  downloadable artifacts, automatic `.env.local` loading, and a Bakersfield preset.
- Make universal one-segment, waypoint-plus-track GPX the default; add Ride with GPS, Komoot,
  staged, and dense advanced-route profiles with elevation preservation and sparse-route checks.
- Penalize sub-half-mile same-corridor neighborhood diversions and local-street zigzags while
  retaining verified bicycle-facility, safety-bypass, useful-alternative, and destination-access
  exceptions; add corridor-continuity and navigation-simplicity scoring, reports, and map layers.
- Add Flexible, Balanced, and Strict distance policies, bounded target-aware extensions along
  verified bicycle corridors, post-route safety/flow gates, and local-page preferred-range
  controls that correctly override the Bakersfield preset without dropping its corridor data.
- Add a complete local ride-review workflow: verified or provider-resolved coordinate
  confirmation with draggable pins, quality analysis for custom rides, geometry-deduplicated
  Safer/Balanced/Distance choices, selected-candidate maps and metrics, stage warnings, honest
  avoid-stage fallback, persistent local ride history, and candidate-specific universal,
  Ride with GPS, Garmin-compatible, Komoot, and staged exports.
- Harden the loopback web boundary against cross-origin quota use and artifact-path escapes, make
  completed rides reopenable after restart, and search reordered candidate stages when avoiding a
  warned segment.
- Add debounced, keyboard-accessible address search that prefers verified local POIs, falls back
  to cached GraphHopper geocoding, preserves coordinate provenance, and avoids duplicate lookups;
  provider searches share one throttle, coalesce in-flight queries, briefly cache misses, and can
  be disabled from the page without disabling local suggestions.
