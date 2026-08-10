import pytest

from ridebuilder.geometry import polyline_overlap_percent, polylines_equivalent
from ridebuilder.models import Coordinate


def test_polyline_equivalence_is_stable_across_collinear_resampling() -> None:
    start = Coordinate(latitude=35.0, longitude=-119.0)
    middle = Coordinate(latitude=35.0, longitude=-118.995)
    end = Coordinate(latitude=35.0, longitude=-118.99)

    assert polylines_equivalent([start, end], [start, middle, end])


def test_overlap_detects_resampled_and_reversed_same_road() -> None:
    start = Coordinate(latitude=35.0, longitude=-119.0)
    middle = Coordinate(latitude=35.0, longitude=-118.995)
    end = Coordinate(latitude=35.0, longitude=-118.99)

    overlap = polyline_overlap_percent([start, end], [end, middle, start])

    assert overlap == pytest.approx(100)


def test_overlap_does_not_merge_a_visibly_parallel_route() -> None:
    reference = [
        Coordinate(latitude=35.0, longitude=-119.0),
        Coordinate(latitude=35.0, longitude=-118.99),
    ]
    parallel = [
        Coordinate(latitude=35.0002, longitude=-119.0),
        Coordinate(latitude=35.0002, longitude=-118.99),
    ]

    assert polyline_overlap_percent(reference, parallel) == 0


def test_equivalence_keeps_an_adjacent_bike_facility_distinct() -> None:
    road = [
        Coordinate(latitude=35.0, longitude=-119.0),
        Coordinate(latitude=35.0, longitude=-118.9),
    ]
    adjacent_path = [
        Coordinate(latitude=35.00005, longitude=-119.0),
        Coordinate(latitude=35.00005, longitude=-118.9),
    ]

    assert not polylines_equivalent(road, adjacent_path)
