import json
from pathlib import Path

import pytest

from ridebuilder.config import ConfigurationError, RideTemplateLoader
from ridebuilder.models import DistancePriority, GPXProfile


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


def test_loads_gpx_default_and_profile_configuration(tmp_path: Path) -> None:
    path = tmp_path / "ride.yaml"
    path.write_text(
        """
name: Compatible ride
start: home
target_distance: 40 miles
theme: coffee
stops: [coffee]
gpx:
  compatibility_mode: ride_with_gps
  include_waypoints: true
  merge_track_segments: true
  include_route_element: false
gpx_profiles:
  staged:
    include_waypoints: true
    merge_track_segments: false
    include_route_element: false
""",
        encoding="utf-8",
    )

    template = RideTemplateLoader().load(path)

    assert template.gpx.compatibility_mode is GPXProfile.RIDE_WITH_GPS
    assert template.gpx.include_route_element is False
    assert template.gpx_profiles[GPXProfile.STAGED].merge_track_segments is False


def test_loads_numeric_route_simplicity_distances_as_miles(tmp_path: Path) -> None:
    path = tmp_path / "ride.yaml"
    path.write_text(
        """
name: Simple-flow ride
start: home
target_distance: 40 miles
theme: coffee
stops: [coffee]
route_simplicity:
  minimum_useful_diversion_miles: 0.5
  short_diversion_turn_limit: 2
  same_corridor_return_distance_miles: 0.75
route_flow:
  reward_same_corridor_per_mile: 1.5
  penalty_turns_within_0_2_miles: -2
  penalty_same_road_rejoin: -5
  penalty_zigzag: -6
  reward_continuous_bike_path: 3
destination_access:
  exemption_radius_miles: 0.25
distance_targeting:
  priority: strict
  extension_candidate_limit: 4
preferred_distance_minimum: 36 miles
preferred_distance_maximum: 44 miles
""",
        encoding="utf-8",
    )

    template = RideTemplateLoader().load(path)

    assert template.route_simplicity.minimum_useful_diversion.value == pytest.approx(0.5)
    assert template.route_simplicity.same_corridor_return_distance.value == pytest.approx(0.75)
    assert template.destination_access.exemption_radius.value == pytest.approx(0.25)
    assert template.route_flow.penalty_zigzag == -6
    assert template.distance_targeting.priority is DistancePriority.STRICT
    assert template.distance_targeting.extension_candidate_limit == 4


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
