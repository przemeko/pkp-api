# PKP API v1 — Cursor implementation plan

This document is the executable specification for v1. Implement it as written. Do not add caching, extra routes, or extra response fields unless this plan says so. SQLite stores the upstream PLK call log described in §10 and, for monitoring only, the timetable-watch tables described in [`docs/timetable-changes-plan.md`](timetable-changes-plan.md). `/api/v1/departures` still fetches live PLK data on every request. Additive countdown fields on that same departures response are specified in [`docs/inkplate-change-table-plan.md`](inkplate-change-table-plan.md).

Verified against PKP PLK OpenAPI `v1.4.2` (`https://pdp-api.plk-sa.pl/swagger/v1/swagger.json`) on 2026-12-27.

---

## 1. Goal & v1 Scope

Build a lightweight Python HTTP API that serves upcoming **direct** train departures for **Staniątki → Kraków Główny** to an Inkplate 2 (ESP32, 212×104 e-paper, battery / deep-sleep) display.

Hard scope for v1:

- Stack: Python 3.12, FastAPI, uvicorn.
- Tooling: **uv** (`pyproject.toml` + `uv.lock`, `uv sync`, `uv run pytest`, `uv run uvicorn ...`, and `uv` in the Docker image).
- Timezone: `Europe/Warsaw`.
- Route: Staniątki (`stationId=79632`) → Kraków Główny (`stationId=80416`) only.
- Direct trains only. A connecting journey is out of scope.
- **Live queries on every request.** No in-memory cache, no HTTP cache, no departures cache, no `stale` field. SQLite stores the upstream PLK call log and timetable-watch snapshots used only by the daily monitoring job.
- Minimal, flat, readable codebase. No repository/service/factory layers.
- Docker (`Dockerfile` + `docker-compose.yml`) for local runs. Production target remains a Proxmox LXC, but v1 only needs to run locally and in Docker.

Out of scope for v1:

- Other station pairs, reverse direction, or multi-leg journeys.
- Authentication of *this* API (the ESP32 calls it on a trusted LAN).
- Rate-limit dashboards or metrics.
- Caching of schedules, operations, or `/api/v1/departures` responses.
- Serving timetable snapshots as departures. Timetable-change monitoring is specified separately in [`docs/timetable-changes-plan.md`](timetable-changes-plan.md).

PKP PLK Basic keys are limited (100 requests/hour, 1000/day). Each `/api/v1/departures` call makes at least two upstream requests (`schedules` + `operations`, plus extra `operations` pages if needed). That is accepted for v1 because the owner asked for exact live data.

---

## 2. Proposed Minimal Repo Structure

Create exactly this layout. One responsibility per file:

| Path | Responsibility |
| --- | --- |
| `pyproject.toml` | Project metadata, runtime deps, dev deps, pytest config. Managed by uv. |
| `uv.lock` | Locked dependency graph. Commit it. |
| `.python-version` | Pin `3.12` for uv. |
| `.env.example` | Placeholder env vars only. Never put a real key here. |
| `.gitignore` | Ignore `.env`, `.venv/`, `__pycache__/`, `.pytest_cache/`, `*.pyc`, and any future `*.db`. |
| `Dockerfile` | Build and run the API with uv on port `8000`. |
| `docker-compose.yml` | Local compose: `env_file: .env`, publish `8000:8000`. |
| `app/__init__.py` | Marks `app` as a package. Keep it empty or with a one-line docstring. |
| `app/config.py` | Read environment variables, apply defaults, expose a small settings object. |
| `app/plk_client.py` | HTTP client for PKP PLK: auth header, timeouts, schedules fetch, paginated operations fetch, error mapping. |
| `app/plk_logs.py` | Persist one SQLite row per upstream PLK HTTP response. Never fail the API if the write fails. |
| `app/departures.py` | Join schedules + operations, filter direct trains, compute delay fields, sort, slice to `limit`. |
| `app/main.py` | FastAPI app, `/health`, `/api/v1/departures`, request validation, error responses. |
| `tests/test_api.py` | Integration tests against the FastAPI app with stubbed PKP PLK HTTP. |
| `tests/test_plk_logs.py` | Integration tests that upstream PLK calls are stored in SQLite. |
| `AGENTS.md` | Agent / contributor conventions (already present; keep in sync). |
| `docs/api-plan.md` | This specification. |
| `README.md` | Short human overview. Update it with the same local run commands as this plan. |

