"""Provider-neutral geocoding contracts and adapters."""

from ridebuilder.geocoding.base import Geocoder, GeocodingResult
from ridebuilder.geocoding.nominatim import NominatimGeocoder

__all__ = ["Geocoder", "GeocodingResult", "NominatimGeocoder"]
