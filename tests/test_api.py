import os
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
from app.config import settings

WARSAW = ZoneInfo("Europe/Warsaw")
BASE_URL = "https://pdp-api.plk-sa.pl"
FROM_ID = 79632
TO_ID = 80416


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


def _schedule_route(
    *,
    schedule_id: int,
    order_id: int,
    train_number: str,
    departure_time: str,
    operating_dates: list[str],
    carrier: str = "KMŁ",
    from_order: int = 1,
    to_order: int = 2,
    include_to: bool = True,
    platform: str | None = "1",
    track: str | None = "2",
    departure_day: int = 0,
    national_number: str | None = None,
) -> dict:
    stations = [
        {
            "stationId": FROM_ID,
            "orderNumber": from_order,
            "departureTime": departure_time,
            "departureDay": departure_day,
            "departureTrainNumber": train_number,
            "departurePlatform": platform,
            "departureTrack": track,
        }
    ]
    if include_to:
        stations.append(
            {
                "stationId": TO_ID,
                "orderNumber": to_order,
                "arrivalTime": "18:00:00",
            }
        )
    return {
        "scheduleId": schedule_id,
        "orderId": order_id,
        "carrierCode": carrier,
        "nationalNumber": national_number or train_number,
        "operatingDates": operating_dates,
        "stations": stations,
    }


def _operation(
    *,
    schedule_id: int,
    order_id: int,
    operating_date: str,
    planned: str | None = None,
    actual: str | None = None,
    delay: int | None = None,
    status: str = "S",
    cancelled: bool = False,
) -> dict:
    stop = {
        "stationId": FROM_ID,
        "plannedDeparture": planned,
        "actualDeparture": actual,
        "departureDelayMinutes": delay,
        "isCancelled": cancelled,
        "isConfirmed": False,
    }
    return {
        "scheduleId": schedule_id,
        "orderId": order_id,
        "trainOrderId": order_id,
        "operatingDate": operating_date,
        "trainStatus": status,
        "stations": [stop],
    }