Do **not** add `requirements.txt`, Poetry files, cache modules, an ORM, or extra packages such as `app/services/` or `app/models/`. The only SQLite module is `app/plk_logs.py`.

Suggested runtime dependencies (keep the list this small unless a listed library is missing a needed feature):

- `fastapi`
- `uvicorn[standard]`
- `httpx`

Suggested dev dependencies:

- `pytest`
- `respx` (preferred) **or** rely on `httpx.MockTransport`

Python itself provides `zoneinfo`, `datetime`, and `asyncio`. Do not add `pytz` or `python-dateutil`.

---

## 3. Configuration & Environment Variables

Read configuration once at process start from the environment. Support a local `.env` file only as a developer convenience (docker-compose `env_file`, or `uv run` after the developer exports vars). Do not commit `.env`.

| Variable | Required | Default | Notes |
| --- | --- | --- | --- |
| `PLK_API_KEY` | yes, for `/api/v1/departures` | none | Sent upstream as `X-API-Key`. Never log, print, or commit. |
| `PLK_API_BASE_URL` | no | `https://pdp-api.plk-sa.pl` | Strip a trailing slash if present. |
| `PLK_TIMEOUT_SECONDS` | no | `8.0` | `httpx` timeout for each upstream call (connect + read). |
| `DEPARTURES_DEADLINE_SECONDS` | no | `8.0` | Wall-clock cap around `fetch_upstream` for `/api/v1/departures`. Overrun returns `503` `{"error":"upstream_unavailable"}`. |
| `FROM_STATION_ID` | no | `79632` | Staniątki. Integer. |
| `TO_STATION_ID` | no | `80416` | Kraków Główny. Integer. |
| `FROM_STATION_NAME` | no | `Staniątki` | Copied into response field `from`. |
| `TO_STATION_NAME` | no | `Kraków Główny` | Copied into response field `to`. |
| `PLK_LOG_DB_PATH` | no | `/var/lib/pkp-api/plk_logs.db` | SQLite file for the upstream PLK call log and timetable-watch tables. |

`.env.example` must contain placeholders only:

```
PLK_API_KEY=replace-me
PLK_API_BASE_URL=https://pdp-api.plk-sa.pl
PLK_TIMEOUT_SECONDS=8.0
DEPARTURES_DEADLINE_SECONDS=8.0
FROM_STATION_ID=79632
TO_STATION_ID=80416
FROM_STATION_NAME=Staniątki
TO_STATION_NAME=Kraków Główny
PLK_LOG_DB_PATH=/var/lib/pkp-api/plk_logs.db
```

Rules:

- Missing or blank `PLK_API_KEY` does **not** prevent process start and does **not** break `/health`.
- `/api/v1/departures` with missing/blank `PLK_API_KEY` returns `503` `{"error": "missing_api_key"}` and must not call PKP PLK.
- Never include the key in logs, exception messages, or test snapshots.

---

## 4. HTTP API Contract

Base URL for local runs: `http://127.0.0.1:8000`.

JSON responses use `Content-Type: application/json`. Field names are exactly as specified (snake_case). Do not wrap payloads in `{ "data": ... }`.

### 4.1 `GET /health`

- Status: `200 OK`
- Body:

```json
{"status": "ok"}
```

- Does not require `PLK_API_KEY`.
- Does not call PKP PLK.

### 4.2 `GET /api/v1/departures`

Query parameters:

| Name | Type | Default | Validation |
| --- | --- | --- | --- |
| `limit` | int | `3` | Inclusive range `1..10`. Invalid values (`0`, `11`, non-integers, empty) → FastAPI `422`. |

Success: `200 OK`.

