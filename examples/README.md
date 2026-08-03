# Example adventures

These checked-in examples exercise each supported POI input shape and both fixed and automatic
ride templates.

| Ride | POIs | Demonstrates |
| --- | --- | --- |
| `rides/portland_coffee_roulette.yaml` | `pois/portland_coffee.csv` | Automatic theme selection, optimized order, CSV typing |
| `rides/portland_public_art_loop.json` | `pois/portland_public_art.geojson` | JSON ride template, GeoJSON Feature/Point import |
| `rides/portland_park_picnic.yaml` | `pois/portland_parks.json` | Fixed selection, optimized order, wrapped JSON POI collection |

Validate them without a provider account:

```bash
ridebuilder validate examples/rides/portland_coffee_roulette.yaml
ridebuilder validate-pois examples/pois/portland_coffee.csv
```

Names are fictional and coordinates are illustrative development data. They are not curated for
current business status, road access, land permissions, or ride safety. Real adventures should
verify every one of those details before generating a navigational route.
