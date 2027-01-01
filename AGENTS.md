# AGENTS.md

## Overview
Lightweight Python HTTP API that fetches upcoming direct train departures from the PKP PLK Open Data API (`https://pdp-api.plk-sa.pl`) and serves a minimal, predictable JSON payload for an Inkplate 2 (ESP32, 212×104 e-paper, battery/deep-sleep) display.

- Route (initial scope): Staniątki -> Kraków Główny only, direct trains only.
- Timezone: `Europe/Warsaw`.
- Target runtime: Proxmox LXC container (`systemd` or container), with Docker maintained for frictionless local runs.
- Implementation spec: follow `docs/api-plan.md`. That document is the source of truth for the v1 HTTP contract, PKP PLK integration, tests, and Definition of Done.
- Timetable-change monitoring spec: follow `docs/timetable-changes-plan.md` (Phase 1 first: full published-horizon scan, both `/api/v1/timetable-changes` endpoints; Phase 2 HA push is optional).
- Firmware spec: follow `docs/firmware-plan.md` for the Inkplate 2 PlatformIO client.
- Inkplate timetable-change countdown table: follow `docs/inkplate-change-table-plan.md` (additive departures fields + right-edge two-row panel column).
- Device error diagnostics: follow `docs/device-error-diagnostics-plan.md` (request-log `duration_ms`, optional Inkplate last-error headers, API departures deadline).

## Tech Stack
- **API**: Python 3.12 with **FastAPI** + **uvicorn**.
- **Python tooling**: **uv** for project, dependency, and environment management. Use `pyproject.toml` + `uv.lock`. Install with `uv sync`. Run tools with `uv run` (`uv run pytest`, `uv run uvicorn ...`). Use `uv` inside the `Dockerfile` as well.
- **Storage / caching**: **no caching of departures data**. Every `/api/v1/departures` request fetches live data directly from PKP PLK. SQLite stores the upstream PLK call log (`plk_logs`) and, for monitoring only, timetable snapshots used by the daily watch job. `GET /api/v1/timetable-changes` and `GET /api/v1/timetable-changes/next` only SELECT precomputed `timetable_changes` rows and meta; do not cache schedules, operations, or API responses, and do not serve snapshots as departures. `/api/v1/departures` may SELECT countdown fields from those same change rows; missing or stale watch data yields JSON `null` and HTTP `200`.
- **Local runtime**: Maintain a working `Dockerfile` and `docker-compose.yml` so the service can be built and started locally out of the box. Keep Docker files in sync with any dependency or configuration changes.

## Code Style & Simplicity
- Prioritize readability and clarity over cleverness. Anyone opening a file should understand it quickly.
- Keep the structure flat and minimal. Avoid unnecessary layers, factories, or premature abstractions.
- Design from the JSON contract outward: payloads must stay small, flat, and deterministic for an ESP32 client with short wake windows.
- Use short upstream timeouts, clear HTTP error responses, and a `/health` endpoint.
- v1 always returns live upstream data. Do not add a `stale` field, response cache, or local persistence of departures. SQLite may store the PLK call log and timetable-watch snapshots (monitoring only).

## Testing
- Prioritize **integration tests** covering the core behavior of the system: HTTP endpoints, JSON contract, direct-train filtering, timezone handling, and key edge cases (delays from `/api/v1/operations`, cancelled trains, no remaining trains late at night, upstream errors/timeouts).
- Skip low-value unit tests for trivial helpers or internal implementation details. Test observable behavior at the HTTP boundary (stubbing only the external PKP PLK HTTP calls in automated tests).
- Before considering a change done, run the test suite with `uv run pytest` and verify the running server with real HTTP requests (`curl`).

## Configuration & Secrets
- Configure the service via environment variables (or an external `.env` file outside the repo in production).
- PKP PLK authentication uses the `X-API-Key` header sourced from `PLK_API_KEY`.
- Never commit, print, or log `PLK_API_KEY` or any other secret. Keep only placeholder values in `.env.example`.

## Firmware
- `firmware/` uses PlatformIO (`pio`). Device builds use `[env:inkplate2]`; pure logic tests run on the host with `pio test -e native`.
- Keep Wi-Fi secrets out of git: commit `firmware/include/secrets.h.example` only. `firmware/include/secrets.h` is local and gitignored.
- Implementation spec: `docs/firmware-plan.md`.

## Repo Notes
- Keep dependencies minimal so the service installs cleanly and starts fast in both Docker and LXC.
- Manage the virtualenv and lockfile with uv only. Commit `uv.lock`. Do not introduce Poetry, pip-tools, or a hand-maintained `requirements.txt` unless there is a later explicit decision to change tooling.
- Directory layout:

```
.
├── AGENTS.md
├── README.md
├── docs/api-plan.md
├── docs/timetable-changes-plan.md
├── docs/firmware-plan.md
├── docs/inkplate-change-table-plan.md
├── docs/device-error-diagnostics-plan.md
├── pyproject.toml
├── uv.lock
├── .python-version
├── .env.example
├── .gitignore
├── Dockerfile
├── docker-compose.yml
├── app/
│   ├── __init__.py
│   ├── main.py
│   ├── config.py
│   ├── plk_client.py
│   ├── departures.py
│   ├── plk_logs.py
│   ├── holidays.py
│   ├── timetable.py
│   ├── timetable_watch.py
│   └── data/plk_corrections.json
└── tests/
    ├── test_api.py
    ├── test_plk_logs.py
    ├── test_timetable_watch.py
    ├── test_timetable_changes_api.py
    └── test_departures_change_fields.py
```

- Local commands:

```
uv sync
uv run pytest
uv run python -m app.timetable_watch
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
docker compose up --build
curl -sS http://127.0.0.1:8000/health
curl -sS "http://127.0.0.1:8000/api/v1/departures?limit=3"
curl -sS http://127.0.0.1:8000/api/v1/timetable-changes
curl -sS http://127.0.0.1:8000/api/v1/timetable-changes/next
```
