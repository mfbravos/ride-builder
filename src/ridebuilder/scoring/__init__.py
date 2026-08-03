"""Candidate scoring contracts and composable default strategies."""

from ridebuilder.scoring.base import CandidateScore, RouteScorer, ScoreComponent
from ridebuilder.scoring.default import (
    ArtificialDetourStrategy,
    BikePathStrategy,
    ClimbingStrategy,
    CompositeRouteScorer,
    CorridorContinuityStrategy,
    DistanceTargetStrategy,
    NavigationSimplicityStrategy,
    RepetitionStrategy,
    RoadQualityStrategy,
    RouteCoherenceStrategy,
    ScoringStrategy,
    StageBalanceStrategy,
    SurfaceStrategy,
)

__all__ = [
    "ArtificialDetourStrategy",
    "BikePathStrategy",
    "CandidateScore",
    "ClimbingStrategy",
    "CompositeRouteScorer",
    "CorridorContinuityStrategy",
    "DistanceTargetStrategy",
    "NavigationSimplicityStrategy",
    "RepetitionStrategy",
    "RoadQualityStrategy",
    "RouteCoherenceStrategy",
    "RouteScorer",
    "ScoreComponent",
    "ScoringStrategy",
    "StageBalanceStrategy",
    "SurfaceStrategy",
]
