# Quickstart

This workflow loads a declarative ride and POIs, asks one routing adapter for diversified
candidates, and writes every human/machine-readable output.

Install development and map dependencies:

```bash
python -m pip install -e '.[dev,phase3]'
```

Choose and configure a provider. Keep API keys outside ride and POI files:

```python
import asyncio
import os
from pathlib import Path

from ridebuilder.candidates import DiversifiedCandidateGenerator
from ridebuilder.config import RideTemplateLoader
from ridebuilder.exporters import RouteFileExporter
from ridebuilder.importers import FilePOIImporter
from ridebuilder.maps import FoliumMapGenerator
from ridebuilder.reporting import MarkdownReportGenerator
from ridebuilder.routing import OpenRouteServiceProvider


async def build() -> None:
    template = RideTemplateLoader().load(Path("examples/rides/portland_coffee_roulette.yaml"))
    pois = FilePOIImporter().import_pois(Path("examples/pois/portland_coffee.csv"))

    async with OpenRouteServiceProvider(os.environ["ORS_API_KEY"]) as provider:
        candidates = await DiversifiedCandidateGenerator(provider).generate(template, pois)

    output = Path("output")
    exporter = RouteFileExporter()
    exporter.export(candidates[0], output / "winner.gpx")
    exporter.export(candidates[0], output / "winner.json")
    exporter.export(candidates[0], output / "winner.geojson")
    exporter.export(candidates[0], output / "winner.csv")

    report = MarkdownReportGenerator().render(template, candidates)
    output.mkdir(parents=True, exist_ok=True)
    (output / "comparison.md").write_text(report, encoding="utf-8")
    FoliumMapGenerator().render(template, candidates, pois, output / "comparison.html")


asyncio.run(build())
```

The provider returns all route geometry. The application never substitutes straight-line or
synthetic geometry after a routing failure. Tests use explicit offline/mock providers so they do
not consume API quota.

## Post-routing CLI

The JSON export is the durable handoff into offline commands:

```bash
ridebuilder export-route output/winner.json output/winner.gpx
ridebuilder export output/winner.json --format gpx --profile ride_with_gps
ridebuilder report \
  examples/rides/portland_coffee_roulette.yaml \
  output/winner.json output/alternate.json \
  --output output/comparison.md
ridebuilder map \
  examples/rides/portland_coffee_roulette.yaml \
  examples/pois/portland_coffee.csv \
  output/winner.json output/alternate.json \
  --output output/comparison.html
```

## Operational notes

- Public geocoders require rate limiting, caching, and an identifying user agent.
- Provider preference flags are best effort unless the candidate contains a metric that can be
  checked as a hard constraint.
- Folium HTML references web-hosted map assets/tiles and therefore needs connectivity when the
  generated page is opened.
- Example names are fictional and coordinates are illustrative. Validate real-world road access,
  opening hours, safety, and land-use permissions before riding.
