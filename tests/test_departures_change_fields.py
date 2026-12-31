import os
import sqlite3
from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

os.environ["PLK_API_KEY"] = "test-key"
os.environ.setdefault("PLK_API_BASE_URL", "https://pdp-api.plk-sa.pl")

import httpx
import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app import main
from app.timetable import connect, ensure_tables

WARSAW = ZoneInfo("Europe/Warsaw")
BASE_URL = "https://pdp-api.plk-sa.pl"
FROM_ID = 79632
TO_ID = 80416
CHANGE_KEYS = ("perm_change_days", "temp_change_days", "temp_change_until")


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client():
    transport = ASGITransport(app=main.app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


def _freeze(monkeypatch: pytest.MonkeyPatch, when: datetime) -> None:
    monkeypatch.setattr("app.departures.now_warsaw", lambda: when)
    monkeypatch.setattr("app.timetable.now_warsaw", lambda: when)


def _schedule_route(train_number: str, departure_time: str, operating_date: str) -> dict:
    return {
        "scheduleId": 1,
        "orderId": 10,
        "carrierCode": "KML",
        "nationalNumber": train_number,
        "operatingDates": [operating_date],
        "stations": [
            {
                "stationId": FROM_ID,
                "orderNumber": 1,
                "departureTime": departure_time,
                "departureDay": 0,
                "departureTrainNumber": train_number,
                "departurePlatform": "1",
                "departureTrack": "2",
            },
            {
                "stationId": TO_ID,
                "orderNumber": 2,
                "arrivalTime": "18:00:00",
            },
        ],
    }


def _mock_plk(router: respx.MockRouter, operating_date: str) -> tuple[respx.Route, respx.Route]:
    def schedules_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "test-key"
        params = request.url.params
        assert params["fromStations"] == str(FROM_ID)
        assert params["toStations"] == str(TO_ID)
        assert params["fullRoute"] == "false"
        assert params["dictionaries"] == "false"
        assert params["dateFrom"] == operating_date
        tomorrow = (
            datetime.fromisoformat(operating_date) + timedelta(days=1)
        ).date().isoformat()
        assert params["dateTo"] == tomorrow
        return httpx.Response(
            200,
            json={"routes": [_schedule_route("43312", "17:10:00", operating_date)]},
        )

    def operations_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "test-key"
        params = request.url.params
        assert params["stations"] == str(FROM_ID)
        assert params["withPlanned"] == "true"
        assert params["pageSize"] == "1000"
        return httpx.Response(
            200,
            json={
                "pagination": {"hasNextPage": False, "page": 1},
                "trains": [
                    {
                        "scheduleId": 1,
                        "orderId": 10,
                        "operatingDate": operating_date,
                        "trainStatus": "S",
                        "stations": [
                            {
                                "stationId": FROM_ID,
                                "plannedDeparture": f"{operating_date}T17:10:00",
                                "actualDeparture": None,
                                "departureDelayMinutes": 0,
                                "isCancelled": False,
                            }
                        ],
                    }
                ],
            },
        )

    schedules_route = router.get(f"{BASE_URL}/api/v1/schedules").mock(
        side_effect=schedules_handler
    )
    operations_route = router.get(f"{BASE_URL}/api/v1/operations").mock(
        side_effect=operations_handler
    )
    return schedules_route, operations_route


def _assert_key_absent(response: httpx.Response) -> None:
    assert "test-key" not in response.text


def _assert_live_trains(body: dict) -> None:
    assert body["from"] == "Staniątki"
    assert body["to"] == "Kraków Główny"
    assert "generated_at" in body
    assert isinstance(body["departures"], list)
    assert len(body["departures"]) == 1
    assert body["departures"][0]["train_number"] == "43312"
    for key in CHANGE_KEYS:
        assert key in body
        assert not isinstance(body[key], dict)


def _assert_null_fields(body: dict) -> None:
    assert body["perm_change_days"] is None
    assert body["temp_change_days"] is None
    assert body["temp_change_until"] is None


def _assert_plk_calls(schedules_route: respx.Route, operations_route: respx.Route) -> None:
    assert schedules_route.call_count == 1
    assert operations_route.call_count == 1


def _seed_watch(
    db_path: str,
    *,
    last_success_at: int | None,
    rows: list[tuple] | None = None,
) -> None:
    connection = connect(db_path)
    ensure_tables(connection)
    connection.execute(
        "UPDATE timetable_watch_meta SET last_success_at = ? WHERE id = 1",
        (last_success_at,),
    )
    for row in rows or []:
        connection.execute(
            """
            INSERT INTO timetable_changes (
                kind, effective_date, valid_to, compared_with_date, significant,
                changed_count, added_count, removed_count, minor_count,
                details_json, signature, matches_official_correction,
                official_correction_date, first_seen_at, days_ahead_when_first_seen
            ) VALUES (?, ?, ?, NULL, ?, 1, 0, 0, 0, '{"trains":[]}', ?, 0, NULL, ?, 0)
            """,
            row,
        )
    connection.commit()
    connection.close()


def _change_row(
    kind: str,
    effective_date: str,
    valid_to: str | None,
    significant: int,
    signature: str,
    first_seen_at: int,
) -> tuple:
    return (kind, effective_date, valid_to, significant, signature, first_seen_at)


async def _get_departures(
    client: AsyncClient, when: datetime
) -> tuple[httpx.Response, respx.Route, respx.Route]:
    today = when.date().isoformat()
    with respx.mock(assert_all_mocked=False) as router:
        schedules_route, operations_route = _mock_plk(router, today)
        response = await client.get("/api/v1/departures?limit=2")
    return response, schedules_route, operations_route


@pytest.mark.anyio
async def test_fresh_watch_with_no_changes_returns_null_fields(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    _seed_watch(plk_log_db, last_success_at=int(now.timestamp()))

    response, schedules_route, operations_route = await _get_departures(client, now)
    assert response.status_code == 200
    body = response.json()
    _assert_key_absent(response)
    _assert_live_trains(body)
    _assert_null_fields(body)
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_persistent_73_days_and_temporary_10_days(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[
            _change_row("persistent", "2027-03-14", None, 1, "march", epoch),
            _change_row("temporary", "2027-01-10", "2027-01-16", 1, "jan", epoch),
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    assert response.status_code == 200
    body = response.json()
    _assert_key_absent(response)
    _assert_live_trains(body)
    assert body["perm_change_days"] == 73
    assert body["temp_change_days"] == 10
    assert body["temp_change_until"] is None
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_temporary_active_until_6_02(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2027, 1, 20, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[
            _change_row("persistent", "2027-03-14", None, 1, "march", epoch),
            _change_row("temporary", "2027-01-10", "2027-02-06", 1, "jan", epoch),
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    _assert_live_trains(body)
    assert body["perm_change_days"] == 53
    assert body["temp_change_days"] is None
    assert body["temp_change_until"] == "6.02"
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_day_zero_persistent_counts_even_if_first_seen_today(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2027, 3, 14, 7, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[_change_row("persistent", "2027-03-14", None, 1, "march", epoch)],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    _assert_live_trains(body)
    assert body["perm_change_days"] == 0
    assert body["temp_change_days"] is None
    assert body["temp_change_until"] is None
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_day_zero_temporary_start_is_active(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2027, 1, 10, 7, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[
            _change_row("persistent", "2027-03-14", None, 1, "march", epoch),
            _change_row("temporary", "2027-01-10", "2027-02-06", 1, "jan", epoch),
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    assert body["perm_change_days"] == 63
    assert body["temp_change_days"] is None
    assert body["temp_change_until"] == "6.02"
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_last_active_day_still_shows_until(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2027, 2, 6, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[_change_row("temporary", "2027-01-10", "2027-02-06", 1, "jan", epoch)],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    assert body["temp_change_until"] == "6.02"
    assert body["temp_change_days"] is None
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_day_after_valid_to_clears_temporary_fields(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2027, 2, 7, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[_change_row("temporary", "2027-01-10", "2027-02-06", 1, "jan", epoch)],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    assert body["temp_change_days"] is None
    assert body["temp_change_until"] is None
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_two_active_temporary_rows_pick_latest_valid_to(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2027, 1, 12, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[
            _change_row("temporary", "2027-01-10", "2027-01-16", 1, "short", epoch),
            _change_row("temporary", "2027-01-10", "2027-02-06", 1, "long", epoch),
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    assert body["temp_change_until"] == "6.02"
    assert body["temp_change_days"] is None
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_minor_rows_are_ignored(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[
            _change_row("persistent", "2027-01-05", None, 0, "minor-perm", epoch),
            _change_row("temporary", "2027-01-02", "2027-01-04", 0, "minor-temp", epoch),
            _change_row("persistent", "2027-03-14", None, 1, "march", epoch),
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    assert body["perm_change_days"] == 73
    assert body["temp_change_days"] is None
    assert body["temp_change_until"] is None
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_revision_rows_are_ignored(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[_change_row("revision", "2027-01-01", "2027-01-01", 1, "rev", epoch)],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    _assert_null_fields(body)
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_next_annual_timetable_counts_as_persistent(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[
            _change_row(
                "next_annual_timetable_published",
                "2027-12-12",
                None,
                1,
                "annual",
                epoch,
            )
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    assert body["perm_change_days"] == 346
    assert body["temp_change_days"] is None
    assert body["temp_change_until"] is None
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_past_persistent_row_is_ignored(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[
            _change_row("persistent", "2026-12-30", None, 1, "past", epoch),
            _change_row("persistent", "2027-03-14", None, 1, "march", epoch),
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    assert body["perm_change_days"] == 73
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_missing_timetable_tables_return_nulls_without_creating_them(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)

    response, schedules_route, operations_route = await _get_departures(client, now)
    assert response.status_code == 200
    body = response.json()
    _assert_live_trains(body)
    _assert_null_fields(body)
    _assert_plk_calls(schedules_route, operations_route)

    connection = sqlite3.connect(plk_log_db)
    names = {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table'"
        )
    }
    connection.close()
    assert "plk_logs" in names
    assert "timetable_changes" not in names
    assert "timetable_watch_meta" not in names


@pytest.mark.anyio
async def test_watch_never_succeeded_returns_nulls(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    _seed_watch(
        plk_log_db,
        last_success_at=None,
        rows=[
            _change_row(
                "persistent",
                "2027-03-14",
                None,
                1,
                "march",
                int(now.timestamp()),
            )
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    _assert_live_trains(body)
    _assert_null_fields(body)
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_stale_watch_returns_nulls_while_timetable_endpoint_stays_503(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    stale_epoch = int((now - timedelta(hours=49)).timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=stale_epoch,
        rows=[
            _change_row("persistent", "2027-03-14", None, 1, "march", stale_epoch),
            _change_row("temporary", "2027-01-10", "2027-01-16", 1, "jan", stale_epoch),
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    _assert_live_trains(body)
    _assert_null_fields(body)
    _assert_plk_calls(schedules_route, operations_route)

    listing = await client.get("/api/v1/timetable-changes")
    assert listing.status_code == 503
    assert listing.json() == {"error": "timetable_watch_stale"}


@pytest.mark.anyio
async def test_unreadable_countdown_db_returns_nulls_and_live_trains(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[_change_row("persistent", "2027-03-14", None, 1, "march", epoch)],
    )

    def boom(*_args, **_kwargs):
        raise sqlite3.Error("countdown db unreadable")

    monkeypatch.setattr("app.timetable.sqlite3.connect", boom)

    response, schedules_route, operations_route = await _get_departures(client, now)
    assert response.status_code == 200
    body = response.json()
    _assert_live_trains(body)
    _assert_null_fields(body)
    _assert_plk_calls(schedules_route, operations_route)


@pytest.mark.anyio
async def test_upstream_failure_body_has_no_countdown_fields(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 31, 8, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)

    with respx.mock(assert_all_mocked=False) as router:
        router.get(f"{BASE_URL}/api/v1/schedules").mock(
            side_effect=httpx.TimeoutException("timeout")
        )
        router.get(f"{BASE_URL}/api/v1/operations").mock(
            return_value=httpx.Response(200, json={"trains": []})
        )
        response = await client.get("/api/v1/departures?limit=2")

    assert response.status_code == 503
    assert response.json() == {"error": "upstream_unavailable"}
    for key in CHANGE_KEYS:
        assert key not in response.json()
    _assert_key_absent(response)


@pytest.mark.anyio
async def test_malformed_temporary_valid_to_on_start_day_falls_back_to_zero(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2027, 1, 10, 7, 0, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    epoch = int(now.timestamp())
    _seed_watch(
        plk_log_db,
        last_success_at=epoch,
        rows=[
            _change_row("persistent", "2027-03-14", None, 1, "march", epoch),
            _change_row("temporary", "2027-01-10", None, 1, "jan", epoch),
        ],
    )

    response, schedules_route, operations_route = await _get_departures(client, now)
    body = response.json()
    assert response.status_code == 200
    assert body["perm_change_days"] == 63
    assert body["temp_change_days"] == 0
    assert body["temp_change_until"] is None
    _assert_plk_calls(schedules_route, operations_route)
