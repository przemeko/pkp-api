from datetime import timedelta

from fastapi import FastAPI, Query
from fastapi.responses import JSONResponse

from app import departures as departures_logic
from app.config import settings
from app.plk_client import UpstreamError, fetch_upstream

app = FastAPI()


@app.get("/health")
def health() -> dict:
    return {"status": "ok"}


@app.get("/api/v1/departures")
async def departures(limit: int = Query(default=3, ge=1, le=10)):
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
        )
    except UpstreamError:
        return JSONResponse(
            status_code=503, content={"error": "upstream_unavailable"}
        )

    return departures_logic.build_departures_payload(
        routes, operations, generated_at, limit, settings
    )