Exact top-level schema:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2026-12-27T16:52:00+01:00",
  "perm_change_days": null,
  "temp_change_days": null,
  "temp_change_until": null,
  "departures": []
}
```

Top-level fields:

| Field | Type | Meaning |
| --- | --- | --- |
| `from` | string | `FROM_STATION_NAME`. |
| `to` | string | `TO_STATION_NAME`. |
| `generated_at` | string | Current time in `Europe/Warsaw`, ISO-8601 with numeric offset (example winter: `+01:00`, summer: `+02:00`). Seconds precision is enough. |
| `perm_change_days` | int \| null | Days from today to the nearest upcoming significant persistent-class change (`persistent` or `next_annual_timetable_published`). `0` means that change’s `effective_date` is today. `null` when none exists, or when watch data is unusable. |
| `temp_change_days` | int \| null | Days until the nearest upcoming significant temporary change starts, when no significant temporary change is active today. `null` when a temporary change is active, when none is upcoming, or when watch data is unusable. |
| `temp_change_until` | string \| null | When a significant temporary change is active today, its `valid_to` as `D.MM` (day without a leading zero, month always two digits). Examples: `6.02`, `30.11`. `null` when no temporary change is active, or when watch data is unusable. |
| `departures` | array | Zero or more departure objects, length `<= limit`, sorted by `departure_at` ascending. |

The three countdown fields are always present on `200`. They are computed by SELECTing precomputed `timetable_changes` / `timetable_watch_meta` rows. Departures stay a live PKP PLK fetch. If the timetable tables are missing, empty, unreadable, or the watch is stale (`TIMETABLE_STALE_AFTER_HOURS`, default 48), the three fields are JSON `null` and the handler still returns `200` with the live train list. A timetable-read failure must never turn a successful departures response into `503`. Do not serve snapshots as departures. `temp_change_days` and `temp_change_until` are never both non-null. All three are `null` together when watch data is unusable. Error bodies (`missing_api_key`, `upstream_unavailable`) do not gain these fields. Selection rules, day-0 behaviour, and examples live in [`docs/inkplate-change-table-plan.md`](inkplate-change-table-plan.md) §3–§4.

Each `departures[]` item:

| Field | Type | Meaning |
| --- | --- | --- |
| `train_number` | string | Prefer `stations[].departureTrainNumber` at Staniątki; fall back to route `nationalNumber`. Never null; use `""` only if both are missing. |
| `carrier` | string | Route `carrierCode`. Use `""` if missing. |
| `scheduled` | string | Planned departure clock time at Staniątki, `"HH:MM"` in `Europe/Warsaw`. |
| `estimated` | string | Effective departure clock time, `"HH:MM"` in `Europe/Warsaw`. Equals `scheduled` when there is no delay information. |
| `departure_at` | string | Effective departure instant as ISO-8601 in `Europe/Warsaw` with offset. This is the sort key. |
| `delay_min` | int | Delay in minutes. `0` if unknown or on time. May be negative if the train is early. |
| `in_minutes` | int | Whole minutes from `generated_at` until `departure_at`, **clamped to `>= 0`**. Use floor of the timedelta in minutes. |
| `platform` | string \| null | Departure platform at Staniątki. JSON `null` if unknown. |
| `track` | string \| null | Departure track at Staniątki. JSON `null` if unknown. |
| `cancelled` | bool | `true` when the joined operations record has `trainStatus == "X"` **or** the Staniątki stop has `isCancelled is True`. Otherwise `false`. |

Example success body:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2026-12-27T16:52:00+01:00",
  "perm_change_days": 77,
  "temp_change_days": 14,
  "temp_change_until": null,
  "departures": [
    {
      "train_number": "43312",
      "carrier": "KMŁ",
      "scheduled": "16:58",
      "estimated": "17:03",
      "departure_at": "2026-12-27T17:03:00+01:00",
      "delay_min": 5,
      "in_minutes": 11,
      "platform": "1",
      "track": "2",
      "cancelled": false
    }
  ]
}
```

Empty upcoming list is still `200`:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2026-12-27T23:40:00+01:00",
  "departures": []
}
```

### 4.3 Error responses

| Condition | Status | Body |
| --- | --- | --- |
| `limit` missing is OK (default 3). `limit` present but invalid | `422` | FastAPI default validation body |
| `PLK_API_KEY` missing or blank | `503` | `{"error": "missing_api_key"}` |
| Upstream timeout, connection error, DNS failure, non-2xx (including 401/403/429/5xx), invalid JSON from PKP PLK, or `DEPARTURES_DEADLINE_SECONDS` overrun | `503` | `{"error": "upstream_unavailable"}` |

Do not leak upstream response bodies, stack traces, or the API key in error payloads.

If **either** the schedules call **or** the operations call fails, the whole `/api/v1/departures` request fails with `upstream_unavailable`. Do not return a schedule-only fallback in v1.

---

## 5. Verified PKP PLK Upstream Integration Details

Base URL: `PLK_API_BASE_URL` (default `https://pdp-api.plk-sa.pl`).

