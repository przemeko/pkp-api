import asyncio
import json
import logging
import time
from datetime import timedelta

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from app import departures as departures_logic
from app import timetable
from app.config import settings
from app.plk_client import UpstreamError, fetch_upstream

logger = logging.getLogger("pkp_api")

DEVICE_WAKE_HEADER_MAX = 64
DEVICE_LAST_ERROR_HEADER_MAX = 96
SLOW_REQUEST_MS = 10000
_DEVICE_HEADER_ALLOWED = frozenset(
    "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789=;._+-"
)
_LAST_ERROR_KINDS = frozenset({"wifi", "http", "json", "api"})


def _configure_logging() -> None:
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return
    handler = logging.StreamHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)


def _sanitize_log_value(value: str) -> str:
    return value.replace("\r", " ").replace("\n", " ")


def _client_ip(request: Request) -> str:
    forwarded_for = _sanitize_log_value(request.headers.get("x-forwarded-for", "")).strip()
    if forwarded_for:
        first_hop = forwarded_for.split(",")[0].strip()
        if first_hop:
            return first_hop
    if request.client is not None and request.client.host:
        return request.client.host
    return "-"


def incoming_user_agent(request: Request) -> str | None:
    raw = request.headers.get("user-agent")
    if raw is None:
        return None
    cleaned = _sanitize_log_value(raw).strip()
    return cleaned or None


def _user_agent(request: Request) -> str:
    return incoming_user_agent(request) or "-"


def _parse_int(value: str) -> int | None:
    if value == "" or value == "-":
        return None
    digits = value[1:] if value[0] == "-" else value
    if digits == "" or not digits.isdigit():
        return None
    return int(value)


def _parse_device_pairs(value: str) -> dict[str, str] | None:
    parsed: dict[str, str] = {}
    for pair in value.split(";"):
        if "=" not in pair:
            return None
        key, _, item = pair.partition("=")
        if key == "":
            return None
        parsed[key] = item
    return parsed


def _bounded_int(parsed: dict[str, str], key: str, low: int, high: int) -> int | None:
    if key not in parsed:
        return None
    number = _parse_int(parsed[key])
    if number is None or number < low or number > high:
        return None
    return number


def _canonical_device_wake(value: str) -> str | None:
    parsed = _parse_device_pairs(value)
    if parsed is None:
        return None
    rssi = _bounded_int(parsed, "rssi", -120, 0)
    wifi_ms = _bounded_int(parsed, "wifi_ms", 0, 60000)
    boot = _bounded_int(parsed, "boot", 0, 65535)
    if rssi is None or wifi_ms is None or boot is None:
        return None
    return f"rssi={rssi};wifi_ms={wifi_ms};boot={boot}"


def _canonical_device_last_error(value: str) -> str | None:
    parsed = _parse_device_pairs(value)
    if parsed is None:
        return None
    kind = parsed.get("k")
    if kind not in _LAST_ERROR_KINDS:
        return None
    code = _bounded_int(parsed, "c", -99, 599)
    status = _bounded_int(parsed, "s", 0, 599)
    rssi = _bounded_int(parsed, "rssi", -120, 0)
    wifi_ms = _bounded_int(parsed, "wifi_ms", 0, 60000)
    count = _bounded_int(parsed, "n", 1, 65535)
    if None in (code, status, rssi, wifi_ms, count):
        return None
    return (
        f"k={kind};c={code};s={status};rssi={rssi};wifi_ms={wifi_ms};n={count}"
    )


def _device_header_log_value(raw: str | None, max_bytes: int, canonical) -> str | None:
    if raw is None:
        return None
    had_line_break = "\r" in raw or "\n" in raw
    cleaned = _sanitize_log_value(raw)
    if had_line_break:
        return "rejected"
    cleaned = cleaned.strip()
    if cleaned == "":
        return "rejected"
    if len(cleaned.encode("utf-8")) > max_bytes:
        return "rejected"
    if any(char not in _DEVICE_HEADER_ALLOWED for char in cleaned):
        return "rejected"
    accepted = canonical(cleaned)
    if accepted is None:
        return "rejected"
    return accepted


def _device_log_suffix(request: Request) -> str:
    parts: list[str] = []
    wake = _device_header_log_value(
        request.headers.get("x-device-wake"),
        DEVICE_WAKE_HEADER_MAX,
        _canonical_device_wake,
    )
    if wake is not None:
        parts.append(f"device_wake={wake}")
    last_error = _device_header_log_value(
        request.headers.get("x-device-last-error"),
        DEVICE_LAST_ERROR_HEADER_MAX,
        _canonical_device_last_error,
    )
    if last_error is not None:
        parts.append(f"device_last_error={last_error}")
    if not parts:
        return ""
    return " " + " ".join(parts)


