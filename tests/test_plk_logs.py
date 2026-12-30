import logging
import os
import sqlite3
from dataclasses import replace
from datetime import datetime
from zoneinfo import ZoneInfo

os.environ["PLK_API_KEY"] = "test-key"
os.environ.setdefault("PLK_API_BASE_URL", "https://pdp-api.plk-sa.pl")

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app import main

WARSAW = ZoneInfo("Europe/Warsaw")
BASE_URL = "https://pdp-api.plk-sa.pl"
LOGGER_NAME = "pkp_api"

RATE_LIMIT_HEADERS = {
    "X-RateLimit-Hourly-Limit": "100",
    "X-RateLimit-Hourly-Remaining": "89",
    "X-RateLimit-Daily-Limit": "1000",
    "X-RateLimit-Daily-Remaining": "907",
}


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client():
    transport = ASGITransport(app=main.app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


def _empty_upstream(
    router: respx.MockRouter,
    *,
    headers: dict[str, str] | None = None,
    schedules_status: int = 200,
    operations_status: int = 200,
) -> None:
    response_headers = headers or {}
    router.get(f"{BASE_URL}/api/v1/schedules").mock(
        return_value=httpx.Response(
            schedules_status,
            json={"routes": []},
            headers=response_headers,
        )
    )
    router.get(f"{BASE_URL}/api/v1/operations").mock(
        return_value=httpx.Response(
            operations_status,
            json={"pagination": {"hasNextPage": False}, "trains": []},
            headers=response_headers,
        )
    )


def _rows(db_path: str) -> list[sqlite3.Row]:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        return list(
            connection.execute(
                """
                SELECT
                    requested_at,
                    endpoint,
                    http_status,
                    hourly_limit,
                    hourly_remaining,
                    daily_limit,
                    daily_remaining,
                    user_agent
                FROM plk_logs
                ORDER BY id
                """
            )
        )
    finally:
        connection.close()


@pytest.mark.anyio
async def test_departures_records_plk_log_headers(
    client: AsyncClient, plk_log_db: str
) -> None:
    with respx.mock(assert_all_mocked=False) as router:
        _empty_upstream(router, headers=RATE_LIMIT_HEADERS)
        response = await client.get("/api/v1/departures")

    assert response.status_code == 200
    assert "test-key" not in response.text

    rows = _rows(plk_log_db)
    assert len(rows) == 2
    endpoints = {row["endpoint"] for row in rows}
    assert endpoints == {"schedules", "operations"}

    for row in rows:
        requested_at = datetime.fromisoformat(row["requested_at"])
        assert requested_at.tzinfo is not None
        assert requested_at.utcoffset() == requested_at.astimezone(WARSAW).utcoffset()
        assert row["http_status"] == 200
        assert row["hourly_limit"] == 100
        assert row["hourly_remaining"] == 89
        assert row["daily_limit"] == 1000
        assert row["daily_remaining"] == 907


@pytest.mark.anyio
async def test_incoming_user_agent_is_stored_on_both_rows(
    client: AsyncClient, plk_log_db: str
) -> None:
    with respx.mock(assert_all_mocked=False) as router:
        _empty_upstream(router, headers=RATE_LIMIT_HEADERS)
        response = await client.get(
            "/api/v1/departures",
            headers={"User-Agent": "Inkplate2/1.0"},
        )

    assert response.status_code == 200
    rows = _rows(plk_log_db)
    assert len(rows) == 2
    assert {row["user_agent"] for row in rows} == {"Inkplate2/1.0"}


@pytest.mark.anyio
async def test_missing_user_agent_stores_null(
    client: AsyncClient, plk_log_db: str
) -> None:
    with respx.mock(assert_all_mocked=False) as router:
        _empty_upstream(router, headers=RATE_LIMIT_HEADERS)
        request = client.build_request("GET", "/api/v1/departures")
        del request.headers["user-agent"]
        response = await client.send(request)

    assert response.status_code == 200
    rows = _rows(plk_log_db)
    assert len(rows) == 2
    for row in rows:
        assert row["user_agent"] is None


@pytest.mark.anyio
async def test_missing_or_garbage_headers_store_nulls(
    client: AsyncClient, plk_log_db: str
) -> None:
    with respx.mock(assert_all_mocked=False) as router:
        router.get(f"{BASE_URL}/api/v1/schedules").mock(
            return_value=httpx.Response(200, json={"routes": []})
        )
        router.get(f"{BASE_URL}/api/v1/operations").mock(
            return_value=httpx.Response(
                200,
                json={"pagination": {"hasNextPage": False}, "trains": []},
                headers={
                    "X-RateLimit-Hourly-Limit": "nope",
                    "X-RateLimit-Hourly-Remaining": "89.5",
                    "X-RateLimit-Daily-Limit": "",
                    "X-RateLimit-Daily-Remaining": "abc",
                },
            )
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 200
    rows = _rows(plk_log_db)
    assert len(rows) == 2
    for row in rows:
        assert row["hourly_limit"] is None
        assert row["hourly_remaining"] is None
        assert row["daily_limit"] is None
        assert row["daily_remaining"] is None


@pytest.mark.anyio
async def test_upstream_429_records_row_and_returns_503(
    client: AsyncClient, plk_log_db: str
) -> None:
    with respx.mock(assert_all_mocked=False) as router:
        _empty_upstream(
            router,
            headers={
                "X-RateLimit-Hourly-Limit": "100",
                "X-RateLimit-Hourly-Remaining": "0",
                "X-RateLimit-Daily-Limit": "1000",
                "X-RateLimit-Daily-Remaining": "12",
            },
            schedules_status=429,
            operations_status=429,
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 503
    assert response.json() == {"error": "upstream_unavailable"}
    assert "test-key" not in response.text

    rows = _rows(plk_log_db)
    assert len(rows) == 2
    for row in rows:
        assert row["http_status"] == 429
        assert row["hourly_limit"] == 100
        assert row["hourly_remaining"] == 0
        assert row["daily_limit"] == 1000
        assert row["daily_remaining"] == 12


@pytest.mark.anyio
async def test_unwritable_db_path_still_returns_200(
    client: AsyncClient,
    tmp_path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    blocker = tmp_path / "not-a-directory"
    blocker.write_text("blocked")
    db_path = str(blocker / "plk_logs.db")
    monkeypatch.setattr(
        main, "settings", replace(main.settings, plk_log_db_path=db_path)
    )

    caplog.set_level(logging.WARNING, logger=LOGGER_NAME)
    with respx.mock(assert_all_mocked=False) as router:
        _empty_upstream(router, headers=RATE_LIMIT_HEADERS)
        response = await client.get("/api/v1/departures")

    assert response.status_code == 200
    assert response.json()["departures"] == []
    assert "test-key" not in response.text
    warnings = [
        record.getMessage()
        for record in caplog.records
        if record.name == LOGGER_NAME and record.levelno >= logging.WARNING
    ]
    assert warnings
    assert any("failed to record PLK log" in message for message in warnings)
    assert all("test-key" not in message for message in warnings)
    assert all("X-API-Key" not in message for message in warnings)
