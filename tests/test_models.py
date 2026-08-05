import pytest
from pydantic import ValidationError

from ridebuilder.models import POI, Distance, DistancePriority, RideTemplate


def test_distance_parses_supported_human_units() -> None:
    kilometers = Distance.model_validate("100 km")
    miles = Distance.model_validate("50 miles")

    assert kilometers.kilometers == pytest.approx(100)
    assert miles.kilometers == pytest.approx(80.4672)


def test_poi_requires_complete_coordinate_pair() -> None:
    with pytest.raises(ValidationError, match="provided together"):
        POI(id="coffee-1", name="Coffee", category="Coffee", latitude=35.1)


def test_poi_may_remain_ungeocoded() -> None:
    poi = POI(id="coffee-1", name="Coffee", category="Coffee")

    assert poi.coordinate is None


def test_fixed_template_requires_stops() -> None:
    with pytest.raises(ValidationError, match="requires at least one stop"):
        RideTemplate.model_validate(
            {
                "name": "Empty fixed ride",
                "start": "home",
                "target_distance": "50 miles",
                "theme": "coffee",
                "poi_selection": "fixed",
            }
        )


def test_automatic_template_requires_minimum_stops() -> None:
    with pytest.raises(ValidationError, match="requires minimum_stops"):
        RideTemplate.model_validate(
            {
                "name": "Coffee roulette",
                "start": "home",
                "target_distance": "50 miles",
                "theme": "coffee",
                "poi_selection": "automatic",
            }
        )


def test_target_distance_must_be_inside_constraints() -> None:
    with pytest.raises(ValidationError, match="below minimum_distance"):
        RideTemplate.model_validate(
            {
                "name": "Too short",
                "start": "home",
                "target_distance": "40 km",
                "theme": "parks",
                "stops": ["park-1"],
                "constraints": {"minimum_distance": "50 km"},
            }
        )


def test_duplicate_stops_are_rejected() -> None:
    with pytest.raises(ValidationError, match="must not contain duplicate"):
        RideTemplate.model_validate(
            {
                "name": "Duplicate stop",
                "start": "home",
                "target_distance": "30 km",
                "theme": "donuts",
                "stops": ["donut-1", "donut-1"],
            }
        )


def test_start_must_not_be_repeated_as_a_stop() -> None:
    with pytest.raises(ValidationError, match="must not also appear"):
        RideTemplate.model_validate(
            {
                "name": "Repeated start",
                "start": "home",
                "target_distance": "30 km",
                "theme": "coffee",
                "stops": ["home"],
            }
        )


def test_loop_and_out_and_back_are_mutually_exclusive() -> None:
    with pytest.raises(ValidationError, match="cannot be both"):
        RideTemplate.model_validate(
            {
                "name": "Impossible shape",
                "start": "home",
                "loop": True,
                "out_and_back": True,
                "target_distance": "30 km",
                "theme": "climbs",
                "stops": ["summit"],
            }
        )


def test_distance_priority_defaults_to_balanced() -> None:
    template = RideTemplate.model_validate(
        {
            "name": "Balanced ride",
            "start": "home",
            "target_distance": "40 miles",
            "theme": "coffee",
            "stops": ["coffee"],
        }
    )

    assert template.distance_targeting.priority is DistancePriority.BALANCED


def test_target_must_be_inside_preferred_range() -> None:
    with pytest.raises(ValidationError, match="below preferred distance minimum"):
        RideTemplate.model_validate(
            {
                "name": "Outside preferred range",
                "start": "home",
                "target_distance": "40 miles",
                "preferred_distance_minimum": "45 miles",
                "preferred_distance_maximum": "50 miles",
                "theme": "coffee",
                "stops": ["coffee"],
            }
        )


def test_strict_distance_priority_requires_preferred_range() -> None:
    with pytest.raises(ValidationError, match="requires a preferred distance range"):
        RideTemplate.model_validate(
            {
                "name": "Strict without bounds",
                "start": "home",
                "target_distance": "40 miles",
                "theme": "coffee",
                "stops": ["coffee"],
                "distance_targeting": {"priority": "strict"},
            }
        )
