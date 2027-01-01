import asyncio
import logging
import os
import re
from dataclasses import replace

os.environ["PLK_API_KEY"] = "test-key"
os.environ.setdefault("PLK_API_BASE_URL", "https://pdp-api.plk-sa.pl")

import httpx
import pytest
import respx
from fastapi.testclient import TestClient

from app import main
from app.main import app

BASE_URL = "https://pdp-api.plk-sa.pl"
LOGGER_NAME = "pkp_api"


def _mock_empty_upstream(router: respx.MockRouter) -> None:
    router.get(f"{BASE_URL}/api/v1/schedules").mock(
        return_value=httpx.Response(200, json={"routes": []})
    )
    router.get(f"{BASE_URL}/api/v1/operations").mock(
        return_value=httpx.Response(
            200, json={"pagination": {"hasNextPage": False}, "trains": []}
        )
    )


def _request_log_lines(caplog) -> list[str]:
    return [
        record.getMessage()
        for record in caplog.records
        if record.name == LOGGER_NAME
    ]


def test_departures_logs_client_ip_and_user_agent(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with respx.mock(assert_all_mocked=False) as router:
        _mock_empty_upstream(router)
        with TestClient(app) as client:
            response = client.get(
                "/api/v1/departures?limit=3",
                headers={"User-Agent": "Inkplate2-Test/1.0"},
            )

    assert response.status_code == 200
    lines = _request_log_lines(caplog)
    assert lines
    line = lines[-1]
    assert "GET /api/v1/departures?limit=3 200" in line
    assert "user_agent=Inkplate2-Test/1.0" in line
    assert "ip=" in line
    assert "ip=-" not in line
    assert "test-key" not in line
    assert "X-API-Key" not in line
    assert "Authorization" not in line


def test_x_forwarded_for_uses_first_address(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app) as client:
        response = client.get(
            "/health",
            headers={
                "User-Agent": "Inkplate2-Test/1.0",
                "X-Forwarded-For": "203.0.113.10, 10.0.0.1",
            },
        )

    assert response.status_code == 200
    lines = _request_log_lines(caplog)
    assert lines
    line = lines[-1]
    assert "GET /health 200" in line
    assert "ip=203.0.113.10" in line
    assert "10.0.0.1" not in line
    assert "user_agent=Inkplate2-Test/1.0" in line


def test_missing_user_agent_logs_without_error(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app) as client:
        request = client.build_request("GET", "/health")
        del request.headers["user-agent"]
        response = client.send(request)

    assert response.status_code == 200
    lines = _request_log_lines(caplog)
    assert lines
    line = lines[-1]
    assert "GET /health 200" in line
    assert "user_agent=-" in line
    assert "ip=" in line


def _duration_ms(line: str) -> int:
    match = re.search(r"duration_ms=(\d+)", line)
    assert match is not None
    return int(match.group(1))


def test_health_log_includes_duration_ms(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app) as client:
        response = client.get("/health")

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert _duration_ms(line) >= 0
    assert "device_wake=" not in line
    assert "device_last_error=" not in line


def test_departures_success_logs_duration_ms(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with respx.mock(assert_all_mocked=False) as router:
        _mock_empty_upstream(router)
        with TestClient(app) as client:
            response = client.get("/api/v1/departures?limit=2")

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert "GET /api/v1/departures?limit=2 200" in line
    assert _duration_ms(line) >= 0
    assert "test-key" not in line


def test_device_wake_header_is_logged(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with respx.mock(assert_all_mocked=False) as router:
        _mock_empty_upstream(router)
        with TestClient(app) as client:
            response = client.get(
                "/api/v1/departures?limit=2",
                headers={"X-Device-Wake": "rssi=-68;wifi_ms=2100;boot=17"},
            )

    assert response.status_code == 200
    assert "departures" in response.json()
    line = _request_log_lines(caplog)[-1]
    assert "device_wake=rssi=-68;wifi_ms=2100;boot=17" in line
    assert "device_last_error=" not in line


def test_device_last_error_header_is_logged(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with respx.mock(assert_all_mocked=False) as router:
        _mock_empty_upstream(router)
        with TestClient(app) as client:
            response = client.get(
                "/api/v1/departures?limit=2",
                headers={
                    "X-Device-Last-Error": "k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3"
                },
            )

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert (
        "device_last_error=k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3" in line
    )


def test_both_device_headers_are_logged(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with respx.mock(assert_all_mocked=False) as router:
        _mock_empty_upstream(router)
        with TestClient(app) as client:
            response = client.get(
                "/api/v1/departures?limit=2",
                headers={
                    "User-Agent": "Inkplate2/1.0",
                    "X-Device-Wake": "rssi=-68;wifi_ms=2100;boot=17",
                    "X-Device-Last-Error": "k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3",
                },
            )

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert "device_wake=rssi=-68;wifi_ms=2100;boot=17" in line
    assert "device_last_error=k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3" in line
    assert "user_agent=Inkplate2/1.0" in line


def test_unknown_device_header_keys_are_ignored(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app) as client:
        response = client.get(
            "/health",
            headers={"X-Device-Wake": "rssi=-68;wifi_ms=2100;boot=17;foo=1"},
        )

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert "device_wake=rssi=-68;wifi_ms=2100;boot=17" in line
    assert "foo=1" not in line


def test_oversized_wake_header_is_rejected(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    oversized = "rssi=-68;wifi_ms=2100;boot=17;pad=" + ("a" * 40)
    assert len(oversized) >= 65
    with TestClient(app) as client:
        response = client.get("/health", headers={"X-Device-Wake": oversized})

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert "device_wake=rejected" in line
    assert oversized not in line
    assert "pad=" not in line


def test_oversized_last_error_header_is_rejected(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    oversized = "k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3;pad=" + ("b" * 60)
    assert len(oversized) >= 97
    with TestClient(app) as client:
        response = client.get(
            "/health", headers={"X-Device-Last-Error": oversized}
        )

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert "device_last_error=rejected" in line
    assert oversized not in line
    assert "pad=" not in line


def test_device_header_crlf_injection_is_rejected(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    injected = "k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3\ninjected=1"
    with TestClient(app) as client:
        try:
            response = client.get(
                "/health", headers={"X-Device-Last-Error": injected}
            )
        except Exception:
            # httpx refuses to send a raw newline; exercise the sanitizer directly.
            logged = main._device_header_log_value(
                injected, main.DEVICE_LAST_ERROR_HEADER_MAX, main._canonical_device_last_error
            )
            assert logged == "rejected"
            return

    line = _request_log_lines(caplog)[-1]
    assert "\n" not in line
    assert "device_last_error=rejected" in line
    assert "injected=1" not in line
    assert response.status_code == 200


def test_device_header_space_form_of_newline_is_rejected(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app) as client:
        response = client.get(
            "/health",
            headers={
                "X-Device-Last-Error": "k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=3 injected=1"
            },
        )

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert "device_last_error=rejected" in line
    assert "injected=1" not in line


def test_disallowed_device_header_bytes_are_rejected(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app) as client:
        response = client.get(
            "/health",
            headers={"X-Device-Wake": "rssi=-68 wifi_ms=1"},
        )

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert "device_wake=rejected" in line
    assert "rssi=-68 wifi_ms=1" not in line


def test_out_of_range_device_header_ints_are_rejected(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app) as client:
        wake = client.get(
            "/health",
            headers={"X-Device-Wake": "rssi=12;wifi_ms=2100;boot=17"},
        )
        last_error = client.get(
            "/health",
            headers={"X-Device-Last-Error": "k=http;c=-11;s=0;rssi=-71;wifi_ms=2300;n=0"},
        )

    assert wake.status_code == 200
    assert last_error.status_code == 200
    lines = _request_log_lines(caplog)
    assert "device_wake=rejected" in lines[-2]
    assert "rssi=12" not in lines[-2]
    assert "device_last_error=rejected" in lines[-1]
    assert "n=0" not in lines[-1]


def test_bad_last_error_kind_is_rejected(caplog) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    with TestClient(app) as client:
        response = client.get(
            "/health",
            headers={
                "X-Device-Last-Error": "k=ssid;c=0;s=0;rssi=0;wifi_ms=1;n=1"
            },
        )

    assert response.status_code == 200
    line = _request_log_lines(caplog)[-1]
    assert "device_last_error=rejected" in line
    assert "ssid" not in line


def test_slow_request_emits_warning(caplog, monkeypatch: pytest.MonkeyPatch) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    clock = {"now": 0.0}

    def fake_perf_counter() -> float:
        current = clock["now"]
        clock["now"] += 11.0
        return current

    monkeypatch.setattr(main.time, "perf_counter", fake_perf_counter)
    with respx.mock(assert_all_mocked=False) as router:
        _mock_empty_upstream(router)
        with TestClient(app) as client:
            response = client.get("/api/v1/departures?limit=2")

    assert response.status_code == 200
    messages = [record.getMessage() for record in caplog.records if record.name == LOGGER_NAME]
    info_lines = [line for line in messages if "duration_ms=" in line and "slow_request" not in line]
    warning_lines = [line for line in messages if line.startswith("slow_request ")]
    assert info_lines
    assert _duration_ms(info_lines[-1]) > 10000
    assert len(warning_lines) == 1
    assert "duration_ms=" in warning_lines[0]
    assert "path=/api/v1/departures?limit=2" in warning_lines[0]


def test_departures_deadline_returns_503(caplog, monkeypatch: pytest.MonkeyPatch) -> None:
    caplog.set_level(logging.INFO, logger=LOGGER_NAME)
    monkeypatch.setattr(
        main, "settings", replace(main.settings, departures_deadline_seconds=0.2)
    )

    async def slow_upstream(request: httpx.Request) -> httpx.Response:
        await asyncio.sleep(1.0)
        if request.url.path.endswith("/schedules"):
            return httpx.Response(200, json={"routes": []})
        return httpx.Response(
            200, json={"pagination": {"hasNextPage": False}, "trains": []}
        )

    with respx.mock(assert_all_mocked=False, assert_all_called=False) as router:
        router.get(f"{BASE_URL}/api/v1/schedules").mock(side_effect=slow_upstream)
        router.get(f"{BASE_URL}/api/v1/operations").mock(side_effect=slow_upstream)
        with TestClient(app) as client:
            response = client.get("/api/v1/departures?limit=2")

    assert response.status_code == 503
    assert response.json() == {"error": "upstream_unavailable"}
    line = _request_log_lines(caplog)[-1]
    duration_ms = _duration_ms(line)
    assert 150 <= duration_ms < 1000
    assert "GET /api/v1/departures?limit=2 503" in line
    assert "test-key" not in line
