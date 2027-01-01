# pkp-api

Lightweight HTTP API that serves upcoming direct train departures from Staniątki to Kraków Główny for an Inkplate 2 display.

The v1 contract and PKP PLK integration details live in [`docs/api-plan.md`](docs/api-plan.md). Timetable-change monitoring follows [`docs/timetable-changes-plan.md`](docs/timetable-changes-plan.md). Inkplate 2 firmware lives in [`firmware/`](firmware/) and follows [`docs/firmware-plan.md`](docs/firmware-plan.md). When the daily watch is fresh, `GET /api/v1/departures` also includes `perm_change_days`, `temp_change_days`, and `temp_change_until` for the panel countdown column ([`docs/inkplate-change-table-plan.md`](docs/inkplate-change-table-plan.md)). Request logs include `duration_ms`; the Inkplate may send optional diagnostic headers `X-Device-Wake` and `X-Device-Last-Error` ([`docs/device-error-diagnostics-plan.md`](docs/device-error-diagnostics-plan.md)).

## Local commands

Install / refresh the environment:

```
uv sync
```

Run tests:

```
uv run pytest
```

Run the API without Docker:

```
export PLK_API_KEY=...   # real key, never commit
export PLK_LOG_DB_PATH=./data/plk_logs.db
uv run python -m app.timetable_watch
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
```

Run the API with Docker:

```
cp .env.example .env     # then edit PLK_API_KEY
docker compose up --build
```

Verify:

```
curl -sS http://127.0.0.1:8000/health
curl -sS "http://127.0.0.1:8000/api/v1/departures?limit=3"
curl -sS -o /dev/null -w "%{http_code}\n" "http://127.0.0.1:8000/api/v1/departures?limit=0"
curl -sS http://127.0.0.1:8000/api/v1/timetable-changes
curl -sS http://127.0.0.1:8000/api/v1/timetable-changes/next
```

Expected:

- `/health` → `200` and `{"status":"ok"}`
- `/api/v1/departures?limit=3` with a valid key → `200` and JSON matching the plan
- `limit=0` → `422`
- `/api/v1/timetable-changes` and `/next` read precomputed SQLite rows written by the daily watch job; they do not call PKP PLK

## Firmware

```
cd firmware
cp include/secrets.h.example include/secrets.h   # then edit Wi-Fi and API_BASE_URL
pio test -e native
pio run -e inkplate2
pio run -e inkplate2 -t upload
pio device monitor -b 115200
```

`include/secrets.h` is local and gitignored. The firmware calls `GET /api/v1/departures?limit=2` on the LAN API and never uses `PLK_API_KEY`.
