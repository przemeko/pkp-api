import logging
from datetime import timedelta

from fastapi import FastAPI, Query, Request
from fastapi.responses import JSONResponse

from app import departures as departures_logic
from app.config import settings
from app.plk_client import UpstreamError, fetch_upstream

logger = logging.getLogger("pkp_api")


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


_configure_logging()

app = FastAPI()


@app.middleware("http")
async def log_request(request: Request, call_next):
    status_code = 500
    try:
        response = await call_next(request)
        status_code = response.status_code
        return response
    finally:
        path = request.url.path
        if request.url.query:
            path = f"{path}?{request.url.query}"
        logger.info(
            "%s %s %s ip=%s user_agent=%s",
            request.method,
            _sanitize_log_value(path),
            status_code,
            _client_ip(request),
            _user_agent(request),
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
        routes, operations = await fetch_upstream(
            settings,
            today.isoformat(),
            tomorrow.isoformat(),
            incoming_user_agent(request),
        )
    except UpstreamError:
        return JSONResponse(
            status_code=503, content={"error": "upstream_unavailable"}
        )

    return departures_logic.build_departures_payload(
        routes, operations, generated_at, limit, settings
    )
