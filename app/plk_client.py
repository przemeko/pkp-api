import asyncio

import httpx

from app.config import Settings
from app.rate_limits import record_upstream_rate_limits


class UpstreamError(Exception):
    """PKP PLK request failed or returned an unusable payload."""


def _require_object(payload: object) -> dict:
    if not isinstance(payload, dict):
        raise UpstreamError("upstream payload is not an object")
    return payload


def _list_field(payload: dict, key: str) -> list:
    if key not in payload:
        raise UpstreamError(f"upstream payload missing {key}")
    value = payload[key]
    if value is None:
        return []
    if not isinstance(value, list):
        raise UpstreamError(f"upstream field {key} is not a list")
    return value


async def _get_json(
    client: httpx.AsyncClient,
    settings: Settings,
    endpoint: str,
    path: str,
    params: dict,
) -> dict:
    try:
        response = await client.get(path, params=params)
    except httpx.RequestError as exc:
        # Timeouts and connection errors produce no HTTP response, so there
        # are no rate-limit headers to store. Skip the telemetry row.
        raise UpstreamError("upstream request failed") from exc

    record_upstream_rate_limits(
        settings.rate_limit_db_path,
        endpoint,
        response.status_code,
        response.headers,
    )

    if response.status_code < 200 or response.status_code > 299:
        raise UpstreamError("upstream returned a non-success status")

    try:
        payload = response.json()
    except ValueError as exc:
        raise UpstreamError("upstream returned invalid JSON") from exc

    return _require_object(payload)


async def fetch_schedules(
    client: httpx.AsyncClient,
    settings: Settings,
    date_from: str,
    date_to: str,
) -> list:
    payload = await _get_json(
        client,
        settings,
        "schedules",
        "/api/v1/schedules",
        {
            "fromStations": str(settings.from_station_id),
            "toStations": str(settings.to_station_id),
            "dateFrom": date_from,
            "dateTo": date_to,
            "fullRoute": "false",
            "dictionaries": "false",
        },
    )
    return _list_field(payload, "routes")


async def fetch_operations(client: httpx.AsyncClient, settings: Settings) -> list:
    trains: list = []
    page = 1
    while True:
        if page > 10:
            raise UpstreamError("operations pagination exceeded page cap")

        payload = await _get_json(
            client,
            settings,
            "operations",
            "/api/v1/operations",
            {
                "stations": str(settings.from_station_id),
                "withPlanned": "true",
                "pageSize": "1000",
                "page": str(page),
            },
        )
        trains.extend(_list_field(payload, "trains"))

        pagination = payload.get("pagination")
        has_next = isinstance(pagination, dict) and pagination.get("hasNextPage") is True
        if not has_next:
            return trains
        if page == 10:
            raise UpstreamError("operations pagination exceeded page cap")
        page += 1


async def fetch_upstream(
    settings: Settings,
    date_from: str,
    date_to: str,
) -> tuple[list, list]:
    timeout = httpx.Timeout(settings.plk_timeout_seconds)
    headers = {"X-API-Key": settings.plk_api_key}
    async with httpx.AsyncClient(
        base_url=settings.plk_api_base_url,
        headers=headers,
        timeout=timeout,
    ) as client:
        try:
            schedules, operations = await asyncio.gather(
                fetch_schedules(client, settings, date_from, date_to),
                fetch_operations(client, settings),
            )
        except UpstreamError:
            raise
        except Exception as exc:
            raise UpstreamError("upstream request failed") from exc
    return schedules, operations
