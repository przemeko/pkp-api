import logging
import os

os.environ["PLK_API_KEY"] = "test-key"
os.environ.setdefault("PLK_API_BASE_URL", "https://pdp-api.plk-sa.pl")

import httpx
import respx
from fastapi.testclient import TestClient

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
