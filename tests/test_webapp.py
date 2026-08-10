import asyncio
import json
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import Request, urlopen

import pytest
from pydantic import ValidationError

from ridebuilder.geocoding import GeocodingResult
from ridebuilder.models import (
    Coordinate,
    DistancePriority,
    GeometryQualityMetrics,
    RouteCandidate,
    RouteGeometry,
    RouteIssue,
    RouteMetrics,
    RouteStage,
    StopOrder,
)
from ridebuilder.webapp import (
    AddressSearchRequest,
    NoSaferAlternativeError,
    WebApplication,
    WebBuildRequest,
    WebJob,
    WebProviderConfigurationError,
    WebStageAvoidRequest,
    WebStop,
    _apply_web_coordinates,
    _apply_web_distance_preferences,
    _bakersfield_browser_preset,
    _candidate_summary,
    _contained_file,
    _current_route_summary,
    _distinct_geometry_candidates,
    _hydrate_known_poi_coordinates,
    _load_bakersfield_preset,
    _load_env_file,
    _load_manifest_candidates,
    _provider_suggestion_address,
    _recommended_alternatives,
    _search_local_poi_catalog,
    _trusted_local_host,
    _trusted_local_origin,
    create_server,
)


def _request() -> WebBuildRequest:
    return WebBuildRequest(
        name="Saturday snacks",
        start_name="Home",
        start_address="100 Start St, Bakersfield, CA",
        stops=[
            WebStop(name="Tacos", address="200 Taco Ave, Bakersfield, CA"),
            WebStop(name="Coffee", address="300 Coffee Rd, Bakersfield, CA"),
        ],
        target_miles=35,
        optimize_order=True,
    )


def _quality(
    *, major: float, bike: float, repeated: float = 0, zigzags: int = 0
) -> GeometryQualityMetrics:
    return GeometryQualityMetrics(
        direct_distance_meters=10_000,
        detour_ratio=1,
        net_progress_ratio=1,
        repeated_edge_percent=repeated,
        loopback_distance_meters=0,
        parallel_return_count=0,
        u_turn_count=0,
        sharp_turn_count=0,
        sharp_turn_density=0,
        rectangular_loop_count=0,
        artificial_detour_count=0,
        metadata_coverage_percent=100,
        bike_infrastructure_percent=bike,
        major_road_percent=major,
        zigzag_count=zigzags,
    )


def _candidate(
    candidate_id: str,
    *,
    score: float,
    miles: float,
    major: float,
    bike: float,
    repeated: float = 0,
    middle_longitude: float = -119.05,
) -> RouteCandidate:
    quality = _quality(major=major, bike=bike, repeated=repeated)
    stage = RouteStage(
        from_poi_id="start",
        to_poi_id="stop",
        geometry=RouteGeometry(
            points=[
                Coordinate(latitude=35, longitude=-119),
                Coordinate(latitude=35.05, longitude=middle_longitude),
                Coordinate(latitude=35.1, longitude=-119.1),
            ]
        ),
        metrics=RouteMetrics(distance_meters=miles * 1609.344),
        quality=quality,
        issues=[
            RouteIssue(
                kind="busy-road",
                start_index=0,
                end_index=2,
                message="Busy-road exposure",
            )
        ],
    )
    return RouteCandidate(
        id=candidate_id,
        provider="test",
        strategy=candidate_id,
        score=score,
        stages=[stage],
        metrics=RouteMetrics(distance_meters=miles * 1609.344),
        quality=quality,
    )


def _write_manifest(output: Path, candidates: list[RouteCandidate]) -> None:
    for candidate in candidates:
        route = output / "alternatives" / candidate.id / "route.json"
        route.parent.mkdir(parents=True, exist_ok=True)
        route.write_text(candidate.model_dump_json(), encoding="utf-8")
    (output / "manifest.json").write_text(
        json.dumps({"candidate_ids": [candidate.id for candidate in candidates], "artifacts": []}),
        encoding="utf-8",
    )


def test_web_request_builds_domain_models() -> None:
    template, pois = _request().to_domain()

    assert template.name == "Saturday snacks"
    assert template.start == "home"
    assert template.stops == ["tacos", "coffee"]
    assert template.stop_order is StopOrder.OPTIMIZED
    assert template.target_distance.value == 35
    assert template.preferred_distance_minimum is not None
    assert template.preferred_distance_maximum is not None
    assert template.preferred_distance_minimum.value == 31.5
    assert template.preferred_distance_maximum.value == 38.5
    assert template.distance_targeting.priority is DistancePriority.BALANCED
    assert template.candidate_count == 5
    assert template.loop is True
    assert [poi.address for poi in pois] == [
        "100 Start St, Bakersfield, CA",
        "200 Taco Ave, Bakersfield, CA",
        "300 Coffee Rd, Bakersfield, CA",
    ]


