"""Ride template and constraint models."""

import re
from enum import StrEnum
from pathlib import Path
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from ridebuilder.models.poi import StableId

_DISTANCE_PATTERN = re.compile(
    r"^\s*(?P<value>\d+(?:\.\d+)?)\s*(?P<unit>km|kilometers?|mi|miles?)\s*$",
    re.IGNORECASE,
)


class DistanceUnit(StrEnum):
    KILOMETERS = "km"
    MILES = "miles"


class Distance(BaseModel):
    """A positive distance with explicit units."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    value: float = Field(gt=0)
    unit: DistanceUnit

    @model_validator(mode="before")
    @classmethod
    def parse_human_distance(cls, value: Any) -> Any:
        if not isinstance(value, str):
            return value
        match = _DISTANCE_PATTERN.fullmatch(value)
        if match is None:
            raise ValueError("distance must look like '100 km' or '50 miles'")
        raw_unit = match.group("unit").lower()
        unit = DistanceUnit.KILOMETERS if raw_unit.startswith("k") else DistanceUnit.MILES
        return {"value": float(match.group("value")), "unit": unit}

    @property
    def kilometers(self) -> float:
        return self.value if self.unit is DistanceUnit.KILOMETERS else self.value * 1.609344


class POISelection(StrEnum):
    FIXED = "fixed"
    AUTOMATIC = "automatic"


class StopOrder(StrEnum):
    FIXED = "fixed"
    OPTIMIZED = "optimized"


class CandidateStrategy(StrEnum):
    """Named, explainable ways of shaping a fixed-order route."""

    BALANCED = "balanced"
    BIKE_INFRASTRUCTURE = "bike_infrastructure"
    SCENIC = "scenic"
    LOW_STRESS = "low_stress"
    DISTANCE_TARGET = "distance_target"


class DistancePriority(StrEnum):
    """How strongly candidate generation must honor the preferred distance range."""

    FLEXIBLE = "flexible"
    BALANCED = "balanced"
    STRICT = "strict"


class DistanceTargetingOptions(BaseModel):
    """Bounded verified-corridor extension and distance-selection policy."""

    model_config = ConfigDict(extra="forbid")

    priority: DistancePriority = DistancePriority.BALANCED
    extension_candidate_limit: int = Field(default=3, ge=0, le=10)
    maximum_extension_corridors: int = Field(default=2, ge=1, le=4)
    maximum_extension_ratio: float = Field(default=6, ge=1, le=10)
    minimum_extension_miles: float = Field(default=0.5, gt=0, le=25)
    maximum_low_value_short_diversions: int = Field(default=0, ge=0)
    maximum_zigzags: int = Field(default=20, ge=0)
    maximum_repeated_road_percent: float = Field(default=25, ge=0, le=100)
    minimum_bike_infrastructure_percent: float | None = Field(default=None, ge=0, le=100)


class GPXProfile(StrEnum):
    """Named GPX shapes for navigation apps and stage-level analysis."""

    UNIVERSAL = "universal"
    RIDE_WITH_GPS = "ride_with_gps"
    KOMOOT = "komoot"
    STAGED = "staged"
    ADVANCED_ROUTE = "advanced_route"


class GPXExportOptions(BaseModel):
    """Explicit controls for one GPX compatibility profile."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    compatibility_mode: GPXProfile = GPXProfile.UNIVERSAL
    include_waypoints: bool = True
    merge_track_segments: bool = True
    include_route_element: bool = False


class RouteSimplicityOptions(BaseModel):
    """Thresholds for low-value leave-and-rejoin diversions."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    minimum_useful_diversion: Distance = Field(
        default_factory=lambda: Distance(value=0.5, unit=DistanceUnit.MILES),
        alias="minimum_useful_diversion_miles",
    )
    short_diversion_turn_limit: int = Field(default=2, ge=1)
    same_corridor_return_distance: Distance = Field(
        default_factory=lambda: Distance(value=0.75, unit=DistanceUnit.MILES),
        alias="same_corridor_return_distance_miles",
    )

    @field_validator("minimum_useful_diversion", "same_corridor_return_distance", mode="before")
    @classmethod
    def numeric_aliases_are_miles(cls, value: Any) -> Any:
        if isinstance(value, int | float) and not isinstance(value, bool):
            return {"value": float(value), "unit": DistanceUnit.MILES}
        return value


class RouteFlowOptions(BaseModel):
    """Rewards and penalties used to measure predictable route flow."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    reward_same_corridor_per_mile: float = 1.5
    penalty_turns_within_0_2_miles: float = -2
    penalty_same_road_rejoin: float = -5
    penalty_zigzag: float = -6
    reward_continuous_bike_path: float = 3


