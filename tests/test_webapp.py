import json
import threading
from pathlib import Path
from urllib.request import Request, urlopen

import pytest
from pydantic import ValidationError

from ridebuilder.models import DistancePriority, StopOrder
from ridebuilder.webapp import (
    WebBuildRequest,
    WebStop,
    _apply_web_distance_preferences,
    _bakersfield_browser_preset,
    _current_route_summary,
    _hydrate_known_poi_coordinates,
    _load_bakersfield_preset,
    _load_env_file,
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
    assert template.loop is True
    assert [poi.address for poi in pois] == [
        "100 Start St, Bakersfield, CA",
        "200 Taco Ave, Bakersfield, CA",
        "300 Coffee Rd, Bakersfield, CA",
    ]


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


def test_local_server_serves_ui_configuration_and_rejects_missing_key(
    tmp_path: Path, monkeypatch: object
) -> None:
    monkeypatch.delenv("GRAPHHOPPER_API_KEY", raising=False)
    try:
        server = create_server(tmp_path, port=0)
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