Auth: every upstream request sends header `X-API-Key: <PLK_API_KEY>`.

Use **one** `httpx.AsyncClient` per incoming `/api/v1/departures` request (or a process-wide client created at startup — either is fine). Set `timeout=PLK_TIMEOUT_SECONDS`.

Fetch planned timetable and live operations **concurrently**:

```python
schedules, operations = await asyncio.gather(
    fetch_schedules(...),
    fetch_operations(...),
)
```

If either task raises, map to `503` `{"error": "upstream_unavailable"}`.

### 5.1 Station IDs

| Station | ID |
| --- | --- |
| Staniątki | `79632` |
| Kraków Główny | `80416` |

These IDs were the planning defaults. Keep them configurable via `FROM_STATION_ID` / `TO_STATION_ID`.

### 5.2 Planned timetable — `GET /api/v1/schedules`

Call:

```
GET {PLK_API_BASE_URL}/api/v1/schedules
  ?fromStations={FROM_STATION_ID}
  &toStations={TO_STATION_ID}
  &dateFrom={today}
  &dateTo={tomorrow}
  &fullRoute=false
  &dictionaries=false
```

Parameter rules (OpenAPI v1.4.2):

- `fromStations` / `toStations` take **numeric station IDs** (comma-separated lists). Each requires the other.
- `from` / `to` are **city names** (example: `Warszawa`). Passing numeric IDs in `from`/`to` returns HTTP 400. Do not use `from`/`to`.
- `stations` is a different filter (any-match on a list of IDs). **Do not combine** `stations` with `fromStations`/`toStations`.
- `dateFrom` / `dateTo` are `YYYY-MM-DD`. Maximum span is 31 days. v1 always uses two calendar days.
- Compute `today` and `tomorrow` in `Europe/Warsaw`, not UTC and not the container's local TZ if that differs.
- Querying through **tomorrow** is required so a late-night request after today's last train still returns tomorrow's first departures.
- `fullRoute=false` (API default) trims each route to the from→to segment. That is enough for the directness check.
- `dictionaries=false` keeps the payload smaller. Station names in the response come from config, not from the upstream dictionary.

Relevant response shape (`ScheduleResponseDto`):

- `generatedAt` — UTC, ignore for business logic.
- `routes[]`:
  - `scheduleId` (int)
  - `orderId` (int)
  - `trainOrderId` (int, present when it differs from `orderId`)
  - `carrierCode` (string | null)
  - `nationalNumber` (string | null)
  - `operatingDates[]` (list of `YYYY-MM-DD` strings)
  - `stations[]`:
    - `stationId`
    - `orderNumber`
    - `departureTime` — **duration / TimeSpan**, typically `"HH:MM:SS"` (sometimes with fractional seconds). This is a clock time, not a full datetime.
    - `departureDay` — integer day offset from the operating date (`0` = same calendar day, `1` = next calendar day). Treat missing as `0`.
    - `departureTrainNumber`
    - `departurePlatform`
    - `departureTrack`
    - `platformVariants[]` — present only when platform/track differ across operating dates. Each variant has `operatingDates`, `departurePlatform`, `departureTrack`.

Directness and direction check — keep a route only when **all** of the following are true:

1. `stations` contains `FROM_STATION_ID`.
2. `stations` contains `TO_STATION_ID`.
3. The from-station stop has a non-empty `departureTime` (the train actually departs Staniątki; it is not terminating there).
4. `from_station.orderNumber < to_station.orderNumber` (the train is travelling toward Kraków Główny, not the reverse).

Because the request already uses `fromStations` + `toStations`, most returned routes should already be directed connections. Still apply the four checks; they are cheap and protect against reverse or malformed rows.

A single `routes[]` element can operate on many dates (`operatingDates`). Expand it into **one candidate departure per operating date** that falls inside `[today, tomorrow]`. Ignore operating dates outside that window.

Overnight departures: if `departureDay == 1`, the calendar date of departure is `operatingDate + 1 day`. Combine that calendar date with `departureTime` in `Europe/Warsaw`.

### 5.3 Live operations — `GET /api/v1/operations`

Call:

```
GET {PLK_API_BASE_URL}/api/v1/operations
  ?stations={FROM_STATION_ID}
  &withPlanned=true
  &pageSize=100
  &page={n}
```

Rules:

