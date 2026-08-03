"""Provider-neutral route result models used by later phases."""

from pydantic import BaseModel, ConfigDict, Field

from ridebuilder.models.poi import Coordinate, StableId


class RouteGeometry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    points: list[Coordinate] = Field(min_length=2)


class RouteMetrics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    distance_meters: float = Field(ge=0)
    elevation_gain_meters: float | None = Field(default=None, ge=0)
    estimated_duration_seconds: float | None = Field(default=None, ge=0)
    bike_path_percent: float | None = Field(default=None, ge=0, le=100)
    gravel_percent: float | None = Field(default=None, ge=0, le=100)
    repeated_roads_percent: float | None = Field(default=None, ge=0, le=100)
    turn_count: int | None = Field(default=None, ge=0)


class RouteStage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    from_poi_id: StableId
    to_poi_id: StableId
    geometry: RouteGeometry
    metrics: RouteMetrics


class RouteCandidate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: StableId
    provider: str = Field(min_length=1)
    stages: list[RouteStage] = Field(min_length=1)
    metrics: RouteMetrics
    score: float | None = None
    notes: list[str] = Field(default_factory=list)
