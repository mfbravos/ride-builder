import json
import threading
from pathlib import Path
from urllib.request import Request, urlopen

import pytest
from pydantic import ValidationError

from ridebuilder.models import StopOrder
from ridebuilder.webapp import WebBuildRequest, WebStop, _load_env_file, create_server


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
