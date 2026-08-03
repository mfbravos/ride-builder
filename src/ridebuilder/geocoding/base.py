"""Provider-independent geocoding port."""

from typing import Protocol

from pydantic import BaseModel, ConfigDict, Field

from ridebuilder.models import Coordinate


class GeocodingResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    label: str = Field(min_length=1)
    coordinate: Coordinate
    confidence: float | None = Field(default=None, ge=0, le=1)
    provider_id: str | None = None


class Geocoder(Protocol):
    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]: ...
