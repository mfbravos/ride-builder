"""Composable scoring port and result models."""

from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from ridebuilder.models import RideTemplate, RouteCandidate


class ScoreComponent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    value: float = Field(ge=0, le=100)
    weight: float = Field(gt=0)
    explanation: str | None = None


class CandidateScore(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    overall: float = Field(ge=0, le=100)
    components: list[ScoreComponent] = Field(min_length=1)


class RouteScorer(Protocol):
    def score(self, candidate: RouteCandidate, template: RideTemplate) -> CandidateScore: ...