- `withPlanned=true` is **required**. Without it the API omits `plannedDeparture`, `plannedArrival`, `departureDelayMinutes`, and `arrivalDelayMinutes`.
- `page` starts at `1`.
- Follow pagination while `pagination.hasNextPage` is true.
- Hard page cap: **10 pages**. If page 10 still has `hasNextPage=true`, stop and treat the fetch as failed → `503` `{"error": "upstream_unavailable"}`. Do not silently return a truncated live picture.
- Concatenate `trains[]` from every page before joining.
- Do **not** send `since`. v1 always wants the full current snapshot.
- Default `fullRoutes=false` is fine: the from-station stop is enough for delay, platform, and cancellation at Staniątki. Direction was already decided from schedules.

Relevant response shape (`OperationResponseDto`):

- `pagination.hasNextPage` (bool)
- `trains[]`:
  - `scheduleId`
  - `orderId`
  - `trainOrderId`
  - `operatingDate` (`YYYY-MM-DD`)
  - `trainStatus`: OpenAPI v1.4.2 documents `S` = NotStarted, `P` = InProgress, `C` = Completed, `X` = Cancelled, `Q` = PartialCancelled. Treat only `X` as a whole-train cancellation. `Q` cancels the departure only when the Staniątki stop has `isCancelled is True`.
  - `stations[]`:
    - `stationId`
    - `plannedDeparture` — local `Europe/Warsaw` datetime **without** offset, e.g. `"2026-12-27T16:58:00"`. Present when `withPlanned=true`.
    - `actualDeparture` — same local format, no offset. This is the live/estimated departure when the operator has published one.
    - `departureDelayMinutes` — int | null. Positive means late. Present when `withPlanned=true`.
    - `isCancelled` — bool
    - `isConfirmed` — bool (unused in v1)

Join key:

```
(scheduleId, orderId, operatingDate) + stations[].stationId == FROM_STATION_ID
```

Match `operatingDate` from operations to the **schedule operating date** used when expanding `operatingDates`, not to the possibly shifted departure calendar date.

If several operations rows match, use the first match that contains the from-station stop.

If no operations row matches a schedule candidate, keep the candidate with delay `0`, `cancelled=false`, and times taken from the timetable. Tomorrow-morning trains often have no live operations row yet.

### 5.4 Timezone handling

- Use `zoneinfo.ZoneInfo("Europe/Warsaw")` everywhere. Do not hardcode `+01:00` or `+02:00`.
- `generated_at = datetime.now(WARSAW)`.
- Attach `Europe/Warsaw` to naive upstream local datetimes (`plannedDeparture`, `actualDeparture`).
- When combining `operatingDate + departureDay + departureTime`, construct an aware datetime in `Europe/Warsaw`. This is DST-safe as long as the tzinfo is `ZoneInfo`, not a fixed offset.
- Serialize ISO-8601 with `datetime.isoformat()`. Aware Warsaw datetimes include the correct offset.
- `"HH:MM"` fields are the clock time of that aware datetime in Warsaw (`strftime("%H:%M")`).

Parse `departureTime` durations defensively:

- Accept `"HH:MM:SS"`, `"H:MM:SS"`, and values with fractional seconds.
- Ignore a leading day component if the API ever returns `"1.HH:MM:SS"`; `departureDay` is the authoritative day offset. If both appear, prefer `departureDay` and the clock part of `departureTime`.

### 5.5 Computing response fields

For each surviving candidate (route × operating date):

1. **Scheduled datetime**
   - Prefer operations `plannedDeparture` at Staniątki when present (already a full local datetime).
   - Otherwise build it from schedule `operatingDate`, `departureDay`, and `departureTime`.

2. **`delay_min`**
   - If operations `departureDelayMinutes` is an int, use it.
   - Else if both `actualDeparture` and `plannedDeparture` are present, use whole minutes of `actualDeparture - plannedDeparture` (floor toward zero of the timedelta minutes, i.e. `int(delta.total_seconds() // 60)`).
   - Else `0`.

3. **Effective / estimated datetime** (`departure_at` before formatting)
   - If `actualDeparture` is present, parse it as Warsaw local time and use it.
   - Else `scheduled_dt + timedelta(minutes=delay_min)`.

4. **`scheduled` / `estimated`**
   - `scheduled` = scheduled datetime as `"HH:MM"`.
   - `estimated` = effective datetime as `"HH:MM"`.

5. **`departure_at`**
   - Effective datetime as ISO-8601 with Warsaw offset.

