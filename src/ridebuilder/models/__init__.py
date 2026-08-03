"""Provider-independent domain models."""

from ridebuilder.models.poi import POI, Coordinate
from ridebuilder.models.ride import (
    Distance,
    DistanceUnit,
    POISelection,
    RideTemplate,
    RouteConstraints,
    StopOrder,
)
from ridebuilder.models.route import RouteCandidate, RouteGeometry, RouteMetrics, RouteStage

__all__ = [
    "POI",
    "Coordinate",
    "Distance",
    "DistanceUnit",
    "POISelection",
    "RideTemplate",
    "RouteCandidate",
    "RouteConstraints",
    "RouteGeometry",
    "RouteMetrics",
    "RouteStage",
    "StopOrder",
]
