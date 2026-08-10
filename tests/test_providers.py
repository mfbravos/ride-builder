import asyncio
import json

import httpx
import pytest

from ridebuilder.geocoding import GeocodingResult, NominatimGeocoder
from ridebuilder.models import Coordinate, RouteConstraints
from ridebuilder.providers import ProviderRateLimitError, UnsupportedCapabilityError
from ridebuilder.routing import (
    GraphHopperProvider,
    OpenRouteServiceProvider,
    RoutingProfile,
    ValhallaProvider,
)


def test_graphhopper_adapter_geocodes_and_routes_with_normalized_metrics() -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        if request.url.path.endswith("/geocode"):
            return httpx.Response(
                200,
                json={
                    "hits": [
                        {
                            "name": "Coffee",
                            "city": "Portland",
                            "point": {"lat": 45.52, "lng": -122.67},
                            "osm_id": 42,
                        }
                    ]
                },
            )
        return httpx.Response(
            200,
            json={
                "paths": [
                    {
                        "distance": 1234.5,
                        "time": 321000,
                        "ascend": 87,
                        "points": {
                            "coordinates": [[-122.67, 45.52, 11.5], [-122.66, 45.53, 18.25]]
                        },
                        "instructions": [{}, {}, {}],
                        "details": {
                            "road_class": [[0, 1, "cycleway"]],
                            "surface": [[0, 1, "asphalt"]],
                            "road_environment": [[0, 1, "road"]],
                            "bike_network": [[0, 1, "local"]],
                            "street_name": [[0, 1, "Coffee Road"]],
                        },
                    }
                ]
            },
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = GraphHopperProvider(
                "secret",
                base_url="https://mock/v1",
                enable_custom_model=True,
                client=client,
            )
            assert provider.capabilities.geocoding
            assert provider.capabilities.avoid_highways
            assert RoutingProfile.MOUNTAIN in provider.capabilities.profiles
            result = await provider.geocode("Coffee", limit=1)
            stage = await provider.route_stage(
                result[0].coordinate,
                Coordinate(latitude=45.53, longitude=-122.66),
                RouteConstraints(avoid_ferries=True),
                profile=RoutingProfile.GRAVEL,
            )
            assert result[0].provider_id == "42"
            assert stage.metrics.distance_meters == pytest.approx(1234.5)
            assert stage.metrics.estimated_duration_seconds == pytest.approx(321)
            assert stage.metrics.elevation_gain_meters == pytest.approx(87)
            assert len(stage.geometry.points) == 2
            assert stage.geometry.points[0].elevation_meters == pytest.approx(11.5)
            assert stage.path_details["road_class"][0].value == "cycleway"
            assert stage.path_details["street_name"][0].value == "Coffee Road"

    asyncio.run(scenario())
    route_body = json.loads(requests[1].content)
    assert route_body["profile"] == "bike"
    assert route_body["details"] == [
        "road_class",
        "surface",
        "road_environment",
        "bike_network",
        "street_name",
    ]
    assert {"if": "road_environment == FERRY", "multiply_by": 0} in route_body["custom_model"][
        "priority"
    ]
    assert requests[0].url.params["key"] == "secret"
    assert requests[1].url.params["ch.disable"] == "true"


def test_graphhopper_free_mode_uses_bike_without_flexible_custom_model() -> None:
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        return httpx.Response(
            200,
            json={
                "paths": [
                    {
                        "distance": 1000,
                        "time": 200000,
                        "points": {"coordinates": [[-122.67, 45.52], [-122.66, 45.53]]},
                    }
                ]
            },
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = GraphHopperProvider("secret", base_url="https://mock/v1", client=client)
            await provider.route_stage(
                Coordinate(latitude=45.52, longitude=-122.67),
                Coordinate(latitude=45.53, longitude=-122.66),
                RouteConstraints(avoid_highways=True),
            )
            assert not provider.capabilities.avoid_highways

    asyncio.run(scenario())
    body = json.loads(observed[0].content)
    assert body["profile"] == "bike"
    assert "custom_model" not in body
    assert "ch.disable" not in observed[0].url.params


def test_graphhopper_geocode_label_is_complete_without_duplicate_components() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "hits": [
                    {
                        "name": "Dave's Hot Chicken",
                        "housenumber": "5291",
                        "street": "Gosford Rd",
                        "city": "Bakersfield",
                        "state": "California",
                        "postcode": "93313",
                        "country": "United States",
                        "point": {"lat": 35.302, "lng": -119.093},
                    },
                    {
                        "name": "Gosford Rd",
                        "house_number": 5291,
                        "street": "Gosford Rd",
                        "city": "Bakersfield",
                        "state": "Bakersfield",
                        "postcode": "93313",
                        "country": "United States",
                        "point": {"lat": 35.302, "lng": -119.093},
                    },
                ]
            },
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = GraphHopperProvider("secret", base_url="https://mock/v1", client=client)
            results = await provider.geocode("5291 Gosford Rd", limit=2)

        assert results[0].label == (
            "Dave's Hot Chicken, 5291 Gosford Rd, Bakersfield, California, 93313, United States"
        )
        assert results[1].label == "5291 Gosford Rd, Bakersfield, 93313, United States"

    asyncio.run(scenario())


def test_openrouteservice_adapter_geocodes_and_routes_geojson() -> None:
    route_request: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/geocode/search"):
            return httpx.Response(
                200,
                json={
                    "features": [
                        {
                            "geometry": {"coordinates": [-122.67, 45.52]},
                            "properties": {
                                "label": "Coffee, Portland",
                                "gid": "venue.42",
                                "confidence": 0.9,
                            },
                        }
                    ]
                },
            )
        route_request.append(request)
        return httpx.Response(
            200,
            json={
                "features": [
                    {
                        "geometry": {"coordinates": [[-122.67, 45.52, 10], [-122.66, 45.53, 20]]},
                        "properties": {
                            "summary": {"distance": 2000, "duration": 500, "ascent": 50},
                            "segments": [{"steps": [{}, {}, {}, {}]}],
                        },
                    }
                ]
            },
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = OpenRouteServiceProvider(
                "secret",
                base_url="https://mock",
                geocoding_url="https://mock/geocode",
                client=client,
            )
            assert provider.capabilities.elevation_gain
            assert not provider.capabilities.avoid_highways
            results = await provider.geocode("Coffee", limit=1)
            stage = await provider.route_stage(
                results[0].coordinate,
                Coordinate(latitude=45.53, longitude=-122.66),
                RouteConstraints(avoid_ferries=True, avoid_stairs=True),
            )
            assert results[0].confidence == pytest.approx(0.9)
            assert stage.metrics.distance_meters == pytest.approx(2000)
            assert stage.metrics.turn_count == 2
            assert stage.geometry.points[-1].elevation_meters == pytest.approx(20)

    asyncio.run(scenario())
    assert route_request[0].headers["Authorization"] == "secret"
    body = json.loads(route_request[0].content)
    assert body["options"]["avoid_features"] == ["ferries", "steps"]


def test_valhalla_adapter_routes_polyline6_and_delegates_geocoding() -> None:
    class FakeGeocoder:
        async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
            assert query == "Coffee"
            assert limit == 1
            return [GeocodingResult(label="Coffee", coordinate=Coordinate(latitude=0, longitude=0))]

    route_request: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        route_request.append(request)
        return httpx.Response(
            200,
            json={
                "trip": {
                    "legs": [
                        {
                            "shape": "??AA",
                            "summary": {"length": 1.5, "time": 180},
                            "maneuvers": [{}, {}, {}],
                        }
                    ]
                }
            },
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = ValhallaProvider(
                base_url="https://mock", geocoder=FakeGeocoder(), client=client
            )
            assert provider.capabilities.geocoding
            assert provider.capabilities.avoid_ferries
            results = await provider.geocode("Coffee", limit=1)
            stage = await provider.route_stage(
                results[0].coordinate,
                Coordinate(latitude=0.000001, longitude=0.000001),
                RouteConstraints(avoid_ferries=True),
                profile=RoutingProfile.MOUNTAIN,
            )
            assert stage.geometry.points[-1] == Coordinate(latitude=0.000001, longitude=0.000001)
            assert stage.metrics.distance_meters == pytest.approx(1500)

    asyncio.run(scenario())
    body = json.loads(route_request[0].content)
    assert body["costing_options"]["bicycle"] == {
        "bicycle_type": "mountain",
        "use_ferry": 0,
    }


def test_valhalla_reports_missing_geocoder_capability() -> None:
    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: None)) as client:
            provider = ValhallaProvider(client=client)
            with pytest.raises(UnsupportedCapabilityError, match="inject a Geocoder"):
                await provider.geocode("Coffee")

    asyncio.run(scenario())


def test_nominatim_adapter_parses_array_response_and_identifies_client() -> None:
    observed: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        observed.append(request)
        return httpx.Response(
            200,
            json=[
                {
                    "place_id": 7,
                    "display_name": "Coffee, Portland",
                    "lat": "45.52",
                    "lon": "-122.67",
                    "importance": 0.75,
                }
            ],
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            geocoder = NominatimGeocoder(user_agent="ridebuilder-tests", client=client)
            results = await geocoder.geocode("Coffee", limit=1)
            assert results[0].provider_id == "7"
            assert results[0].confidence == pytest.approx(0.75)

    asyncio.run(scenario())
    assert observed[0].headers["User-Agent"] == "ridebuilder-tests"


def test_provider_rate_limits_are_typed_and_preserve_retry_hint() -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(
            429,
            headers={"Retry-After": "60"},
            json={"message": "slow down: api_key=secret"},
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            provider = GraphHopperProvider("secret", client=client)
            with pytest.raises(ProviderRateLimitError) as captured:
                await provider.geocode("Coffee")
            assert captured.value.retry_after == "60"
            assert "secret" not in str(captured.value)

    asyncio.run(scenario())