6. **`in_minutes`**
   - `max(0, int((effective_dt - generated_at).total_seconds() // 60))`.

7. **`cancelled`**
   - `true` if joined `trainStatus == "X"` **or** from-station `isCancelled is True`.
   - Else `false`.

8. **`platform` / `track`**
   - If the schedule stop has `platformVariants`, pick the variant whose `operatingDates` contains this candidate's operating date and use that variant's `departurePlatform` / `departureTrack`.
   - Else use schedule `departurePlatform` / `departureTrack`.
   - Empty string or missing → JSON `null`.

9. **`train_number` / `carrier`**
   - As in the field table in §4.2.

### 5.6 Filtering, sorting, limiting

Keep a candidate only when **effective** `departure_at >= generated_at`.

This includes a delayed train whose **scheduled** time has already passed but whose **estimated** time is still in the future. Example: now `17:00`, scheduled `16:58`, delay `10` → estimated `17:08` → keep it.

Drop trains that have already effectively departed (`departure_at < generated_at`), including delayed trains whose estimated time is also in the past.

Cancelled trains follow the same time filter: if their effective departure is still `>= generated_at`, include them with `"cancelled": true` so the display can show the cancellation. If that instant is already past, drop them.

Then:

1. Sort remaining candidates by `departure_at` ascending. Tie-break by `train_number` ascending for stability.
2. Slice to `limit`.
3. Return the JSON contract.

If nothing remains, return `departures: []` with HTTP 200.

### 5.7 Upstream error mapping

Treat all of the following as `503` `{"error": "upstream_unavailable"}`:

- `httpx.TimeoutException`
- `httpx.ConnectError` / other `httpx.RequestError`
- HTTP status not in `200..299`
- Body that is not JSON
- JSON that is not an object, or that is missing `routes` / `trains` in a way that makes joining impossible (missing `routes` or `trains` may be treated as empty lists **only** when the key is present and null; a completely unexpected payload is an error)

`/health` never performs this mapping because it never calls upstream.

---

## 6. Docker & Local Development Plan

### 6.1 uv project setup

On first implementation:

```
uv init --python 3.12 --no-readme
```

Do **not** let `uv init` overwrite the existing `README.md`. Prefer creating `pyproject.toml` explicitly if `uv init` would clobber files.

Then:

```
uv add fastapi "uvicorn[standard]" httpx
uv add --dev pytest respx
uv sync
```

`pyproject.toml` must declare the project, require Python `>=3.12`, and list those dependencies. Commit `uv.lock`.

`[tool.pytest.ini_options]` should set `testpaths = ["tests"]`.

### 6.2 Dockerfile (implement later; do not add it in the planning PR)

Requirements for the image Cursor will write:

- Base: `python:3.12-slim`
- Install uv in the image (copy the binary from `ghcr.io/astral-sh/uv`, or another official uv install method).
- `WORKDIR /app`
- Copy `pyproject.toml` and `uv.lock` first, then `uv sync --frozen --no-dev` so dependency layers cache.
- Copy `app/`
- Do **not** copy `.env` or tests into the runtime image unless needed.
- Expose `8000`
- Default command: `uv run uvicorn app.main:app --host 0.0.0.0 --port 8000`
- The process must listen on `0.0.0.0`, not `127.0.0.1`.

### 6.3 docker-compose.yml (implement later)

Minimal compose file:

- One service, build from the local `Dockerfile`
- `env_file: .env`
- `ports: ["8000:8000"]`
- Restart policy optional

The developer copies `.env.example` to `.env` and fills in `PLK_API_KEY`.

