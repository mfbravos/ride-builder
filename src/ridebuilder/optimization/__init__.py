"""Stop ordering contracts and deterministic geographic optimization."""

from ridebuilder.optimization.base import StopOptimizer
from ridebuilder.optimization.nearest_neighbor import (
    NearestNeighborStopOptimizer,
    OptimizationError,
    haversine_meters,
)

__all__ = [
    "NearestNeighborStopOptimizer",
    "OptimizationError",
    "StopOptimizer",
    "haversine_meters",
]
