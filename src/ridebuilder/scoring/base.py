"""Composable scoring port and result models."""

from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from ridebuilder.models import RideTemplate, RouteCandidate, RouteScoreComponent

ScoreComponent = RouteScoreComponent


class CandidateScore(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    overall: float = Field(ge=0, le=100)
    components: list[RouteScoreComponent] = Field(min_length=1)


class RouteScorer(Protocol):
    def score(self, candidate: RouteCandidate, template: RideTemplate) -> CandidateScore: ...