def test_web_request_preserves_user_confirmed_coordinates() -> None:
    request = WebBuildRequest(
        start_address="100 Start St",
        start_lat=35.1,
        start_lon=-119.1,
        stops=[WebStop(name="Cafe", address="200 Cafe Rd", lat=35.2, lon=-119.2)],
    )

    _, pois = request.to_domain()

    assert [(poi.latitude, poi.longitude) for poi in pois] == [
        (35.1, -119.1),
        (35.2, -119.2),
    ]


@pytest.mark.parametrize(
    "payload, message",
    [
        (
            {"start_address": "Start", "start_lat": 35, "stops": [{"name": "A", "address": "A"}]},
            "start_lat and start_lon must be provided together",
        ),
        (
            {
                "start_address": "Start",
                "stops": [{"name": "A", "address": "A", "lat": 35}],
            },
            "lat and lon must be provided together",
        ),
    ],
)
def test_web_request_rejects_partial_coordinates(payload: dict[str, object], message: str) -> None:
    with pytest.raises(ValidationError, match=message):
        WebBuildRequest.model_validate(payload)


def test_web_request_rejects_duplicate_addresses() -> None:
    with pytest.raises(ValidationError, match="addresses must be unique"):
        WebBuildRequest(
            start_address="same",
            stops=[WebStop(name="Stop", address="SAME")],
        )


def test_web_request_rejects_target_outside_preferred_range() -> None:
    with pytest.raises(ValidationError, match="target distance must be inside"):
        WebBuildRequest.model_validate(
            {
                **_request().model_dump(),
                "preferred_minimum_miles": 40,
                "preferred_maximum_miles": 45,
            }
        )


def test_preset_distance_overrides_preserve_verified_corridors() -> None:
    root = Path(__file__).parents[1]
    template, _ = _load_bakersfield_preset(root)
    request = WebBuildRequest.model_validate(
        {
            **_request().model_dump(),
            "target_miles": 63,
            "preferred_minimum_miles": 60,
            "preferred_maximum_miles": 66,
            "distance_priority": "strict",
            "preset": "bakersfield-hot-chicken",
        }
    )

    updated = _apply_web_distance_preferences(template, request)

    assert updated.target_distance.value == 63
    assert updated.preferred_distance_minimum is not None
    assert updated.preferred_distance_minimum.value == 60
    assert updated.distance_targeting.priority is DistancePriority.STRICT
    assert updated.corridors == template.corridors
    assert updated.stages == template.stages


def test_bakersfield_preset_matches_requested_sandwich_stops() -> None:
    root = Path(__file__).parents[1]
    template, pois = _load_bakersfield_preset(root)
    preset = _bakersfield_browser_preset()

    assert template.target_distance.value == 39
    assert template.stops == [
        "angry-chickz",
        "daves-hot-chicken",
        "stupid-wings",
        "jollibee",
        "chick-fil-a-stockdale",
    ]
    selected = {poi.id: poi for poi in pois if poi.id in {template.start, *template.stops}}
    assert all(poi.coordinate is not None for poi in selected.values())
    assert [stop["name"] for stop in preset["stops"]] == [
        "Angry Chickz - Calloway",
        "Dave's Hot Chicken",
        "Stupid Wings",
        "Jollibee",
        "Chick-fil-A",
    ]
    assert preset["targetMiles"] == 39


def test_preset_uses_user_confirmed_pin_positions() -> None:
    root = Path(__file__).parents[1]
    template, pois = _load_bakersfield_preset(root)
    preset = _bakersfield_browser_preset()
    request = WebBuildRequest(
        name=str(preset["name"]),
        start_name=str(preset["startName"]),
        start_address=str(preset["startAddress"]),
        start_lat=35.3,
        start_lon=-119.3,
        stops=[
            WebStop.model_validate(
                {
                    **stop,
                    "lat": 35.4 + index / 100,
                    "lon": -119.4 - index / 100,
                }
            )
            for index, stop in enumerate(preset["stops"])
        ],
        target_miles=39,
        preset="bakersfield-hot-chicken",
    )

    updated = _apply_web_coordinates(template, pois, request)
    by_id = {poi.id: poi for poi in updated}

    assert by_id[template.start].coordinate == Coordinate(latitude=35.3, longitude=-119.3)
    assert by_id[template.stops[0]].coordinate == Coordinate(latitude=35.4, longitude=-119.4)
    assert "user-confirmed web pin" in (by_id[template.stops[0]].source or "")


