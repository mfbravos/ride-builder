# Example adventures

These checked-in examples exercise each supported POI input shape and both fixed and automatic
ride templates.

| Ride | POIs | Demonstrates |
| --- | --- | --- |
| `rides/portland_coffee_roulette.yaml` | `pois/portland_coffee.csv` | Automatic theme selection, optimized order, CSV typing |
| `rides/portland_public_art_loop.json` | `pois/portland_public_art.geojson` | JSON ride template, GeoJSON Feature/Point import |
| `rides/portland_park_picnic.yaml` | `pois/portland_parks.json` | Fixed selection, optimized order, wrapped JSON POI collection |
| `rides/bakersfield_hot_chicken.yaml` | `pois/bakersfield_hot_chicken.yaml` | Six-stop hot-chicken itinerary and verified corridor shaping |
| `rides/bakersfield_spicy_sandwich.yaml` | `pois/bakersfield_hot_chicken.yaml` | Five-stop sandwich itinerary, distance targeting, local-web preset |

Validate them without a provider account:

```bash
ridebuilder validate examples/rides/portland_coffee_roulette.yaml
ridebuilder validate-pois examples/pois/portland_coffee.csv
```

The Portland names are fictional and their coordinates are illustrative development data. The
Bakersfield preset uses real destinations and sourced corridor geometry, but it is not a claim
about current business status, construction, road access, or ride safety. Verify those details
before riding any generated route.

Loading the Bakersfield preset in the local page does not immediately route it: first review the
verified start/restaurant pins and adjust any entrance that is wrong. Editing the form creates a
normal custom ride, which still receives route/stage quality analysis but receives verified
corridor credit only where the retained configuration and routed geometry support it. Route
badges and warnings compare measured generated candidates; they do not certify that any route or
business is currently suitable, accessible, or safe.
