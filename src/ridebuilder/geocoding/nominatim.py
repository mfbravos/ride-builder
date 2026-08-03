"""OpenStreetMap Nominatim geocoding adapter."""

from __future__ import annotations

import httpx

from ridebuilder.geocoding.base import GeocodingResult
from ridebuilder.models import Coordinate
from ridebuilder.providers import ProviderResponseError, request_json


class NominatimGeocoder:
    """Forward geocoder for Nominatim-compatible services.

    Public Nominatim requires an identifying user agent. Applications with material
    traffic should point this adapter at their own instance and add a cache/rate limiter.
    """

    def __init__(
        self,
        *,
        user_agent: str,
        base_url: str = "https://nominatim.openstreetmap.org",
        client: httpx.AsyncClient | None = None,
        timeout: float = 15.0,
    ) -> None:
        if not user_agent.strip():
            raise ValueError("Nominatim requires a non-empty identifying user_agent")
        self._base_url = base_url.rstrip("/")
        self._owns_client = client is None
        self._client = client or httpx.AsyncClient(
            timeout=timeout, headers={"User-Agent": user_agent, "Accept": "application/json"}
        )
        self._user_agent = user_agent

    async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
        query = query.strip()
        if not query:
            raise ValueError("geocoding query must not be empty")
        if not 1 <= limit <= 50:
            raise ValueError("geocoding limit must be between 1 and 50")
        payload = await request_json(
            self._client,
            "nominatim",
            "GET",
            f"{self._base_url}/search",
            params={"q": query, "format": "jsonv2", "limit": limit},
            headers={"User-Agent": self._user_agent, "Accept": "application/json"},
        )
        return _parse_results(payload)

    async def aclose(self) -> None:
        if self._owns_client:
            await self._client.aclose()


def _parse_results(payload: object) -> list[GeocodingResult]:
    if not isinstance(payload, list):
        raise ProviderResponseError("nominatim", "response root was not an array")
    results: list[GeocodingResult] = []
    try:
        for raw in payload:
            if not isinstance(raw, dict):
                raise TypeError
            importance = raw.get("importance")
            confidence = None
            if isinstance(importance, int | float):
                confidence = min(1.0, max(0.0, float(importance)))
            results.append(
                GeocodingResult(
                    label=str(raw["display_name"]),
                    coordinate=Coordinate(latitude=float(raw["lat"]), longitude=float(raw["lon"])),
                    confidence=confidence,
                    provider_id=str(raw["place_id"]) if raw.get("place_id") is not None else None,
                )
            )
    except (KeyError, TypeError, ValueError) as exc:
        raise ProviderResponseError("nominatim", "geocoding result was malformed") from exc
    return results
