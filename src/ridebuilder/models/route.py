"""Provider-neutral route result models used by later phases."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

from ridebuilder.models.poi import Coordinate, StableId


class RouteGeometry(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    points: list[Coordinate] = Field(min_length=2)


class PathDetailSpan(BaseModel):
    """Provider-reported metadata applying to a geometry index interval."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start_index: int = Field(ge=0)
    end_index: int = Field(gt=0)
    value: str = Field(min_length=1)
    source: Literal["provider", "openstreetmap"] = "provider"


class RouteIssue(BaseModel):
    """A measurable geometry concern that can be highlighted on a map."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    kind: str = Field(min_length=1)
    start_index: int = Field(ge=0)
    end_index: int = Field(gt=0)
    message: str = Field(min_length=1)
    severity: Literal["warning", "reject"] = "warning"
    details: dict[str, str | float | int | bool | None] = Field(default_factory=dict)


class SegmentQuality(BaseModel):
    """Score and reported classifications for one path-detail interval."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    start_index: int = Field(ge=0)
    end_index: int = Field(gt=0)
    distance_meters: float = Field(ge=0)
    score: float
    classifications: list[str] = Field(default_factory=list)
    reliability: Literal["reported", "inferred"]


class GeometryQualityMetrics(BaseModel):
    """Geometry and metadata quality metrics for a stage or full route."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    direct_distance_meters: float = Field(ge=0)
    detour_ratio: float = Field(ge=0)
    net_progress_ratio: float = Field(ge=0, le=1)
    repeated_edge_percent: float = Field(ge=0, le=100)
    loopback_distance_meters: float = Field(ge=0)
    parallel_return_count: int = Field(ge=0)
    u_turn_count: int = Field(ge=0)
    sharp_turn_count: int = Field(ge=0)
    sharp_turn_density: float = Field(ge=0)
    turn_density_per_mile: float = Field(default=0, ge=0)
    turns_within_0_2_miles: int = Field(default=0, ge=0)
    turns_within_0_1_miles: int = Field(default=0, ge=0)
    short_diversion_count: int = Field(default=0, ge=0)
    low_value_short_diversion_count: int = Field(default=0, ge=0)
    justified_short_diversion_count: int = Field(default=0, ge=0)
    zigzag_count: int = Field(default=0, ge=0)
    corridor_continuity_score: float = Field(default=100, ge=0, le=100)
    navigation_simplicity_score: float = Field(default=100, ge=0, le=100)
    rectangular_loop_count: int = Field(ge=0)
    artificial_detour_count: int = Field(ge=0)
    metadata_coverage_percent: float = Field(ge=0, le=100)
    road_quality_score: float | None = Field(default=None, ge=0, le=100)
    bike_infrastructure_percent: float | None = Field(default=None, ge=0, le=100)
    bike_friendly_percent: float | None = Field(default=None, ge=0, le=100)
    residential_percent: float | None = Field(default=None, ge=0, le=100)
    major_road_percent: float | None = Field(default=None, ge=0, le=100)
    paved_percent: float | None = Field(default=None, ge=0, le=100)
    corridor_overlap_percent: float | None = Field(default=None, ge=0, le=100)
    selected_corridors: list[str] = Field(default_factory=list)
    disconnected: bool = False
    straight_line_fallback: bool = False


class RouteScoreComponent(BaseModel):
    """Serializable route-score contribution."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str = Field(min_length=1)
    value: float = Field(ge=0, le=100)
    weight: float = Field(gt=0)
    explanation: str | None = None


class RouteWaypoint(BaseModel):
    """Named stop metadata carried into GPX and route reports."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    poi_id: StableId
    name: str = Field(min_length=1)
    coordinate: Coordinate
    kind: Literal["start", "stop", "finish"]
    address: str | None = None
    sequence: int = Field(ge=0)


class RouteMetrics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    distance_meters: float = Field(ge=0)
    elevation_gain_meters: float | None = Field(default=None, ge=0)
    estimated_duration_seconds: float | None = Field(default=None, ge=0)
    bike_path_percent: float | None = Field(default=None, ge=0, le=100)
    gravel_percent: float | None = Field(default=None, ge=0, le=100)
    repeated_roads_percent: float | None = Field(default=None, ge=0, le=100)
    residential_percent: float | None = Field(default=None, ge=0, le=100)
    major_road_percent: float | None = Field(default=None, ge=0, le=100)
    paved_percent: float | None = Field(default=None, ge=0, le=100)
    metadata_coverage_percent: float | None = Field(default=None, ge=0, le=100)
    turn_count: int | None = Field(default=None, ge=0)


class RouteStage(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    from_poi_id: StableId
    to_poi_id: StableId
    geometry: RouteGeometry
    metrics: RouteMetrics
    path_details: dict[str, list[PathDetailSpan]] = Field(default_factory=dict)
    quality: GeometryQualityMetrics | None = None
    issues: list[RouteIssue] = Field(default_factory=list)
    segment_scores: list[SegmentQuality] = Field(default_factory=list)


class RouteCandidate(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    id: StableId
    provider: str = Field(min_length=1)
    stages: list[RouteStage] = Field(min_length=1)
    metrics: RouteMetrics
    name: str | None = None
    strategy: str | None = None
    score: float | None = None
    score_components: list[RouteScoreComponent] = Field(default_factory=list)
    quality: GeometryQualityMetrics | None = None
    waypoints: list[RouteWaypoint] = Field(default_factory=list)
    notes: list[str] = Field(default_factory=list)