def _mock_plk(
    router: respx.MockRouter,
    *,
    routes: list[dict],
    operations_pages: list[list[dict]] | None = None,
    operations: list[dict] | None = None,
) -> tuple[respx.Route, respx.Route]:
    if operations_pages is None:
        operations_pages = [operations or []]

    def schedules_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "test-key"
        params = request.url.params
        assert params["fromStations"] == str(FROM_ID)
        assert params["toStations"] == str(TO_ID)
        assert params["fullRoute"] == "false"
        assert params["dictionaries"] == "false"
        assert "from" not in params
        assert "to" not in params
        assert "stations" not in params
        return httpx.Response(200, json={"routes": routes})

    def operations_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-Key"] == "test-key"
        params = request.url.params
        assert params["stations"] == str(FROM_ID)
        assert params["withPlanned"] == "true"
        assert params["pageSize"] == "1000"
        assert "since" not in params
        page = int(params["page"])
        trains = operations_pages[page - 1] if page <= len(operations_pages) else []
        has_next = page < len(operations_pages)
        return httpx.Response(
            200,
            json={
                "pagination": {"hasNextPage": has_next, "page": page},
                "trains": trains,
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


@pytest.mark.anyio
async def test_health_ok_without_api_key(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "settings", replace(settings, plk_api_key=""))
    response = await client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    _assert_key_absent(response)


@pytest.mark.anyio
async def test_happy_path_departures(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 27, 16, 52, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    today = "2026-12-27"

    routes = [
        _schedule_route(
            schedule_id=1,
            order_id=10,
            train_number="43312",
            departure_time="17:10:00",
            operating_dates=[today],
        ),
        _schedule_route(
            schedule_id=1,
            order_id=11,
            train_number="43314",
            departure_time="17:00:00",
            operating_dates=[today],
        ),
        _schedule_route(
            schedule_id=1,
            order_id=12,
            train_number="43300",
            departure_time="16:40:00",
            operating_dates=[today],
        ),
        _schedule_route(
            schedule_id=1,
            order_id=13,
            train_number="43308",
            departure_time="16:45:00",
            operating_dates=[today],
        ),
        _schedule_route(
            schedule_id=1,
            order_id=14,
            train_number="43320",
            departure_time="17:30:00",
            operating_dates=[today],
        ),
        _schedule_route(
            schedule_id=1,
            order_id=15,
            train_number="43322",
            departure_time="17:40:00",
            operating_dates=[today],
        ),
        _schedule_route(
            schedule_id=1,
            order_id=16,
            train_number="43999",
            departure_time="17:05:00",
            operating_dates=[today],
            include_to=False,
        ),
        _schedule_route(
            schedule_id=1,
            order_id=17,
            train_number="43888",
            departure_time="17:08:00",
            operating_dates=[today],
            from_order=5,
            to_order=2,
        ),
    ]
    page_one = [
        _operation(
            schedule_id=1,
            order_id=11,
            operating_date=today,
            planned="2026-12-27T17:00:00",
            delay=5,
        ),
        _operation(
            schedule_id=1,
            order_id=13,
            operating_date=today,
            planned="2026-12-27T16:45:00",
            delay=20,
        ),
    ]
    page_two = [
        _operation(
            schedule_id=1,
            order_id=10,
            operating_date=today,
            planned="2026-12-27T17:10:00",
            delay=0,
        ),
    ]

    with respx.mock(assert_all_mocked=False) as router:
        schedules_route, operations_route = _mock_plk(
            router, routes=routes, operations_pages=[page_one, page_two]
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 200
    body = response.json()
    _assert_key_absent(response)

    assert body["from"] == "Staniątki"
    assert body["to"] == "Kraków Główny"
    assert body["generated_at"] == "2026-12-27T16:52:00+01:00"

    departures = body["departures"]
    assert len(departures) == 3
    numbers = [item["train_number"] for item in departures]
    assert numbers == ["43308", "43314", "43312"]
    assert "43300" not in numbers
    assert "43999" not in numbers
    assert "43888" not in numbers

    delayed_but_upcoming = departures[0]
    assert delayed_but_upcoming["scheduled"] == "16:45"
    assert delayed_but_upcoming["estimated"] == "17:05"
    assert delayed_but_upcoming["delay_min"] == 20
    assert delayed_but_upcoming["departure_at"] == "2026-12-27T17:05:00+01:00"
    assert delayed_but_upcoming["in_minutes"] == 13
    assert delayed_but_upcoming["cancelled"] is False
    assert delayed_but_upcoming["platform"] == "1"
    assert delayed_but_upcoming["track"] == "2"
    assert delayed_but_upcoming["carrier"] == "KMŁ"

    delayed = departures[1]
    assert delayed["scheduled"] == "17:00"
    assert delayed["estimated"] == "17:05"
    assert delayed["delay_min"] == 5
    assert delayed["departure_at"] == "2026-12-27T17:05:00+01:00"

    on_time = departures[2]
    assert on_time["scheduled"] == "17:10"
    assert on_time["estimated"] == "17:10"
    assert on_time["delay_min"] == 0
    assert on_time["in_minutes"] == 18

    assert schedules_route.called
    assert operations_route.call_count == 2
    request = schedules_route.calls[0].request
    assert request.url.params["dateFrom"] == today
    assert request.url.params["dateTo"] == "2026-12-28"
    assert request.headers["X-API-Key"] == "test-key"


@pytest.mark.anyio
async def test_cancelled_train_is_returned(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 27, 16, 52, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    today = "2026-12-27"
    with respx.mock(assert_all_mocked=False) as router:
        _mock_plk(
            router,
            routes=[
                _schedule_route(
                    schedule_id=2,
                    order_id=20,
                    train_number="43001",
                    departure_time="17:20:00",
                    operating_dates=[today],
                )
            ],
            operations=[
                _operation(
                    schedule_id=2,
                    order_id=20,
                    operating_date=today,
                    planned="2026-12-27T17:20:00",
                    delay=0,
                    status="X",
                    cancelled=True,
                )
            ],
        )
        response = await client.get("/api/v1/departures?limit=3")

    assert response.status_code == 200
    body = response.json()
    assert len(body["departures"]) == 1
    assert body["departures"][0]["train_number"] == "43001"
    assert body["departures"][0]["cancelled"] is True
    _assert_key_absent(response)


@pytest.mark.anyio
async def test_late_night_rollover(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 27, 23, 30, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    with respx.mock(assert_all_mocked=False) as router:
        schedules_route, _ = _mock_plk(
            router,
            routes=[
                _schedule_route(
                    schedule_id=3,
                    order_id=30,
                    train_number="43100",
                    departure_time="22:50:00",
                    operating_dates=["2026-12-27"],
                ),
                _schedule_route(
                    schedule_id=3,
                    order_id=31,
                    train_number="43110",
                    departure_time="05:10:00",
                    operating_dates=["2026-12-28"],
                ),
            ],
            operations=[],
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 200
    body = response.json()
    request = schedules_route.calls[0].request
    assert request.url.params["dateFrom"] == "2026-12-27"
    assert request.url.params["dateTo"] == "2026-12-28"

    assert len(body["departures"]) == 1
    first = body["departures"][0]
    assert first["train_number"] == "43110"
    assert first["departure_at"] == "2026-12-28T05:10:00+01:00"
    assert first["scheduled"] == "05:10"
    assert first["in_minutes"] > 30
    assert first["in_minutes"] == 340
    _assert_key_absent(response)


@pytest.mark.anyio
async def test_empty_list_when_only_past_or_reverse(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 27, 16, 52, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    today = "2026-12-27"
    with respx.mock(assert_all_mocked=False) as router:
        _mock_plk(
            router,
            routes=[
                _schedule_route(
                    schedule_id=4,
                    order_id=40,
                    train_number="43040",
                    departure_time="16:10:00",
                    operating_dates=[today],
                ),
                _schedule_route(
                    schedule_id=4,
                    order_id=41,
                    train_number="43041",
                    departure_time="17:10:00",
                    operating_dates=[today],
                    from_order=8,
                    to_order=3,
                ),
            ],
            operations=[],
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 200
    assert response.json()["departures"] == []
    _assert_key_absent(response)


@pytest.mark.anyio
async def test_limit_validation(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    now = datetime(2026, 12, 27, 16, 52, tzinfo=WARSAW)
    _freeze(monkeypatch, now)
    today = "2026-12-27"
    routes = [
        _schedule_route(
            schedule_id=5,
            order_id=50 + index,
            train_number=f"4315{index}",
            departure_time=f"17:{10 + index:02d}:00",
            operating_dates=[today],
        )
        for index in range(4)
    ]
    with respx.mock(assert_all_mocked=False) as router:
        _mock_plk(router, routes=routes, operations=[])
        assert (await client.get("/api/v1/departures?limit=0")).status_code == 422
        assert (await client.get("/api/v1/departures?limit=11")).status_code == 422

        one = await client.get("/api/v1/departures?limit=1")
        default = await client.get("/api/v1/departures")

    assert one.status_code == 200
    assert len(one.json()["departures"]) == 1
    assert default.status_code == 200
    assert len(default.json()["departures"]) == 3
    _assert_key_absent(one)
    _assert_key_absent(default)


@pytest.mark.anyio
async def test_schedules_timeout(client: AsyncClient) -> None:
    def raise_timeout(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("timed out", request=request)

    with respx.mock(assert_all_mocked=False) as router:
        router.get(f"{BASE_URL}/api/v1/schedules").mock(side_effect=raise_timeout)
        router.get(f"{BASE_URL}/api/v1/operations").mock(
            return_value=httpx.Response(
                200, json={"pagination": {"hasNextPage": False}, "trains": []}
            )
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 503
    assert response.json() == {"error": "upstream_unavailable"}
    _assert_key_absent(response)


@pytest.mark.anyio
async def test_operations_http_500(client: AsyncClient) -> None:
    with respx.mock(assert_all_mocked=False) as router:
        router.get(f"{BASE_URL}/api/v1/schedules").mock(
            return_value=httpx.Response(200, json={"routes": []})
        )
        router.get(f"{BASE_URL}/api/v1/operations").mock(
            return_value=httpx.Response(500, json={"title": "error"})
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 503
    assert response.json() == {"error": "upstream_unavailable"}
    _assert_key_absent(response)


@pytest.mark.anyio
async def test_connection_error(client: AsyncClient) -> None:
    def raise_connect(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("connection failed", request=request)

    with respx.mock(assert_all_mocked=False) as router:
        router.get(f"{BASE_URL}/api/v1/schedules").mock(side_effect=raise_connect)
        router.get(f"{BASE_URL}/api/v1/operations").mock(
            return_value=httpx.Response(
                200, json={"pagination": {"hasNextPage": False}, "trains": []}
            )
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 503
    assert response.json() == {"error": "upstream_unavailable"}
    _assert_key_absent(response)


@pytest.mark.anyio
async def test_invalid_json(client: AsyncClient) -> None:
    with respx.mock(assert_all_mocked=False) as router:
        router.get(f"{BASE_URL}/api/v1/schedules").mock(
            return_value=httpx.Response(200, content=b"not-json")
        )
        router.get(f"{BASE_URL}/api/v1/operations").mock(
            return_value=httpx.Response(
                200, json={"pagination": {"hasNextPage": False}, "trains": []}
            )
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 503
    assert response.json() == {"error": "upstream_unavailable"}
    _assert_key_absent(response)


@pytest.mark.anyio
async def test_missing_api_key_does_not_call_upstream(
    client: AsyncClient, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "settings", replace(settings, plk_api_key=""))
    with respx.mock(assert_all_mocked=False, assert_all_called=False) as router:
        schedules = router.get(f"{BASE_URL}/api/v1/schedules").mock(
            return_value=httpx.Response(200, json={"routes": []})
        )
        operations = router.get(f"{BASE_URL}/api/v1/operations").mock(
            return_value=httpx.Response(
                200, json={"pagination": {"hasNextPage": False}, "trains": []}
            )
        )
        response = await client.get("/api/v1/departures")

    assert response.status_code == 503
    assert response.json() == {"error": "missing_api_key"}
    assert schedules.call_count == 0
    assert operations.call_count == 0
    _assert_key_absent(response)
