"""Point-of-interest domain models."""

from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field, HttpUrl, ValidationInfo, field_validator

StableId = Annotated[str, Field(pattern=r"^[A-Za-z0-9][A-Za-z0-9._:-]*$", min_length=1)]


class Coordinate(BaseModel):
    """A WGS84 coordinate."""

    model_config = ConfigDict(frozen=True, extra="forbid")

    latitude: float = Field(ge=-90, le=90)
    longitude: float = Field(ge=-180, le=180)
    elevation_meters: float | None = None


class POI(BaseModel):
    """A destination or support location used to build an adventure."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    id: StableId
    name: str = Field(min_length=1)
    address: str | None = None
    latitude: float | None = Field(default=None, ge=-90, le=90)
    longitude: float | None = Field(default=None, ge=-180, le=180)
    category: str = Field(min_length=1)
    tags: set[str] = Field(default_factory=set)
    rating: float | None = Field(default=None, ge=0, le=5)
    website: HttpUrl | None = None
    notes: str | None = None
    estimated_stop_minutes: int = Field(default=0, ge=0)
    opening_hours: dict[str, str] = Field(default_factory=dict)
    active: bool = True
    source: str | None = None

    @field_validator("longitude")
    @classmethod
    def coordinates_are_paired(cls, value: float | None, info: ValidationInfo) -> float | None:
        """Reject longitude-only POIs; the model validator handles latitude-only input."""
        if value is not None and info.data.get("latitude") is None:
            raise ValueError("latitude and longitude must be provided together")
        return value

    def model_post_init(self, __context: object) -> None:
        if self.latitude is not None and self.longitude is None:
            raise ValueError("latitude and longitude must be provided together")

    @property
    def coordinate(self) -> Coordinate | None:
        if self.latitude is None or self.longitude is None:
            return None
        return Coordinate(latitude=self.latitude, longitude=self.longitude)