def test_custom_form_reuses_verified_coordinates_for_known_addresses() -> None:
    root = Path(__file__).parents[1]
    request = WebBuildRequest(
        name="Custom chicken order",
        start_name="The park",
        start_address="7400 Quailwood Drive, Bakersfield, California 93309",
        stops=[
            WebStop(name="daves", address="5291 Gosford Road, Bakersfield, CA 93313"),
            WebStop(name="angry", address="2765 Calloway Dr, Bakersfield, CA 93312"),
            WebStop(name="chick", address="5260 Stockdale Highway, Bakersfield, CA 93309"),
        ],
        target_miles=39,
    )
    _, pois = request.to_domain()

    hydrated = _hydrate_known_poi_coordinates(root, pois)

    assert [poi.id for poi in hydrated] == ["the-park", "daves", "angry", "chick"]
    assert [(poi.latitude, poi.longitude) for poi in hydrated] == [
        (35.3568585, -119.0855084),
        (35.3067543, -119.0922587),
        (35.38623, -119.1099822),
        (35.354678, -119.0605072),
    ]
    assert all("verified local POI catalog" in (poi.source or "") for poi in hydrated)


def test_geocode_uses_verified_local_catalog_without_provider_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).parents[1]
    request = WebBuildRequest(
        start_name="Quailwood Park",
        start_address="7400 Quailwood Dr, Bakersfield, CA 93309",
        stops=[
            WebStop(
                name="Dave's Hot Chicken",
                address="5291 Gosford Rd, Bakersfield, CA 93313",
            )
        ],
    )
    monkeypatch.delenv("GRAPHHOPPER_API_KEY", raising=False)
    application = WebApplication(
        root=root,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    try:
        payload = application.geocode(request)
    finally:
        application.close()

    locations = payload["locations"]
    assert [location["kind"] for location in locations] == ["start", "stop"]
    assert all(location["verified"] is True for location in locations)
    assert all(location["source"] == "local catalog" for location in locations)


def test_address_search_matches_local_catalog_by_name_and_address_without_provider(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = Path(__file__).parents[1]
    monkeypatch.delenv("GRAPHHOPPER_API_KEY", raising=False)
    monkeypatch.setattr(
        "ridebuilder.webapp._create_provider",
        lambda _args: pytest.fail("local matches must not create a provider"),
    )
    application = WebApplication(
        root=root,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    try:
        by_name = application.address_search(AddressSearchRequest(query="daves", limit=5))
        by_name_and_city = application.address_search(
            AddressSearchRequest(query="daves bakersfield", limit=5)
        )
        by_address = application.address_search(AddressSearchRequest(query="5291 Gosford", limit=5))
        by_address_alias = application.address_search(
            AddressSearchRequest(query="5291 Gosford Road", limit=5)
        )
    finally:
        application.close()

    expected = {
        "label": "Dave's Hot Chicken",
        "address": "5291 Gosford Rd, Bakersfield, CA 93313",
        "lat": 35.3067543,
        "lon": -119.0922587,
        "source": "local catalog",
        "verified": True,
    }
    assert by_name == {"suggestions": [expected]}
    assert by_name_and_city == {"suggestions": [expected]}
    assert by_address == {"suggestions": [expected]}
    assert by_address_alias == {"suggestions": [expected]}


def test_local_catalog_search_ranks_name_matches_and_honors_limit() -> None:
    root = Path(__file__).parents[1]

    suggestions = _search_local_poi_catalog(root, "chicken", 2)

    assert len(suggestions) == 2
    assert all(suggestion["verified"] is True for suggestion in suggestions)
    assert all(suggestion["source"] == "local catalog" for suggestion in suggestions)


def test_provider_suggestion_preserves_a_typed_house_number_missing_from_label() -> None:
    query = "Bakersfield City Hall, 1501 Truxtun Ave, Bakersfield, CA 93301"
    incomplete = "Bakersfield City Hall, Truxtun Avenue, Bakersfield, California"
    complete = "Bakersfield City Hall, 1501 Truxtun Avenue, Bakersfield, California"

    assert _provider_suggestion_address(query, incomplete) == query
    assert _provider_suggestion_address(query, complete) == complete
    assert _provider_suggestion_address("Bakersfield City Hall", incomplete) == incomplete


def test_address_search_uses_cached_provider_fallback_and_deduplicates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, int]] = []

    class FakeProvider:
        name = "graphhopper"

        async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
            calls.append((query, limit))
            duplicate_coordinate = Coordinate(latitude=35.4, longitude=-119.2)
            return [
                GeocodingResult(label="Coffee One, Bakersfield", coordinate=duplicate_coordinate),
                GeocodingResult(label="Same pin", coordinate=duplicate_coordinate),
                GeocodingResult(
                    label="Coffee Two, Bakersfield",
                    coordinate=Coordinate(latitude=35.41, longitude=-119.21),
                ),
            ]

        async def aclose(self) -> None:
            return None

    monkeypatch.setenv("GRAPHHOPPER_API_KEY", "test-key")
    monkeypatch.setattr("ridebuilder.webapp._create_provider", lambda _args: FakeProvider())
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    request = AddressSearchRequest(query="new coffee shop", limit=3)
    try:
        first = application.address_search(request)
        second = application.address_search(request)
    finally:
        application.close()

    assert calls == [("new coffee shop", 5)]
    assert first == second
    assert [item["label"] for item in first["suggestions"]] == [
        "Coffee One, Bakersfield",
        "Coffee Two, Bakersfield",
    ]
    assert all(item["verified"] is False for item in first["suggestions"])
    assert all(item["source"] == "graphhopper geocoder" for item in first["suggestions"])


def test_address_search_requires_provider_only_after_local_miss(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GRAPHHOPPER_API_KEY", raising=False)
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    try:
        with pytest.raises(
            WebProviderConfigurationError,
            match="No local address matched and GraphHopper is not configured",
        ):
            application.address_search(AddressSearchRequest(query="unknown address"))
    finally:
        application.close()


def test_address_search_can_disable_provider_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("GRAPHHOPPER_API_KEY", raising=False)
    monkeypatch.setattr(
        "ridebuilder.webapp._create_provider",
        lambda _args: pytest.fail("provider fallback was disabled"),
    )
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    try:
        result = application.address_search(
            AddressSearchRequest(query="unknown address", provider_fallback=False)
        )
    finally:
        application.close()

    assert result == {"suggestions": []}


def test_geocode_reuses_selected_suggestion_with_honest_provenance(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    request = WebBuildRequest(
        start_address="123 Provider Pl, Bakersfield, CA",
        start_lat=35.3,
        start_lon=-119.1,
        start_coordinate_source="graphhopper geocoder",
        start_coordinate_verified=True,
        stops=[
            WebStop(
                name="Dave's Hot Chicken",
                address="5291 Gosford Rd, Bakersfield, CA 93313",
                lat=35.3067543,
                lon=-119.0922587,
                coordinate_source="local catalog",
                coordinate_verified=True,
            )
        ],
    )
    application = WebApplication(
        root=Path(__file__).parents[1],
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )

    async def unexpected_provider(*_args: object) -> list[object]:
        pytest.fail("submitted suggestion coordinates must not be geocoded again")

    monkeypatch.setattr(application, "_provider_geocode", unexpected_provider)
    try:
        payload = application.geocode(request)
    finally:
        application.close()

    assert [(item["source"], item["verified"]) for item in payload["locations"]] == [
        ("graphhopper geocoder", False),
        ("local catalog", True),
    ]


def test_address_search_coalesces_identical_requests_and_serializes_provider_calls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, int, float]] = []

    class SlowProvider:
        name = "graphhopper"

        async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
            calls.append((query, limit, time.monotonic()))
            await asyncio.sleep(0.02)
            return [
                GeocodingResult(
                    label=query,
                    coordinate=Coordinate(
                        latitude=35.3 + len(query) / 10_000,
                        longitude=-119.1,
                    ),
                )
            ]

        async def aclose(self) -> None:
            return None

    monkeypatch.setenv("GRAPHHOPPER_API_KEY", "test-key")
    monkeypatch.setattr("ridebuilder.webapp._create_provider", lambda _args: SlowProvider())
    monkeypatch.setattr("ridebuilder.webapp._default_rate_limit", lambda _name: 20.0)
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    barrier = threading.Barrier(3)

    def search(query: str) -> dict[str, object]:
        barrier.wait()
        return application.address_search(AddressSearchRequest(query=query))

    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(search, "same query")
            duplicate = executor.submit(search, "same query")
            barrier.wait()
            assert first.result() == duplicate.result()
        assert [(query, limit) for query, limit, _ in calls] == [("same query", 5)]

        calls.clear()
        barrier = threading.Barrier(3)
        with ThreadPoolExecutor(max_workers=2) as executor:
            first = executor.submit(search, "first distinct")
            second = executor.submit(search, "second distinct")
            barrier.wait()
            first.result()
            second.result()
    finally:
        application.close()

    assert len(calls) == 2
    assert abs(calls[1][2] - calls[0][2]) >= 0.04


def test_autocomplete_and_confirmation_share_canonical_geocode_cache(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[str, int]] = []

    class FakeProvider:
        name = "graphhopper"

        async def geocode(self, query: str, *, limit: int = 5) -> list[GeocodingResult]:
            calls.append((query, limit))
            return [
                GeocodingResult(
                    label="123 New Place, Bakersfield, CA 93309",
                    coordinate=Coordinate(latitude=35.35, longitude=-119.08),
                )
            ]

        async def aclose(self) -> None:
            return None

    monkeypatch.setenv("GRAPHHOPPER_API_KEY", "test-key")
    monkeypatch.setattr("ridebuilder.webapp._create_provider", lambda _args: FakeProvider())
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    query = "123 New Place, Bakersfield, CA 93309"
    try:
        suggestions = application.address_search(AddressSearchRequest(query=query, limit=2))
        confirmed = application.geocode(
            WebBuildRequest(
                start_address=query,
                stops=[
                    WebStop(
                        name="Already placed",
                        address="456 Other Rd",
                        lat=35.4,
                        lon=-119.2,
                    )
                ],
            )
        )
    finally:
        application.close()

    assert suggestions["suggestions"][0]["lat"] == 35.35
    assert confirmed["locations"][0]["lat"] == 35.35
    assert calls == [(query, 5)]


@pytest.mark.parametrize(
    "payload",
    [
        {"query": "ab"},
        {"query": "valid", "limit": 0},
        {"query": "valid", "limit": 6},
        {"query": "valid", "unexpected": True},
    ],
)
def test_address_search_request_validation(payload: dict[str, object]) -> None:
    with pytest.raises(ValidationError):
        AddressSearchRequest.model_validate(payload)


def test_coordinate_provenance_requires_coordinates_and_a_complete_pair() -> None:
    with pytest.raises(ValidationError, match="coordinate provenance requires lat and lon"):
        WebStop(
            name="Cafe",
            address="Cafe",
            coordinate_source="local catalog",
            coordinate_verified=True,
        )
    with pytest.raises(ValidationError, match="must be provided together"):
        WebBuildRequest(
            start_address="Start",
            start_lat=35,
            start_lon=-119,
            start_coordinate_source="graphhopper geocoder",
            stops=[WebStop(name="Cafe", address="Cafe")],
        )


def test_local_page_exposes_distance_priority_and_range_controls() -> None:
    html = (
        Path(__file__).parents[1] / "src" / "ridebuilder" / "web_assets" / "index.html"
    ).read_text(encoding="utf-8")

    assert 'id="distance-priority"' in html
    assert 'id="preferred-min-miles"' in html
    assert 'id="preferred-max-miles"' in html


def test_current_route_summary_reads_generated_winner(tmp_path: Path) -> None:
    winner = tmp_path / "winner.json"
    winner.write_text(
        json.dumps(
            {
                "metrics": {"distance_meters": 96_077},
                "stages": [{}, {}, {}, {}, {}, {}, {}],
            }
        ),
        encoding="utf-8",
    )

    summary = _current_route_summary(winner)

    assert summary == {"distanceMiles": 59.7, "stageCount": 7}


def test_candidate_result_exposes_metrics_warnings_maps_and_export_profiles() -> None:
    template, _ = _request().to_domain()
    candidate = _candidate("busy-route", score=70, miles=35, major=65, bike=10, repeated=12)

    summary = _candidate_summary("web-" + "a" * 32, candidate, template)

    assert summary["candidateId"] == "busy-route"
    assert summary["geojsonUrl"].endswith("/alternatives/busy-route/route.geojson")
    assert summary["mapUrl"].endswith("/alternatives/busy-route/route.html")
    assert set(summary["downloads"]) >= {
        "GPX (universal)",
        "GPX (Ride with GPS)",
        "GPX (Garmin)",
        "GPX (Komoot)",
        "GPX (staged)",
        "Ride notes",
    }
    stage = summary["stages"][0]
    warning_ids = {warning["id"] for warning in stage["warnings"]}
    assert "stage-1-major-road" in warning_ids
    assert "stage-1-repeated-road" in warning_ids
    assert summary["stageWarnings"] == [stage]


def test_recommendations_rank_safety_balance_and_distance_without_fake_duplicates() -> None:
    template, _ = _request().to_domain()
    candidates = [
        _candidate_summary(
            "web-" + "a" * 32,
            _candidate("balanced", score=90, miles=33, major=30, bike=60),
            template,
        ),
        _candidate_summary(
            "web-" + "a" * 32,
            _candidate("safer", score=50, miles=30, major=15, bike=80),
            template,
        ),
        _candidate_summary(
            "web-" + "a" * 32,
            _candidate("distance", score=60, miles=35, major=40, bike=50),
            template,
        ),
    ]

    alternatives = _recommended_alternatives(candidates, 35 * 1609.344)

    assert [(card["candidateId"], card["recommendationBadges"]) for card in alternatives] == [
        ("safer", ["Safer"]),
        ("balanced", ["Balanced"]),
        ("distance", ["Distance-focused"]),
    ]
    assert [card["label"] for card in alternatives] == [
        "Safer",
        "Balanced",
        "Distance-focused",
    ]
    assert alternatives[0]["badges"] == ["Safer"]
    assert alternatives[0]["description"] == (
        "Lowest worst-stage major-road exposure; ties favor lower route-wide exposure, "
        "more bike infrastructure, then less repeated roadway."
    )
    one_route = _recommended_alternatives([candidates[0]], 30 * 1609.344)
    assert len(one_route) == 1
    assert one_route[0]["recommendationBadges"] == [
        "Safer",
        "Balanced",
        "Distance-focused",
    ]
    assert one_route[0]["badges"] == one_route[0]["recommendationBadges"]

    extra = _candidate_summary(
        "web-" + "a" * 32,
        _candidate("low-stress", score=40, miles=28, major=20, bike=40),
        template,
    )
    with_extra = _recommended_alternatives([*candidates, extra], 35 * 1609.344)
    assert [card["candidateId"] for card in with_extra] == [
        "safer",
        "balanced",
        "distance",
        "low-stress",
    ]
    assert with_extra[-1]["label"] == "Low Stress"
    assert with_extra[-1]["badges"] == ["Low Stress"]
    assert "compare its measured route quality" in with_extra[-1]["description"]


def test_distinct_geometry_candidates_preserves_rank_and_removes_duplicate_routes() -> None:
    first = _candidate("first", score=90, miles=35, major=20, bike=70)
    first_points = first.stages[0].geometry.points
    duplicate_stage = first.stages[0].model_copy(
        update={
            "geometry": RouteGeometry(
                points=[
                    first_points[0],
                    Coordinate(latitude=35.025, longitude=-119.025),
                    first_points[1],
                    first_points[2],
                ]
            )
        }
    )
    duplicate = first.model_copy(
        update={"id": "duplicate", "score": 80, "stages": [duplicate_stage]}
    )
    different = _candidate(
        "different",
        score=70,
        miles=36,
        major=25,
        bike=65,
        middle_longitude=-119.2,
    )

    result = _distinct_geometry_candidates([first, duplicate, different])

    assert [candidate.id for candidate in result] == ["first", "different"]


def test_manifest_loader_ignores_stale_candidate_directories(tmp_path: Path) -> None:
    current = _candidate("current", score=80, miles=35, major=30, bike=60)
    stale = _candidate("stale", score=99, miles=35, major=1, bike=99)
    _write_manifest(tmp_path, [current])
    stale_path = tmp_path / "alternatives" / stale.id / "route.json"
    stale_path.parent.mkdir(parents=True)
    stale_path.write_text(stale.model_dump_json(), encoding="utf-8")

    loaded = _load_manifest_candidates(tmp_path)

    assert [candidate.id for candidate in loaded] == ["current"]


def test_selection_persists_and_history_survives_restart(tmp_path: Path) -> None:
    template, _ = _request().to_domain()
    current = _candidate("current", score=90, miles=35, major=60, bike=20)
    safer = _candidate("safer", score=70, miles=37, major=30, bike=60, middle_longitude=-119.15)
    job_id = "web-" + "b" * 32
    output = tmp_path / "web" / job_id
    _write_manifest(output, [current, safer])
    summaries = [_candidate_summary(job_id, item, template) for item in [current, safer]]
    job = WebJob(id=job_id, request=_request(), output=output)
    job.status = "complete"
    job.selected_candidate_id = current.id
    job.result = {
        "name": "Saturday snacks",
        "candidates": summaries,
        "alternatives": _recommended_alternatives(
            summaries, template.target_distance.kilometers * 1000
        ),
        "selectedCandidate": summaries[0],
        "selectedCandidateId": current.id,
    }
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    application.jobs[job_id] = job
    application._persist_job(job)
    try:
        response = application.select_candidate(job_id, safer.id)
    finally:
        application.close()

    restarted = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    try:
        restarted_response = restarted.select_candidate(job_id, current.id)
        history = restarted.list_rides()
        record = restarted.get_ride(job_id)
    finally:
        restarted.close()

    assert response["selectedCandidateId"] == safer.id
    assert response["result"]["selectedCandidateId"] == safer.id
    assert response["downloads"]["GPX (Ride with GPS)"].endswith("/safer/route-ride-with-gps.gpx")
    assert restarted_response["selectedCandidateId"] == current.id
    assert history[0]["selectedCandidateId"] == current.id
    assert history[0]["gpxUrl"].endswith("/current/route.gpx")
    assert record is not None
    assert record["request"]["start_address"] == "100 Start St, Bakersfield, CA"
    assert record["selectedCandidateId"] == current.id


def test_history_lists_only_completed_rides(tmp_path: Path) -> None:
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    complete = WebJob(
        id="web-" + "1" * 32,
        request=_request(),
        output=application.output_root / ("web-" + "1" * 32),
        status="complete",
    )
    interrupted = WebJob(
        id="web-" + "2" * 32,
        request=_request(),
        output=application.output_root / ("web-" + "2" * 32),
        status="building",
    )
    application._persist_job(complete)
    application._persist_job(interrupted)
    try:
        history = application.list_rides()
    finally:
        application.close()

    assert [ride["id"] for ride in history] == [complete.id]


def test_stage_avoidance_selects_only_materially_safer_existing_geometry(
    tmp_path: Path,
) -> None:
    template, _ = _request().to_domain()
    current = _candidate("current", score=90, miles=35, major=80, bike=10)
    safer = _candidate("safer", score=70, miles=37, major=40, bike=40, middle_longitude=-119.2)
    job_id = "web-" + "c" * 32
    output = tmp_path / "web" / job_id
    _write_manifest(output, [current, safer])
    summaries = [_candidate_summary(job_id, item, template) for item in [current, safer]]
    job = WebJob(id=job_id, request=_request(), output=output)
    job.status = "complete"
    job.selected_candidate_id = current.id
    job.result = {
        "name": "Ride",
        "candidates": summaries,
        "selectedCandidate": summaries[0],
        "selectedCandidateId": current.id,
    }
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    application.jobs[job_id] = job
    application._persist_job(job)
    try:
        response = application.avoid_stage(
            job_id, WebStageAvoidRequest(warningId="stage-1-major-road")
        )
    finally:
        application.close()

    assert response["previousCandidateId"] == current.id
    assert response["selectedCandidateId"] == safer.id
    assert response["overlapPercent"] < 1
    assert response["result"]["selectedCandidateId"] == safer.id


def test_stage_avoidance_finds_matching_leg_after_stop_order_changes(tmp_path: Path) -> None:
    template, _ = _request().to_domain()
    current = _candidate("current", score=90, miles=35, major=80, bike=10)
    safer = _candidate("safer", score=70, miles=37, major=40, bike=40, middle_longitude=-119.2)
    prefix = safer.stages[0].model_copy(
        update={
            "from_poi_id": "other",
            "to_poi_id": "start",
            "geometry": RouteGeometry(
                points=[
                    Coordinate(latitude=34.8, longitude=-118.8),
                    Coordinate(latitude=34.9, longitude=-118.9),
                ]
            ),
        }
    )
    safer = safer.model_copy(update={"stages": [prefix, safer.stages[0]]})
    job_id = "web-" + "f" * 32
    output = tmp_path / "web" / job_id
    _write_manifest(output, [current, safer])
    summaries = [_candidate_summary(job_id, item, template) for item in [current, safer]]
    job = WebJob(id=job_id, request=_request(), output=output)
    job.status = "complete"
    job.selected_candidate_id = current.id
    job.result = {
        "name": "Ride",
        "candidates": summaries,
        "selectedCandidate": summaries[0],
        "selectedCandidateId": current.id,
    }
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    application.jobs[job_id] = job
    application._persist_job(job)
    try:
        response = application.avoid_stage(
            job_id, WebStageAvoidRequest(warningId="stage-1-major-road")
        )
    finally:
        application.close()

    assert response["selectedCandidateId"] == safer.id
    assert response["alternativeStageIndex"] == 2
    assert response["stageAdjacencyRemoved"] is False


def test_stage_avoidance_reports_when_no_materially_safer_candidate(
    tmp_path: Path,
) -> None:
    template, _ = _request().to_domain()
    current = _candidate("current", score=90, miles=35, major=80, bike=10)
    equivalent = _candidate(
        "equivalent",
        score=70,
        miles=37,
        major=78,
        bike=12,
        middle_longitude=-119.2,
    )
    job_id = "web-" + "d" * 32
    output = tmp_path / "web" / job_id
    _write_manifest(output, [current, equivalent])
    summaries = [_candidate_summary(job_id, item, template) for item in [current, equivalent]]
    job = WebJob(id=job_id, request=_request(), output=output)
    job.status = "complete"
    job.selected_candidate_id = current.id
    job.result = {"name": "Ride", "candidates": summaries}
    application = WebApplication(
        root=tmp_path,
        output_root=tmp_path / "web",
        database=tmp_path / "rides.sqlite3",
    )
    application.jobs[job_id] = job
    try:
        with pytest.raises(NoSaferAlternativeError, match="No generated route materially"):
            application.avoid_stage(job_id, WebStageAvoidRequest(warningId="stage-1-major-road"))
    finally:
        application.close()


def test_env_file_loads_values_without_overwriting(tmp_path: Path, monkeypatch: object) -> None:
    env_file = tmp_path / ".env.local"
    env_file.write_text(
        "# local settings\nexport WEBAPP_TEST_KEY='from file'\nUNCHANGED=new\n",
        encoding="utf-8",
    )
    monkeypatch.setenv("UNCHANGED", "original")
    monkeypatch.delenv("WEBAPP_TEST_KEY", raising=False)

    _load_env_file(env_file)

    assert __import__("os").environ["WEBAPP_TEST_KEY"] == "from file"
    assert __import__("os").environ["UNCHANGED"] == "original"


def test_local_request_guards_accept_only_exact_loopback_origin_and_host() -> None:
    assert _trusted_local_host("127.0.0.1:8765", 8765)
    assert _trusted_local_host("localhost:8765", 8765)
    assert not _trusted_local_host("localhost.attacker.example:8765", 8765)
    assert not _trusted_local_host("127.0.0.1:9999", 8765)
    assert not _trusted_local_host(None, 8765)
    assert _trusted_local_origin("http://127.0.0.1:8765", 8765)
    assert _trusted_local_origin("http://localhost:8765", 8765)
    assert not _trusted_local_origin("https://localhost:8765", 8765)
    assert not _trusted_local_origin("http://attacker.example", 8765)
    assert not _trusted_local_origin("null", 8765)


def test_contained_file_rejects_symlinks_outside_allowed_artifact_root(tmp_path: Path) -> None:
    root = tmp_path / "run"
    root.mkdir()
    inside = root / "route.gpx"
    inside.write_text("inside", encoding="utf-8")
    outside = tmp_path / "secret.txt"
    outside.write_text("outside", encoding="utf-8")
    escape = root / "winner.gpx"
    escape.symlink_to(outside)

    assert _contained_file(inside, root) == inside.resolve()
    assert _contained_file(escape, root) is None
    assert _contained_file(root / "missing.gpx", root) is None


def test_local_server_serves_ui_configuration_and_rejects_missing_key(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.delenv("GRAPHHOPPER_API_KEY", raising=False)
    try:
        server = create_server(
            Path(__file__).parents[1],
            port=0,
            output=tmp_path / "web",
            database=tmp_path / "rides.sqlite3",
        )
    except PermissionError:
        pytest.skip("this sandbox does not allow opening loopback sockets")
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    base = f"http://127.0.0.1:{server.server_address[1]}"
    try:
        with urlopen(f"{base}/", timeout=3) as response:
            assert response.status == 200
            assert b"Turn a list of destinations" in response.read()
        with urlopen(f"{base}/api/config", timeout=3) as response:
            configuration = json.load(response)
            assert configuration["private"] is True
            assert configuration["providerConfigured"] is False
        local_search_request = Request(
            f"{base}/api/address-search",
            data=json.dumps({"query": "daves", "limit": 5}).encode(),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        with urlopen(local_search_request, timeout=3) as response:
            assert response.status == 200
            address_results = json.load(response)
            assert address_results["suggestions"][0]["label"] == "Dave's Hot Chicken"
            assert address_results["suggestions"][0]["verified"] is True
        invalid_search_request = Request(
            f"{base}/api/address-search",
            data=json.dumps({"query": "ab"}).encode(),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        with pytest.raises(Exception) as raised:
            urlopen(invalid_search_request, timeout=3)
        assert getattr(raised.value, "code", None) == 400
        unavailable_search_request = Request(
            f"{base}/api/address-search",
            data=json.dumps({"query": "unknown new address"}).encode(),
            headers={"Content-Type": "application/json", "Origin": base},
            method="POST",
        )
        with pytest.raises(Exception) as raised:
            urlopen(unavailable_search_request, timeout=3)
        assert getattr(raised.value, "code", None) == 503
        non_json_request = Request(
            f"{base}/api/build",
            data=_request().model_dump_json().encode(),
            headers={"Content-Type": "text/plain"},
            method="POST",
        )
        with pytest.raises(Exception) as raised:
            urlopen(non_json_request, timeout=3)
        assert getattr(raised.value, "code", None) == 415
        cross_origin_request = Request(
            f"{base}/api/build",
            data=_request().model_dump_json().encode(),
            headers={"Content-Type": "application/json", "Origin": "https://example.com"},
            method="POST",
        )
        with pytest.raises(Exception) as raised:
            urlopen(cross_origin_request, timeout=3)
        assert getattr(raised.value, "code", None) == 403
        request = Request(
            f"{base}/api/build",
            data=_request().model_dump_json().encode(),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with pytest.raises(Exception) as raised:
            urlopen(request, timeout=3)
        assert getattr(raised.value, "code", None) == 503
    finally:
        server.shutdown()
        server.server_close()
        server.application.close()
        thread.join(timeout=3)