### 6.4 Exact local commands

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
```

Expected:

- `/health` → `200` and `{"status":"ok"}`
- `/api/v1/departures?limit=3` with a valid key → `200` and JSON matching §4.2
- `limit=0` → `422`

---

## 7. Integration Test Plan

Test at the HTTP boundary with FastAPI `TestClient` (or `httpx.ASGITransport` if preferred). Stub **only** PKP PLK HTTP using `respx` or `httpx.MockTransport`. Do not hit the real PKP PLK API in automated tests.

Do not write unit tests for trivial helpers.

Freeze or inject "now" so time-based cases are deterministic. A small clock hook in `app/departures.py` or `app/main.py` is acceptable if tests cannot freeze `datetime.now` cleanly; keep it obvious.

Set `PLK_API_KEY=test-key` in the test environment. Assert that stubbed upstream requests include header `X-API-Key: test-key`. Assert that the key never appears in response bodies.

Stub both:

- `GET /api/v1/schedules` with query params matching §5.2
- `GET /api/v1/operations` with `stations`, `withPlanned=true`, `pageSize=100`, and `page`

If a test needs pagination, return `hasNextPage=true` on page 1 and the remaining trains on page 2.

### Required test cases

1. **`GET /health`**
   Returns `200` and `{"status": "ok"}`. Passes even when `PLK_API_KEY` is unset.

2. **Happy path `GET /api/v1/departures`**
   Stub schedules + operations that join on `(scheduleId, orderId, operatingDate)`.
   Include:
   - one on-time future train
   - one delayed train
   - one train whose scheduled time is already past (must be filtered out)
   - one delayed train whose scheduled time has passed but estimated time is still in the future (must be kept)
   Assert:
   - join produced delay fields (`delay_min`, `estimated`, `departure_at`)
   - past train is absent
   - delayed-but-not-yet-departed train is present
   - list is sorted by `departure_at` ascending
   - default `limit=3` is respected when more than 3 future trains exist
   - top-level `from`, `to`, `generated_at` are present and `generated_at` has a Warsaw offset
   - top-level `perm_change_days`, `temp_change_days`, and `temp_change_until` are present (`null` when the watch DB is empty)

3. **Cancelled train**
   Operations row with `trainStatus == "X"` and from-station `isCancelled == true`.
   The matching departure is returned with `"cancelled": true` when its effective time is still upcoming.

4. **Late-night rollover**
   Freeze now at `23:30` `Europe/Warsaw` after the last train today.
   Schedules stub must be requested with `dateFrom=today` and `dateTo=tomorrow`.
   Response contains tomorrow's first departures.
   `departure_at` is tomorrow's ISO timestamp with the correct offset.
   `in_minutes` equals the minutes from 23:30 until that departure (greater than 30).

5. **Empty list**
   Schedules/operations contain only past or reverse-direction trains.
   Response is `200` with `"departures": []`.

6. **`limit` validation**
   `?limit=0` → `422`
   `?limit=11` → `422`
   `?limit=1` → `200` and at most one departure
   omitted `limit` → `200` and at most three departures

7. **Upstream and config errors**
   - schedules timeout → `503` `{"error": "upstream_unavailable"}`
   - operations HTTP 500 → `503` `{"error": "upstream_unavailable"}`
   - connection error → `503` `{"error": "upstream_unavailable"}`
   - invalid JSON → `503` `{"error": "upstream_unavailable"}`
   - missing `PLK_API_KEY` → `503` `{"error": "missing_api_key"}` and **no** upstream HTTP call

Also assert direct-train filtering in the happy-path fixture or a dedicated case: a route that stops at Staniątki but does **not** stop at Kraków Główny must not appear; a route with Kraków Główny **before** Staniątki (`orderNumber` reversed) must not appear.

---

## 8. Implementation Order for Cursor

1. Create the uv project files (`pyproject.toml`, `uv.lock`, `.python-version`) and `.gitignore` / `.env.example`.
2. Implement `app/config.py`, `app/plk_client.py`, `app/departures.py`, `app/main.py`.
3. Add `tests/test_api.py` covering §7.
4. Add `Dockerfile` and `docker-compose.yml` using uv.
5. Update `README.md` with the commands in §6.4.
6. Run `uv run pytest`.
7. Start the server with uvicorn and with `docker compose up --build`.
8. `curl` `/health` and `/api/v1/departures` (live curl needs a real `PLK_API_KEY` in the environment).

---

## 9. Verification Checklist (Definition of Done)

Cursor is done only when all of the following are true:

- [ ] `uv sync` succeeds from a clean checkout.
- [ ] `uv run pytest` passes, including every case in §7.
- [ ] `uv run uvicorn app.main:app --host 0.0.0.0 --port 8000` starts cleanly.
- [ ] `docker compose up --build` starts cleanly and serves port `8000`.
- [ ] `curl -sS http://127.0.0.1:8000/health` returns `200` `{"status":"ok"}`.
- [ ] Live `curl -sS "http://127.0.0.1:8000/api/v1/departures?limit=3"` with a real `PLK_API_KEY` returns `200` and JSON matching §4.2.
- [ ] `PLK_API_KEY` is absent from git, logs, and example files (placeholder only in `.env.example`).
- [ ] No departures cache, response cache, or `stale` field exists. SQLite stores the `plk_logs` upstream call log and timetable-watch monitoring tables. `/api/v1/departures` never reads `timetable_snapshots` and never serves snapshots as trains. It may SELECT countdown fields from `timetable_changes` / `timetable_watch_meta`; missing or stale watch data yields three `null` fields and HTTP `200`.
- [ ] `uv.lock` is committed.
- [ ] `AGENTS.md` still matches the implemented commands and layout.

