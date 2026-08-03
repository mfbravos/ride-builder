"""Candidate scoring contracts and composable default strategies."""

from ridebuilder.scoring.base import CandidateScore, RouteScorer, ScoreComponent
from ridebuilder.scoring.default import (
    BikePathStrategy,
    ClimbingStrategy,
    CompositeRouteScorer,
    DistanceTargetStrategy,
    RepetitionStrategy,
    ScoringStrategy,
    StageBalanceStrategy,
    SurfaceStrategy,
)

__all__ = [
    "BikePathStrategy",
    "CandidateScore",
    "ClimbingStrategy",
    "CompositeRouteScorer",
    "DistanceTargetStrategy",
    "RepetitionStrategy",
    "RouteScorer",
    "ScoreComponent",
    "ScoringStrategy",
    "StageBalanceStrategy",
    "SurfaceStrategy",
]
