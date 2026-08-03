import json
from pathlib import Path

import pytest

from ridebuilder.config import ConfigurationError, RideTemplateLoader


def test_loads_valid_yaml_fixture() -> None:
    path = Path(__file__).parent / "fixtures" / "valid_fixed_ride.yaml"

    template = RideTemplateLoader().load(path)

    assert template.name == "Tour de Spicy Chicken"
    assert template.target_distance.kilometers == pytest.approx(100)
    assert len(template.stops) == 6


def test_loads_json(tmp_path: Path) -> None:
    path = tmp_path / "ride.json"
    path.write_text(
        json.dumps(
            {
                "name": "Tour de Coffee",
                "start": "home",
                "target_distance": "50 miles",
                "theme": "coffee",
                "poi_selection": "automatic",
                "minimum_stops": 5,
            }
        ),
        encoding="utf-8",
    )

    template = RideTemplateLoader().load(path)

    assert template.minimum_stops == 5


def test_rejects_unknown_fields(tmp_path: Path) -> None:
    path = tmp_path / "ride.yaml"
    path.write_text(
        """
name: Invalid ride
start: home
target_distance: 50 km
theme: coffee
stops: [coffee-1]
surprise_option: true
""",
        encoding="utf-8",
    )

    with pytest.raises(ConfigurationError, match="surprise_option"):
        RideTemplateLoader().load(path)


def test_rejects_unsupported_format(tmp_path: Path) -> None:
    path = tmp_path / "ride.toml"
    path.write_text("name = 'ride'", encoding="utf-8")

    with pytest.raises(ConfigurationError, match="unsupported"):
        RideTemplateLoader().load(path)


def test_wraps_missing_file_error(tmp_path: Path) -> None:
    with pytest.raises(ConfigurationError, match="could not read"):
        RideTemplateLoader().load(tmp_path / "missing.yaml")
