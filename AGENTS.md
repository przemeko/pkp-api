# AGENTS.md

## Overview
Lightweight Python HTTP API that fetches upcoming direct train departures from the PKP PLK Open Data API (`https://pdp-api.plk-sa.pl`) and serves a minimal, predictable JSON payload for an Inkplate 2 (ESP32, 212×104 e-paper, battery/deep-sleep) display.

- Route (initial scope): Staniątki -> Kraków Główny only, direct trains only.
- Timezone: `Europe/Warsaw`.
- Target runtime: Proxmox LXC container (`systemd` or container), with Docker maintained for frictionless local runs.

## Tech Stack
- **API**: Python with **FastAPI** + **uvicorn**.
- **Storage**: File-based **SQLite** (path configurable via environment variable; never commit database files to git).
- **Local runtime**: Maintain a working `Dockerfile` (and `docker-compose.yml` when helpful) so the service can be built and started locally out of the box. Keep Docker files in sync with any dependency or configuration changes.

## Code Style & Simplicity
- Prioritize readability and clarity over cleverness. Anyone opening a file should understand it quickly.
- Keep the structure flat and minimal. Avoid unnecessary layers, factories, or premature abstractions.
- Design from the JSON contract outward: payloads must stay small, flat, and deterministic for an ESP32 client with short wake windows.
- Use short upstream timeouts, local caching (to avoid hitting PKP PLK rate limits and keep ESP32 wake time short), clear HTTP error responses, and a `/health` endpoint.

## Testing
- Prioritize **integration tests** covering the core behavior of the system: HTTP endpoints, JSON contract, SQLite persistence/caching, direct-train filtering, timezone handling, and key edge cases (delays from `/api/v1/operations`, no remaining trains late at night, upstream errors/timeouts).
- Skip low-value unit tests for trivial helpers or internal implementation details. Test observable behavior at the HTTP boundary (stubbing only the external PKP PLK HTTP calls in automated tests).
- Before considering a change done, run the test suite and verify the running server with real HTTP requests (`curl`).

## Configuration & Secrets
- Configure the service via environment variables (or an external `.env` file outside the repo in production).
- PKP PLK authentication uses the `X-API-Key` header sourced from `PLK_API_KEY`.
- Never commit, print, or log `PLK_API_KEY` or any other secret. Keep only placeholder values in `.env.example`.

## Repo Notes
- Keep dependencies minimal so the service installs cleanly and starts fast in both Docker and LXC.
- Update this file with exact run/test/Docker commands and directory layout once the initial project scaffold is in place.