class DestinationAccessOptions(BaseModel):
    """Necessary local maneuver exemption around ride stops."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    exemption_radius: Distance = Field(
        default_factory=lambda: Distance(value=0.25, unit=DistanceUnit.MILES),
        alias="exemption_radius_miles",
    )

    @field_validator("exemption_radius", mode="before")
    @classmethod
    def numeric_alias_is_miles(cls, value: Any) -> Any:
        if isinstance(value, int | float) and not isinstance(value, bool):
            return {"value": float(value), "unit": DistanceUnit.MILES}
        return value


class SegmentScoringWeights(BaseModel):
    """Configurable scores applied only to reported road metadata."""

    model_config = ConfigDict(extra="forbid")

    cycleway: float = 12
    multi_use_path: float = 11
    bicycle_boulevard: float = 10
    residential: float = 8
    low_speed_local: float = 7
    protected_bike_lane: float = 9
    bike_lane: float = 6
    bike_network: float = 6
    scenic: float = 5
    paved: float = 3
    collector: float = 1
    ordinary: float = 0
    major_arterial: float = -6
    high_speed_arterial: float = -9
    highway_frontage: float = -10
    freeway_interchange: float = -12
    parking_lot: float = -4
    unpaved: float = -5
    repeated_segment: float = -7
    parallel_return: float = -6
    u_turn: float = -8
    rectangular_detour: float = -10
    short_neighborhood_diversion: float = -8
    same_corridor_rejoin: float = -6
    extra_turn: float = -1.5
    unnecessary_crossing: float = -3
    navigation_complexity: float = -4


class RouteScoringWeights(BaseModel):
    """Weights for route-level score components."""

    model_config = ConfigDict(extra="forbid")

    road_quality_weight: float = Field(default=0.24, ge=0)
    bike_infrastructure_weight: float = Field(default=0.18, ge=0)
    corridor_continuity_weight: float = Field(default=0.14, ge=0)
    navigation_simplicity_weight: float = Field(default=0.12, ge=0)
    route_coherence_weight: float = Field(default=0.08, ge=0)
    distance_target_weight: float = Field(default=0.08, ge=0)
    stage_balance_weight: float = Field(default=0.06, ge=0)
    repeated_roads_weight: float = Field(default=0.04, ge=0)
    artificial_detours_weight: float = Field(default=0.04, ge=0)
    elevation_weight: float = Field(default=0.02, ge=0)

    @model_validator(mode="after")
    def at_least_one_component_is_enabled(self) -> Self:
        if not any(value > 0 for value in self.model_dump().values()):
            raise ValueError("at least one route scoring weight must be positive")
        return self


class QualityLimits(BaseModel):
    """Configurable warning or rejection boundaries for derived quality metrics."""

    model_config = ConfigDict(extra="forbid")

    max_repeated_road_percent: float = Field(default=8, ge=0, le=100)
    max_u_turns: int = Field(default=2, ge=0)
    max_rectangular_loops: int = Field(default=3, ge=0)
    max_major_arterial_percent: float = Field(default=20, ge=0, le=100)
    minimum_bike_friendly_percent: float = Field(default=45, ge=0, le=100)
    warning_only_when_metadata_incomplete: bool = True
    enforce_metric_limits: bool = False


class CorridorDefinition(BaseModel):
    """A named, externally verified cycling corridor geometry."""

    model_config = ConfigDict(extra="forbid")

    name: str = Field(min_length=1)
    type: str = Field(min_length=1)
    bonus: float = 0
    geometry_file: Path
    source: str = Field(min_length=1)


class StagePreference(BaseModel):
    """Optional preferred corridors for one fixed stage."""

    model_config = ConfigDict(extra="forbid", populate_by_name=True)

    from_poi_id: StableId = Field(alias="from")
    to_poi_id: StableId = Field(alias="to")
    preferred_corridors: list[StableId] = Field(default_factory=list)
    candidate_strategies: list[CandidateStrategy] | None = Field(default=None, alias="strategies")
    maximum_shaping_points: int | None = Field(default=None, ge=1, le=20)
    distance_extension: bool = False
    maximum_extension_ratio: float = Field(default=3.0, ge=1, le=8)


class RouteConstraints(BaseModel):
    """Provider-neutral route preferences and hard boundaries."""

    model_config = ConfigDict(extra="forbid")

    minimum_distance: Distance | None = None
    maximum_distance: Distance | None = None
    maximum_repeated_roads_percent: float | None = Field(default=None, ge=0, le=100)
    maximum_gravel_percent: float | None = Field(default=None, ge=0, le=100)
    prefer_bike_paths: bool = True
    prefer_paved: bool = True
    avoid_highways: bool = True
    avoid_stairs: bool = True
    avoid_ferries: bool = False
    maximum_elevation_meters: float | None = Field(default=None, ge=0)
    maximum_climbing_meters: float | None = Field(default=None, ge=0)
    maximum_stage_distance: Distance | None = None
    minimum_stage_distance: Distance | None = None
    cooldown_distance: Distance | None = None

    @model_validator(mode="after")
    def bounds_are_ordered(self) -> Self:
        pairs = (
            (self.minimum_distance, self.maximum_distance, "route"),
            (self.minimum_stage_distance, self.maximum_stage_distance, "stage"),
        )
        for minimum, maximum, label in pairs:
            if minimum and maximum and minimum.kilometers > maximum.kilometers:
                raise ValueError(f"minimum {label} distance cannot exceed maximum")
        return self


class RideTemplate(BaseModel):
    """A complete, declarative adventure definition."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1)
    start: StableId
    loop: bool = True
    out_and_back: bool = False
    target_distance: Distance
    theme: str = Field(min_length=1)
    poi_selection: POISelection = POISelection.FIXED
    stop_order: StopOrder = StopOrder.FIXED
    stops: list[StableId] = Field(default_factory=list)
    minimum_stops: int | None = Field(default=None, ge=1)
    candidate_count: int = Field(default=3, ge=1, le=20)
    distance_targeting: DistanceTargetingOptions = Field(default_factory=DistanceTargetingOptions)
    constraints: RouteConstraints = Field(default_factory=RouteConstraints)
    preferred_distance_minimum: Distance | None = None
    preferred_distance_maximum: Distance | None = None
    scoring: SegmentScoringWeights = Field(default_factory=SegmentScoringWeights)
    route_scoring: RouteScoringWeights = Field(default_factory=RouteScoringWeights)
    quality_limits: QualityLimits = Field(default_factory=QualityLimits)
    corridors: dict[StableId, CorridorDefinition] = Field(default_factory=dict)
    stages: list[StagePreference] = Field(default_factory=list)
    candidate_strategies: list[CandidateStrategy] = Field(
        default_factory=lambda: list(CandidateStrategy)
    )
    gpx: GPXExportOptions = Field(default_factory=GPXExportOptions)
    gpx_profiles: dict[GPXProfile, GPXExportOptions] = Field(default_factory=dict)
    route_simplicity: RouteSimplicityOptions = Field(default_factory=RouteSimplicityOptions)
    route_flow: RouteFlowOptions = Field(default_factory=RouteFlowOptions)
    destination_access: DestinationAccessOptions = Field(default_factory=DestinationAccessOptions)

    @model_validator(mode="after")
    def selection_has_required_inputs(self) -> Self:
        if self.loop and self.out_and_back:
            raise ValueError("a ride cannot be both a loop and out-and-back")
        if self.poi_selection is POISelection.FIXED and not self.stops:
            raise ValueError("fixed POI selection requires at least one stop")
        if self.poi_selection is POISelection.AUTOMATIC and self.minimum_stops is None:
            raise ValueError("automatic POI selection requires minimum_stops")
        if len(set(self.stops)) != len(self.stops):
            raise ValueError("stops must not contain duplicate POI IDs")
        if self.start in self.stops:
            raise ValueError("start POI must not also appear in stops")
        minimum = self.constraints.minimum_distance
        maximum = self.constraints.maximum_distance
        if minimum and self.target_distance.kilometers < minimum.kilometers:
            raise ValueError("target_distance cannot be below minimum_distance")
        if maximum and self.target_distance.kilometers > maximum.kilometers:
            raise ValueError("target_distance cannot exceed maximum_distance")
        if (
            self.preferred_distance_minimum
            and self.preferred_distance_maximum
            and self.preferred_distance_minimum.kilometers
            > self.preferred_distance_maximum.kilometers
        ):
            raise ValueError("preferred distance minimum cannot exceed maximum")
        if (
            self.preferred_distance_minimum
            and self.target_distance.kilometers < self.preferred_distance_minimum.kilometers
        ):
            raise ValueError("target_distance cannot be below preferred distance minimum")
        if (
            self.preferred_distance_maximum
            and self.target_distance.kilometers > self.preferred_distance_maximum.kilometers
        ):
            raise ValueError("target_distance cannot exceed preferred distance maximum")
        if self.distance_targeting.priority is DistancePriority.STRICT and (
            self.preferred_distance_minimum is None or self.preferred_distance_maximum is None
        ):
            raise ValueError("strict distance priority requires a preferred distance range")
        if len(set(self.candidate_strategies)) != len(self.candidate_strategies):
            raise ValueError("candidate_strategies must be unique")
        stage_strategies: dict[tuple[str, str], set[CandidateStrategy]] = {}
        for stage in self.stages:
            pair = (stage.from_poi_id, stage.to_poi_id)
            strategies = set(stage.candidate_strategies or CandidateStrategy)
            overlap = stage_strategies.setdefault(pair, set()) & strategies
            if overlap:
                names = ", ".join(sorted(strategy.value for strategy in overlap))
                raise ValueError(
                    f"stage preferences overlap for {stage.from_poi_id}->{stage.to_poi_id}: {names}"
                )
            stage_strategies[pair].update(strategies)
        unknown_corridors = sorted(
            {
                corridor_id
                for stage in self.stages
                for corridor_id in stage.preferred_corridors
                if corridor_id not in self.corridors
            }
        )
        if unknown_corridors:
            raise ValueError(f"unknown preferred corridors: {', '.join(unknown_corridors)}")
        return self