_configure_logging()

app = FastAPI()


@app.middleware("http")
async def log_request(request: Request, call_next):
    start = time.perf_counter()
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        duration_ms = int((time.perf_counter() - start) * 1000)
        path = request.url.path
        if request.url.query:
            path = f"{path}?{request.url.query}"
        safe_path = _sanitize_log_value(path)
        logger.info(
            "%s %s %s ip=%s user_agent=%s duration_ms=%s%s",
            request.method,
            safe_path,
            status_code,
            _client_ip(request),
            _user_agent(request),
            duration_ms,
            _device_log_suffix(request),
        )
        if duration_ms > SLOW_REQUEST_MS:
            logger.warning(
                "slow_request duration_ms=%s method=%s path=%s status=%s",
                duration_ms,
                request.method,
                safe_path,
                status_code,
            )


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/v1/departures")
async def departures(
    request: Request, limit: int = Query(default=3, ge=1, le=10)
):
    if not settings.has_api_key:
        return JSONResponse(status_code=503, content={"error": "missing_api_key"})

    generated_at = departures_logic.now_warsaw()
    today = generated_at.date()
    tomorrow = today + timedelta(days=1)

    try:
        routes, operations = await asyncio.wait_for(
            fetch_upstream(
                settings,
                today.isoformat(),
                tomorrow.isoformat(),
                incoming_user_agent(request),
            ),
            timeout=settings.departures_deadline_seconds,
        )
    except TimeoutError:
        return JSONResponse(
            status_code=503, content={"error": "upstream_unavailable"}
        )
    except UpstreamError:
        return JSONResponse(
            status_code=503, content={"error": "upstream_unavailable"}
        )

    payload = departures_logic.build_departures_payload(
        routes, operations, generated_at, limit, settings
    )
    try:
        change_fields = timetable.departures_change_fields(
            settings.plk_log_db_path, settings, generated_at
        )
    except Exception:
        logger.warning("departures timetable countdown read failed")
        change_fields = dict(timetable.NULL_CHANGE_FIELDS)
    return {
        "from": payload["from"],
        "to": payload["to"],
        "generated_at": payload["generated_at"],
        "perm_change_days": change_fields["perm_change_days"],
        "temp_change_days": change_fields["temp_change_days"],
        "temp_change_until": change_fields["temp_change_until"],
        "departures": payload["departures"],
    }


def _stale_response() -> JSONResponse:
    return JSONResponse(
        status_code=503, content={"error": "timetable_watch_stale"}
    )


@app.get("/api/v1/timetable-changes")
def timetable_changes(
    include_temporary: bool = True,
    include_minor: bool = False,
    include_revisions: bool = False,
):
    connection = None
    try:
        connection = timetable.connect(settings.plk_log_db_path)
        meta = timetable.read_meta(connection)
        now = timetable.now_warsaw()
        if timetable.is_stale(meta, settings, now):
            return _stale_response()
        official_dates = []
        raw_official = meta["official_status_json"]
        if raw_official:
            parsed = json.loads(raw_official)
            if isinstance(parsed, list):
                official_dates = parsed
        rows = timetable.select_changes(
            connection,
            today=now.date(),
            include_temporary=include_temporary,
            include_minor=include_minor,
            include_revisions=include_revisions,
            limit_one=False,
        )
        return {
            "from": settings.from_station_name,
            "to": settings.to_station_name,
            "last_checked_at": timetable.epoch_to_warsaw_iso(int(meta["last_success_at"])),
            "changes": [timetable.serialize_change(row, now.date()) for row in rows],
            "official_dates": official_dates,
        }
    except Exception:
        logger.warning("timetable-changes read failed")
        return _stale_response()
    finally:
        if connection is not None:
            connection.close()


@app.get("/api/v1/timetable-changes/next")
def timetable_changes_next(
    include_temporary: bool = True,
    include_minor: bool = False,
):
    connection = None
    try:
        connection = timetable.connect(settings.plk_log_db_path)
        meta = timetable.read_meta(connection)
        now = timetable.now_warsaw()
        if timetable.is_stale(meta, settings, now):
            return _stale_response()
        rows = timetable.select_changes(
            connection,
            today=now.date(),
            include_temporary=include_temporary,
            include_minor=include_minor,
            include_revisions=False,
            limit_one=True,
        )
        last_checked_at = timetable.epoch_to_warsaw_iso(int(meta["last_success_at"]))
        if not rows:
            return {"effective_date": None, "last_checked_at": last_checked_at}
        payload = timetable.serialize_change(rows[0], now.date())
        payload["last_checked_at"] = last_checked_at
        return payload
    except Exception:
        logger.warning("timetable-changes/next read failed")
        return _stale_response()
    finally:
        if connection is not None:
            connection.close()
