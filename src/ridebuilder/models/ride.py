"""Ride template and constraint models."""

import re
from enum import StrEnum
from typing import Any, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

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
    candidate_count: int = Field(default=3, ge=2, le=20)
    constraints: RouteConstraints = Field(default_factory=RouteConstraints)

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
        return self