---

## 10. Upstream PLK call log

Every HTTP response from PKP PLK (`/api/v1/schedules` and each `/api/v1/operations` page) is recorded in SQLite at `PLK_LOG_DB_PATH`. This is a call log only. Departures train objects still come from live upstream calls. The same file also holds timetable-watch tables (`timetable_snapshots`, `timetable_changes`, `timetable_watch_meta`). `/api/v1/departures` may SELECT countdown fields from `timetable_changes` and `timetable_watch_meta`; it must not read `timetable_snapshots` or serve snapshots as departures. A missing, stale, or unreadable watch yields `perm_change_days`, `temp_change_days`, and `temp_change_until` as JSON `null` and still returns `200`. Read-only monitoring endpoints `GET /api/v1/timetable-changes` and `GET /api/v1/timetable-changes/next` SELECT precomputed `timetable_changes` rows only.

Timeouts and connection errors produce no HTTP response, so they are **not** inserted. Non-2xx responses, including `429`, **are** inserted, then mapped to `503` `{"error": "upstream_unavailable"}` as usual.

A SQLite or filesystem error while writing a row is logged as a warning and must not change the API status or body. Outbound request headers and `PLK_API_KEY` are never stored. The stored `user_agent` is the incoming client `User-Agent` of the `/api/v1/departures` request that triggered the upstream call, not the outbound httpx User-Agent.

Table `plk_logs`:

| Column | Type | Meaning |
| --- | --- | --- |
| `id` | INTEGER PRIMARY KEY | Row id. |
| `requested_at` | INTEGER | Unix epoch seconds in UTC (`int(time.time())`). |
| `endpoint` | TEXT | `schedules` or `operations`. |
| `http_status` | INTEGER | Upstream HTTP status. |
| `hourly_limit` | INTEGER | `X-RateLimit-Hourly-Limit`, or NULL if missing or not an integer. |
| `hourly_remaining` | INTEGER | `X-RateLimit-Hourly-Remaining`, or NULL if missing or not an integer. |
| `daily_limit` | INTEGER | `X-RateLimit-Daily-Limit`, or NULL if missing or not an integer. |
| `daily_remaining` | INTEGER | `X-RateLimit-Daily-Remaining`, or NULL if missing or not an integer. |
| `user_agent` | TEXT | Incoming client `User-Agent`, with `\r`/`\n` replaced by spaces. NULL if absent or blank. |

Index: `requested_at`.

## 11. Request log and optional device headers

Every HTTP request writes one INFO line:

```
METHOD path status ip=... user_agent=... duration_ms=...
```

`duration_ms` is integer milliseconds from `time.perf_counter()` around the request. `/health` and timetable-changes lines include it too.

Optional Inkplate headers on any request, including `GET /api/v1/departures`:

- `X-Device-Wake`: `rssi=<int>;wifi_ms=<int>;boot=<int>`
- `X-Device-Last-Error`: `k=<wifi|http|json|api>;c=<int>;s=<int>;rssi=<int>;wifi_ms=<int>;n=<int>`

Accepted headers are re-serialized in that canonical key order and appended as `device_wake=` / `device_last_error=`. A present but invalid header logs `rejected` and never echoes the raw value. Missing headers omit the field. Rejected headers do not change status or body.

Sanitization: replace CR/LF with space and reject if the original contained CR or LF; strip; reject empty; cap `X-Device-Wake` at 64 bytes and `X-Device-Last-Error` at 96 bytes; allow only `A–Z a–z 0–9 = ; . _ + -`; parse `key=value` pairs; ignore unknown keys; last duplicate key wins.

If `duration_ms > 10000`, also emit one WARNING `slow_request duration_ms=... method=... path=... status=...`.

Firmware last-error details, RTC state, and the error screen live in [`docs/device-error-diagnostics-plan.md`](device-error-diagnostics-plan.md).
