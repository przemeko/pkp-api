# Timetable changes — Cursor implementation plan

This document is the executable specification for **early detection of whole-timetable changes** on **Staniątki → Kraków Główny**. Implement it as written.

The owner’s priority is the same check that was done by hand on 2026-12-30: scan the **already published** future timetable, fingerprint each date, and compare each future date with the same weekday one week earlier. That comparison found the 14 Mar 2027 correction **74 days ahead**, including a 30-of-41 train time shift that a train-count check would miss.

It extends the live v1 service in [`docs/api-plan.md`](api-plan.md) and [`docs/deploy-lxc.md`](deploy-lxc.md). `/api/v1/departures` stays a live PLK fetch. SQLite gains timetable snapshots **for monitoring only**. Those snapshots must never be served as departures.

Verified against PKP PLK OpenAPI `v1.4.2` and live schedules on 2026-12-30, and against PLK Network Statement 2026/27 annex 5.2.

This planning change is docs only. Application code, deploy units, tests, `.env.example`, `README.md`, and `docs/deploy-lxc.md` are updated in the later implementation change.

**Phase 1 is the implementation Cursor should do now:** scan job, detection, storage, both HTTP endpoints, systemd timer, integration tests.

**Phase 2 is optional and later:** Home Assistant push. Do not block Phase 1 on Phase 2.

---

## 1. Goal & scope

Detect upcoming planned-timetable changes for the existing route, far ahead of the effective date, store them in SQLite, and expose them on two read-only HTTP endpoints.

Hard scope:

- Route: Staniątki (`stationId=79632`) → Kraków Główny (`stationId=80416`) only, direct trains only. Same four directness checks as `docs/api-plan.md` §5.2.
- Timezone: `Europe/Warsaw`. “Today” is the Warsaw calendar date.
- Stack: existing Python 3.12, FastAPI, uvicorn, uv, stdlib `sqlite3` / `json` / `hashlib` / `zoneinfo`, `httpx`. No new runtime dependency.
- Daily job: `uv run python -m app.timetable_watch` (systemd oneshot + timer on the LXC).
- HTTP: `GET /api/v1/timetable-changes` and `GET /api/v1/timetable-changes/next`. Both only SELECT precomputed SQLite rows and never call PKP PLK.
- Keep the codebase flat. No ORM, no repository/service/factory layers.

Quota: Basic keys share **100 requests/hour** and **1000/day** with the live departures API. A Phase 1 run costs about **12–14** `GET /api/v1/schedules` calls. Do not call `/api/v1/operations` or `/api/v1/data-version`.

### 1.1 Manual method this job must reproduce

1. `/api/v1/schedules` accepts any future date. PLK has already published annual timetable 2026/27 through **2027-12-11**. Dates after that return HTTP 200 with **0 routes**. Live empty windows may omit the `routes` key entirely (`generatedAt`, `period`, `dictionaries` only); the watch job treats a missing `routes` key as an empty list.
2. For each date, fingerprint direct trains: train number → planned departure at Staniątki (`HH:MM` + day offset) and planned arrival at Kraków Główny (`HH:MM` + day offset).
3. Comparing future dates found: 17 Mar 2027 differs from the pre-correction weekday in **30 of 41** trains, same train numbers and same count.
4. Exact boundary, query `2027-03-08..2027-03-21`, each day vs the same weekday one week earlier: **8–13 Mar identical**; from **Sunday 14 Mar**, 27–30 trains differ (Mon–Fri 30, Sat 27, Sun 27). Friday has 42 trains including one after midnight; weekend has 37.
5. Cross-check: annex 5.2 lists correction starts **14 Mar, 13 Jun, 29 Aug, 24 Oct 2027**; next annual timetable **12 Dec 2027**; poster/website publication about 21 days before. 14 Mar matched. The change was visible in the API on 2026-12-30.

Detection is data-driven. Official dates are a cross-check label, not the detector. Do not require `effective_date` to be a Sunday.

### 1.2 Other facts the algorithm must respect

- Schedules query max span is **31 days**.
- Match trains by **train number**. `orderId` is not stable across corrections. `scheduleId` is the annual timetable, not a per-correction id.
- `schedulesVersion` from `/api/v1/data-version` is a global cache GUID. Do not use it.
- Typical counts: weekday ~41, Friday ~42, weekend ~37. Holidays differ (1 Jan 2027: 37, 6 Jan 2027: 36).
- Smaller already-visible edits: `33488` times change; `30684` +2 min only 10–16 Jan (temporary, then reverts); `33052` category `K7` → `K7P` only (minor).
- March examples for HTTP payloads: train `33488` departure `22:36` → `23:06`; train `33282` departure 17 minutes earlier.

### 1.3 Locked decisions

| Topic | Decision |
| --- | --- |
| SQLite file | Same `PLK_LOG_DB_PATH` (`/var/lib/pkp-api/plk_logs.db`). New tables in that file. Do not rename the file or env var. |
| Horizon | Whole published timetable, not a 93-day window. |
| Snapshots | Latest + previous fingerprint per `service_date`. Job-only. Endpoints never read this table. |
| Precompute | **All** scanning, fingerprinting, diffing, grouping, persistent/temporary classification, `valid_to`, and official-calendar matching happen **only** in the daily job. The job writes final, ready-to-serve rows to `timetable_changes` plus meta (`last_success_at`, `official_status_json`). |
| HTTP endpoints | `SELECT` from `timetable_changes` and `timetable_watch_meta`, then serialize. No fingerprinting, no diffing, no PLK calls, no `timetable_snapshots` reads, no reading `plk_corrections.json` at request time. |
| Request-time math | Only trivial values: `days_until = effective_date - today`, and epoch → Warsaw ISO for timestamps. Counts, `kind`, `valid_to`, trains, official flags, and `official_dates` are stored precomputed. |
| Default list / `/next` | Return significant **persistent and temporary** changes (`include_temporary` default `true`). Hide minor rows unless `include_minor=true`. |
| `/next` | Nearest change under the same filters with `effective_date > today`, or `effective_date = today` only when `first_seen_at` is before today. |
| Stale endpoints | `503` `{"error": "timetable_watch_stale"}`. |
| `/api/v1/departures` | Unchanged. No snapshot reads. No `stale` field. |
| HA push | Phase 2 only. |

---

## 2. File layout

### Phase 1

| Path | Responsibility |
| --- | --- |
| `app/config.py` | Phase 1 env vars in §3. |
| `app/plk_client.py` | Reuse `fetch_schedules`. Add a schedules-only helper with caller timeout and `user_agent`. |
| `app/plk_logs.py` | Unchanged. Job calls are logged through the client. |
| `app/holidays.py` | Polish public-holiday predicate (fixed dates + Easter computus). |
| `app/data/plk_corrections.json` | Versioned official correction calendar (§7). Root `/data/` stays gitignored for the local Docker volume; `app/data/` is committed. |
| `app/timetable.py` | Job-side fingerprints, diff, boundary detection, official-date labels, SQLite writes of ready-to-serve rows. Endpoint helpers may only SELECT those rows and serialize. |
| `app/timetable_watch.py` | CLI: quota gate, horizon scan, detect, persist, exit code. |
| `app/main.py` | Register both timetable-changes routes. SELECT + serialize only. No PLK, no snapshots, no diff. |
| `tests/test_timetable_watch.py` | Job integration tests with stubbed PLK. |
| `tests/test_timetable_changes_api.py` | Endpoint integration tests. |
| `deploy/pkp-api-timetable-watch.service` | systemd oneshot. |
| `deploy/pkp-api-timetable-watch.timer` | Daily 07:30 timer, `Persistent=true`. |
| `deploy/deploy.sh` | Install units, enable timer. |
| `docs/deploy-lxc.md`, `README.md`, `.env.example`, `docs/api-plan.md` | Document the job, endpoints, and that SQLite also stores monitoring snapshots. |
| `Dockerfile` | Already copies `app/`, so `app/data/` is included. No second container. |

### Phase 2 (do not implement in Phase 1)

HA webhook POST, `HA_WEBHOOK_URL`, first-run digest, `notified_at` retries. See §12.

`python -m app.timetable_watch` requires `if __name__ == "__main__"`.

---

## 3. Configuration

Existing vars stay as in `docs/api-plan.md` §3.

### Phase 1 vars

| Variable | Required | Default | Notes |
| --- | --- | --- | --- |
| `TIMETABLE_WATCH_TIMEOUT_SECONDS` | no | `20.0` | Per schedules request in the job. |
| `TIMETABLE_MIN_DAILY_REMAINING` | no | `100` | Skip the run when last known `daily_remaining` is **&lt;** this. |
| `TIMETABLE_MIN_HOURLY_REMAINING` | no | `15` | Skip when last known `hourly_remaining` is **&lt;** this (a full scan needs ~14 calls). |
| `TIMETABLE_SIGNIFICANT_CHANGED` | no | `3` | Significant when `changed >= N` or `added > 0` or `removed > 0`. |
| `TIMETABLE_STALE_AFTER_HOURS` | no | `48` | Endpoints return 503 when last successful watch is older than this, or missing. |
| `TIMETABLE_BASELINE_LOOKBACK_DAYS` | no | `14` | Fetch this many days **before** today so D-7 / D-14 baselines exist on the first run. |

Phase 2 adds `HA_WEBHOOK_URL`, `HA_TIMEOUT_SECONDS`, `TIMETABLE_NOTIFY_MINOR`, `TIMETABLE_PUBLIC_URL` (§12). Phase 1 must run correctly when those are unset.

`.env.example` Phase 1 additions:

```
TIMETABLE_WATCH_TIMEOUT_SECONDS=20.0
TIMETABLE_MIN_DAILY_REMAINING=100
TIMETABLE_MIN_HOURLY_REMAINING=15
TIMETABLE_SIGNIFICANT_CHANGED=3
TIMETABLE_STALE_AFTER_HOURS=48
TIMETABLE_BASELINE_LOOKBACK_DAYS=14
```

Rules:

- Missing `PLK_API_KEY`: job logs an error and exits `1`. Endpoints do not need the key.
- Never log `PLK_API_KEY`.

Official published-until / next-annual dates live in `app/data/plk_corrections.json`, not in env.

---

## 4. CLI job (Phase 1)

```
uv run python -m app.timetable_watch
```

Production: `/opt/pkp-api/.venv/bin/python -m app.timetable_watch`, user `pkp-api`, `WorkingDirectory=/opt/pkp-api`, `EnvironmentFile=/etc/pkp-api.env`.

### 4.1 Exit codes

| Code | When |
| --- | --- |
| `0` | Successful scan + persist + detect. Also `0` on quota skip (warning log). |
| `1` | Missing API key; any schedules fetch fails (timeout, connection, non-2xx including 429, invalid JSON); SQLite error that prevents reading previous state or writing snapshots. |

On exit `1` after a failed fetch: keep previous snapshots and change rows. Do not bump `last_success_at`. systemd marks the oneshot failed.

Quota skip is exit `0` so a busy departures day does not look like a broken timer.

### 4.2 Run algorithm

```
ensure tables exist
if PLK_API_KEY missing: exit 1
if quota low: log warning; exit 0

scan schedules from (today - lookback) until published data ends   # §5
if any fetch fails: exit 1   # persist nothing from this run

build fingerprint per fetched date
BEGIN IMMEDIATE
  detect revisions vs stored current fingerprints          # secondary
  write latest+previous snapshots
  detect boundaries (D vs same weekday earlier)            # primary
  classify persistent vs temporary; set valid_to
  label official correction matches / no_change_on_official_date
  detect next_annual_timetable_published
  write ready-to-serve timetable_changes rows (kind, counts, valid_to,
    details_json trains, official flags, first_seen_*)
  write official_status_json on meta
  prune snapshots older than today - 21 days
  set last_success_at
COMMIT
exit 0
```

One SQLite connection, `PRAGMA busy_timeout=5000`. `CREATE TABLE IF NOT EXISTS`. Store epoch UTC integers; convert to Warsaw ISO-8601 only in HTTP JSON.

`last_success_at` updates only after a successful fetch+commit. Quota skip does not update it.

The API may insert `plk_logs` concurrently. The job is the only writer of the new tables. Endpoints are read-only and must not open `timetable_snapshots`.

---

## 5. Horizon scan

Query, sequential, `user_agent="timetable-watch"`:

```
GET {PLK_API_BASE_URL}/api/v1/schedules
  ?fromStations={FROM_STATION_ID}
  &toStations={TO_STATION_ID}
  &dateFrom={dateFrom}
  &dateTo={dateTo}
  &fullRoute=false
  &dictionaries=false
```

Log each HTTP response with `record_plk_log`. Do not call operations.

### 5.1 Ranges

```
scan_start = today - TIMETABLE_BASELINE_LOOKBACK_DAYS     # default today-14
cursor = scan_start
last_nonempty_date = NULL
ranges = []

loop:
  dateFrom = cursor
  dateTo   = cursor + 30 days          # 31-day inclusive span
  fetch [dateFrom, dateTo]
  ranges.append(...)
  if any date in the range has >= 1 direct train:
      last_nonempty_date = latest such date in the range
      cursor = dateTo + 1 day
      continue
  # fully empty 31-day range
  if last_nonempty_date is not NULL and dateFrom > last_nonempty_date:
      stop the forward scan
  if last_nonempty_date is NULL and dateFrom > today:
      stop   # no published data at all
  cursor = dateTo + 1 day
```

Then the **next-annual probe**, unless that window was already fetched:

```
probe_from = next_annual_start from plk_corrections.json    # 2027-12-12 for 2026/27
probe_to   = probe_from + 30 days
if probe_from was not inside any fetched range:
    fetch [probe_from, probe_to]
```

If the probe (or a later continued scan) finds trains on dates `>= next_annual_start`, record `kind=next_annual_timetable_published` and **keep scanning** forward in 31-day ranges until the first fully empty range beyond the new last non-empty date.

If any request fails, discard in-memory routes and exit `1`. Do not persist a partial scan.

Example for `today=2026-12-30`, lookback 14, published through 2027-12-11:

- scan starts `2026-12-16`
- about 12 ranges cover through `2027-12-11` (last range may be shorter than 31 days if the implementation caps `dateTo` at the last date it still needs; capping is optional)
- stop after the first fully empty range that starts after `2027-12-11`
- probe `2027-12-12..2028-01-11` if not already fetched

A fully empty range **inside** the published window (before any non-empty date has been seen, or a hole) is unexpected: log a warning, keep scanning, do not treat it as end-of-data. The implemented stop rule is: after a non-empty date has been seen, a fully empty range whose `dateFrom` is after `last_nonempty_date` ends the forward scan only when `dateFrom` is also after `published_until` from `plk_corrections.json`. An empty range that still starts on or before `published_until` is treated as a hole and the scan continues.

Cap the forward scan at **20** schedule requests per run. If the cap is hit, persist what was fetched, log a warning, and still exit `0` if every issued request succeeded. Normal 2026/27 runs stay near 12–14.

### 5.2 Quota gate

```
SELECT daily_remaining, hourly_remaining FROM plk_logs
 WHERE daily_remaining IS NOT NULL
 ORDER BY id DESC LIMIT 1
```

- No row: proceed.
- `daily_remaining < TIMETABLE_MIN_DAILY_REMAINING`: skip, exit `0`.
- `hourly_remaining` not NULL and `< TIMETABLE_MIN_HOURLY_REMAINING`: skip, exit `0`.

### 5.3 Client helper

`fetch_schedules_only(...)` in `app/plk_client.py`: one `httpx.AsyncClient`, `X-API-Key`, watch timeout, existing `fetch_schedules`, failures → `UpstreamError`. The job may `asyncio.run(...)`. Do not reuse `fetch_upstream`.

---

## 6. Fingerprint and diff

### 6.1 Direct-train filter

Keep a route only when:

1. `stations` contains `FROM_STATION_ID`
2. `stations` contains `TO_STATION_ID`
3. Staniątki stop has a parseable `departureTime`
4. `from_stop.orderNumber < to_stop.orderNumber`

Expand to one candidate per `operatingDates[]` entry inside the fetched window. Parse clocks with `parse_departure_clock` from `app/departures.py`. Missing day offsets are `0`.

### 6.2 Train object

| Field | Source |
| --- | --- |
| `train_number` | Staniątki `departureTrainNumber`, else `nationalNumber`, else drop the row after a warning |
| `carrier` | `carrierCode` or `""` |
| `category` | Staniątki `departureCommercialCategory`, else `commercialCategorySymbol`, else `""` |
| `dep` / `dep_day` | Staniątki `departureTime` as `HH:MM`, `departureDay` |
| `arr` / `arr_day` | Kraków Główny `arrivalTime` as `HH:MM` or `""`, `arrivalDay` |
| `platform` / `track` | Staniątki departure platform/track, honouring `platformVariants` for that date |

Match key: `train_number`. Duplicate numbers on one date: pair leftovers by `(train_number, carrier, dep, dep_day)` and log a warning. Do not use `orderId`.

### 6.3 Canonical JSON and hash

Array of train objects sorted by `dep_day`, `dep`, `train_number`, `carrier`.

```
json.dumps(..., ensure_ascii=False, separators=(",", ":"), sort_keys=True)
fingerprint_hash = sha256 hex of that UTF-8 string
```

Empty date: `[]`.

Primary equality for “same diagram” uses `train_number + carrier + dep + dep_day + arr + arr_day`. Category / platform / track differences alone are **minor** and do not make two dates “different” for boundary detection. A date is a **boundary candidate** only when the primary diff vs its baseline is non-empty (`changed`, `added`, or `removed` > 0). Minor-only diffs are stored as minor change rows (§8.4) and do not start a persistent/temporary period.

### 6.4 Diff

```
added / removed by train_number
matched train:
  primary change if carrier, dep, dep_day, arr, or arr_day differ
  else minor if category, platform, or track differ
```

Delta minutes use day offsets:

```
dep_minutes = dep_day * 1440 + HH*60 + MM
dep_delta_min = after.dep_minutes - before.dep_minutes
```

Same for `arr_delta_min`. If a clock is missing, that delta is JSON `null`.

`details_json`:

```json
{
  "changed": [
    {
      "train_number": "33488",
      "before": {"departure": "22:36", "arrival": "23:04", "dep_day": 0, "arr_day": 0},
      "after": {"departure": "23:06", "arrival": "23:34", "dep_day": 0, "arr_day": 0},
      "dep_delta_min": 30,
      "arr_delta_min": 30
    },
    {
      "train_number": "33282",
      "before": {"departure": "17:10", "arrival": "17:38", "dep_day": 0, "arr_day": 0},
      "after": {"departure": "16:53", "arrival": "17:21", "dep_day": 0, "arr_day": 0},
      "dep_delta_min": -17,
      "arr_delta_min": -17
    }
  ],
  "added": [],
  "removed": [],
  "minor": []
}
```

The `33282` clocks above are a **shape example** for “17 min earlier”. Tests may use those clocks; a live run stores whatever PLK returns.

Sort each array by `train_number`. Signature = SHA-256 of canonical `{changed, added, removed, minor}`.

The job also stores in `details_json` a ready-to-serve `trains` array (HTTP shape from §10.2). The endpoint copies that array; it does not rebuild trains from fingerprints.

### 6.5 Significance

Minor means **only** category, platform, or track differences. Any planned departure/arrival time change, or an added/removed train, is significant and visible by default, even for a single train. `TIMETABLE_SIGNIFICANT_CHANGED` is unused for visibility. `next_annual_timetable_published` is always significant.

### 6.6 Polish public holidays

A date is a holiday on:

Fixed: 01-01, 01-06, 05-01, 05-03, 08-15, 11-01, 11-11, 12-25, 12-26.

Easter Sunday and Easter+1 (Monday), Easter+49 (Pentecost), Easter+60 (Corpus Christi). Compute Easter with Anonymous Gregorian computus:

```
a = Y % 19
b = Y // 100
c = Y % 100
d = b // 4
e = b % 4
f = (b + 8) // 25
g = (b - f + 1) // 3
h = (19*a + b - d - g + 15) % 30
i = c // 4
k = c % 4
l = (32 + 2*e + 2*i - h - k) % 7
m = (a + 11*h + 22*l) // 451
month = (h + l - 7*m + 114) // 31
day = ((h + l - 7*m + 114) % 31) + 1
```

Sanity: Easter 2026-04-05, 2027-03-28; Easter Monday 2027-03-29; Corpus Christi 2027-05-27.

Holiday diagrams are stored as snapshots. They are not boundary candidates.

Special days, also skipped as change candidates and as baselines: Polish public holidays, the day before a holiday, the day after a holiday, 24 December, and 31 December. This covers New Year's Eve, pre-holiday nights, and adjacent holiday-pattern days such as the Sunday after 1 May. After-midnight trains that run only on Friday, Saturday, and special nights (for example `33490`) must not create persistent changes.

### 6.7 Baseline for date D

Used for every non-holiday `D >= today` with a non-empty fingerprint.

```
if D is a special day: skip D
for k in (7, 14, 21, 28):
    C = D - k days
    if C is before the scan start: continue
    if C is a special day: continue
    if fp(C) is missing or empty: continue
    return C as baseline
skip D   # no usable same-weekday baseline; D is a baseline, not a change
```

This is the D-7 rule, with fallback to the nearest earlier non-special same weekday (D-14, then D-21, then D-28) when D-7 is special or missing.

Lookback of 14 days makes D-7 and usually D-14 available for the first week of the horizon on the first run.

If D itself is empty and `D <= published_until`: log warning, skip D as candidate and as baseline. If D is empty and `D > published_until`: expected until the next annual timetable appears.

The job must not insert a new change whose `effective_date` is today or earlier. A change already stored on a previous run may still be served on its effective date when `first_seen_at` is before today.

---

## 7. Official correction calendar

Ship `app/data/plk_corrections.json`:

```json
{
  "version": 1,
  "timetable_year": "2026/27",
  "source": "PKP PLK Regulamin sieci 2026/2027, załącznik 5.2",
  "source_url": "https://www.plk-sa.pl/udostepnianie-infrastruktury-kolejowej/zasady-udostepniania-infrastruktury-kolejowej/regulamin-sieci/regulamin-sieci-2026/2027/",
  "annex_url": "https://www.plk-sa.pl/files/public/user_upload/pdf/Reg_przydzielania_tras/Regulamin_sieci_2026-2027/v.0/zal_5.2_Reg26_27_v0_POL-ANG.pdf",
  "published_until": "2027-12-11",
  "next_annual_start": "2027-12-12",
  "correction_dates": [
    "2027-03-14",
    "2027-06-13",
    "2027-08-29",
    "2027-10-24"
  ]
}
```

When a new annual timetable year is published, update this file. The job does not scrape PLK HTML.

For each detected persistent or temporary change:

- `matches_official_correction = true` and `official_correction_date = effective_date` when `effective_date` is in `correction_dates`
- otherwise `matches_official_correction = false` and `official_correction_date = null`

If an official date `C` is `>= today`, `C <= last_nonempty_date`, and **no** persistent or temporary row has `effective_date = C`, that is normal (this route may be unaffected). The **job** writes `no_change_on_official_date` into `timetable_watch_meta.official_status_json`. No alert. The list endpoint only SELECTs that JSON and returns it as `official_dates`.

---

## 8. Detection

Primary method: per-train timelines over the whole scanned published horizon, comparing like with like (same weekday previous week, with special-day fallback). Revision detection is secondary.

Let `fp(D)` be this run’s fingerprint. Let `stored(D)` be the snapshot **before** this run overwrites it.

### 8.1 Per-train change starts

For each train number, walk eligible dates `D > today` that have a baseline. Compare that train on `D` with the same train on `baseline(D)`:

- different `(carrier, dep, dep_day, arr, arr_day)`, or added/removed → primary change
- same primary key, different category/platform/track → minor change

`effective_date` is the first observed date, pulled back up to 6 days to an earlier boundary date when this train did not run with the old times in between. That keeps a Sunday correction start together with weekday trains that first operate on Monday.

### 8.2 Classify and group

A train change is **temporary** when a later non-special operating day reverts to the pre-change primary key. `valid_to` is the day before that revert. It is **persistent** when the train does not revert before the next different state or the end of published data. Persistent rows use `valid_to = null`.

A change record groups trains that share the same `kind`, `effective_date`, `valid_to`, and significance. `30684` (`2027-01-10`..`2027-01-16`) and `33488` (`2027-01-10`..`2027-02-06`) are therefore separate temporary records. The 14 Mar correction stays one persistent record.

Drop revert echoes: after a temporary change, ignore that train's return to the pre-change key through `valid_to + 7 days`.

March example:

- Candidates 14–20 Mar (each differs from D-7). 21 Mar vs 14 Mar is identical, so 21 Mar is not a candidate.
- `F=2027-03-14`, `B=2027-03-07`, probe `2027-03-21`
- `fp(21 Mar)` differs from `fp(7 Mar)` → **persistent**, `effective_date=2027-03-14`

Temporary example (`30684` +2 min only 10–16 Jan):

- Candidates include 10–16 Jan (changed vs previous week) **and** 17–23 Jan (revert: D differs from D-7 because D-7 still has the temporary times)
- Classify the streak that starts at 10 Jan: probe 17 Jan matches 3 Jan → **temporary**, `valid_to=2027-01-16`
- **Drop revert echoes:** after accepting a temporary change with `valid_to=T`, ignore candidate dates in `(T, T+7]`

A persistent change’s `valid_to`:

- `null` if no later persistent change exists before the end of published data
- otherwise the day before the next persistent `effective_date`

Representative diff stored on the row: compare the first Monday–Friday non-holiday date in `[effective_date, effective_date+6]` with its baseline. If the group has no such weekday, use `effective_date`. If that weekday representative diff is empty because the change is weekend-only, fall back to `effective_date`. Counts (`changed`, `added`, `removed`, `minor`) come from that representative diff. Document in comments that weekend days in the same period may show a slightly lower `changed` count (March: 27 vs 30).

`compared_with_date` = baseline of the representative date.

### 8.3 first_seen_at

On first insert of a change identity `(kind, effective_date, signature)`:

- `first_seen_at` = now
- `days_ahead_when_first_seen` = `(effective_date - today).days`

Later runs that see the same identity **must keep** the original `first_seen_at` and `days_ahead_when_first_seen`. That is the “how far ahead” metric. March first seen on 2026-12-30 → `74`.

If the signature changes because PLK edited the correction, insert a **new** row with a new `first_seen_at`. Keep the old row.

### 8.4 Minor-only rows

If a date has a minor-only diff vs baseline, and it is the first date of a minor streak, store `kind=persistent` or `temporary` using the same persistence test on the minor fingerprint equality, with `significant=0`. Default endpoints hide these unless `include_minor=true`.

### 8.5 Revision (secondary)

For each scanned date `D` that already had `stored(D)`:

- if hashes equal: no revision
- if hashes differ and primary+minor diff is non-empty: D is a revision date

Group consecutive revision dates with the **same** diff signature. Insert `kind=revision`, `effective_date` = first date of the group, `valid_to` = last date of the group, `compared_with_date` = NULL.

Revisions do not replace boundary rows. Default `/next` ignores revisions. The list endpoint returns revisions only when `include_revisions=true`.

### 8.6 Next annual timetable

When any scanned date `D >= next_annual_start` first has a non-empty fingerprint:

- insert `kind=next_annual_timetable_published`
- `effective_date` = earliest such D
- `valid_to` = null
- counts 0, `trains` empty
- `matches_official_correction` = true if `effective_date == next_annual_start`, else false
- unique on `(kind, effective_date)`

Until then, empty dates after `published_until` are silent.

### 8.7 What Phase 1 does not do

- No HA POST
- No first-run digest
- No `applied` confirmation row (on the effective date the change still appears in the list with `days_until=0` until the next day)

---

## 9. SQLite schema

File: `PLK_LOG_DB_PATH`. Keep `plk_logs`. The job creates the new tables. The endpoint reader may `CREATE TABLE IF NOT EXISTS` only so a missing table becomes 503 stale instead of 500; it still must not read `timetable_snapshots`.

### 9.1 `timetable_snapshots`

```sql
CREATE TABLE IF NOT EXISTS timetable_snapshots (
    service_date TEXT PRIMARY KEY,
    fetched_at INTEGER NOT NULL,
    fingerprint_json TEXT NOT NULL,
    fingerprint_hash TEXT NOT NULL,
    prev_fetched_at INTEGER,
    prev_fingerprint_json TEXT,
    prev_fingerprint_hash TEXT
);
```

Write rule: insert; or if hash unchanged update `fetched_at`; or if hash changed copy current → `prev_*` and store the new current. Revision detection reads the row before this update.

Prune after success: `service_date < today - 21 days`. Do not prune `timetable_changes`.

### 9.2 `timetable_changes`

```sql
CREATE TABLE IF NOT EXISTS timetable_changes (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    valid_to TEXT,
    compared_with_date TEXT,
    significant INTEGER NOT NULL,
    changed_count INTEGER NOT NULL,
    added_count INTEGER NOT NULL,
    removed_count INTEGER NOT NULL,
    minor_count INTEGER NOT NULL,
    details_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    matches_official_correction INTEGER NOT NULL,
    official_correction_date TEXT,
    first_seen_at INTEGER NOT NULL,
    days_ahead_when_first_seen INTEGER NOT NULL,
    UNIQUE (kind, effective_date, signature)
);
```

`kind` is `persistent` | `temporary` | `revision` | `next_annual_timetable_published`. Every API change object includes this field.

`details_json` holds the precomputed `trains` list the HTTP API returns. Counts and official flags live in columns so the endpoint does not recompute them.

`INSERT OR IGNORE` on the UNIQUE key. On ignore, do not change `first_seen_at`. After insert, recompute `valid_to` for persistent rows as in §8.2 (updating `valid_to` on an existing row is allowed).

Index: `(kind, effective_date)`.

Phase 2 may add `notified_at INTEGER`. Phase 1 schema does not need it.

### 9.3 `timetable_watch_meta`

```sql
CREATE TABLE IF NOT EXISTS timetable_watch_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_success_at INTEGER,
    last_attempt_at INTEGER,
    last_nonempty_date TEXT,
    official_status_json TEXT
);
```

`official_status_json` is an array of `{ "date", "status" }` where `status` is `change_detected` | `no_change_on_official_date` | `outside_horizon`. The job writes one entry per official correction date. `outside_horizon` is used when `last_nonempty_date` is missing or the official date is after `last_nonempty_date`.

### 9.4 SQLite must still not

- store departures responses or operations payloads
- answer `/api/v1/departures` from snapshots
- fail the live API when `plk_logs` writes fail (unchanged)
- treat a failed **job** snapshot commit as success (exit `1`)
- let HTTP handlers read `timetable_snapshots` or recompute diffs

---

## 10. HTTP API (Phase 1)

JSON, snake_case, no `{ "data": ... }` wrapper. No `PLK_API_KEY` required.

### 10.0 Precompute rule (handlers)

The daily job is the only place that scans PLK, fingerprints dates, diffs, groups, classifies persistent vs temporary, computes `valid_to`, and matches the official calendar. It writes final rows to `timetable_changes` and meta (`last_success_at`, `official_status_json`).

Each HTTP handler may only:

1. Read `timetable_watch_meta` (staleness + `last_checked_at` + `official_dates`).
2. `SELECT` matching `timetable_changes` rows.
3. Serialize those columns / `details_json` to JSON.
4. Compute `days_until = (effective_date - today).days` and format stored epochs as Warsaw ISO-8601.

Handlers must **not**:

- call PKP PLK
- read `timetable_snapshots`
- rebuild fingerprints or diffs
- read `app/data/plk_corrections.json`
- recompute counts, `kind`, `valid_to`, train lists, or official-match flags

If a response field is not a trivial derivation of `today` or a timestamp format, it must already be stored on the row or in meta.

Stale rule for **both** endpoints: `503` `{"error": "timetable_watch_stale"}` when the DB/meta/`last_success_at` is missing, or `now - last_success_at > TIMETABLE_STALE_AFTER_HOURS * 3600`, or SQLite read fails. Same justification as before: v1 already uses 503 + `error` for unusable payloads; clients can fail closed; old countdowns must not look live.

`GET /health` stays unchanged.

Clock: `Europe/Warsaw`. Tests freeze now.

### 10.1 Query flags (both endpoints)

Simpler than a `kind=` filter: keep boolean flags.

| Name | Default | Meaning |
| --- | --- | --- |
| `include_temporary` | `true` | Include `kind=temporary`. Set `false` to hide them. |
| `include_minor` | `false` | Include `significant=0` rows (category/platform/track-only differences). |
| `include_revisions` | `false` | List endpoint only. Include `kind=revision`. Ignored by `/next`. |

Invalid bool → `422`.

Default filter (list and `/next`):

```
kind IN ('persistent', 'temporary', 'next_annual_timetable_published')
AND significant = 1
AND (
  effective_date > today
  OR (effective_date = today AND first_seen_at is before today)
)
```

When `include_temporary=false`, drop `temporary` from the `kind` list.
When `include_minor=true`, drop the `significant = 1` clause.
When `include_revisions=true` on the list endpoint, also allow `kind=revision` with `effective_date >= today`.

`/next` returns the matching row with the smallest `effective_date`, then smallest `id`. It returns a change dated today only when that row was first seen before today.

### 10.2 Change object

Used as each list item and as the `/next` body (plus `last_checked_at` on `/next`). **`kind` is always present.**

Persistent example (14 Mar 2027 correction):

```json
{
  "effective_date": "2027-03-14",
  "valid_to": null,
  "days_until": 74,
  "kind": "persistent",
  "changed": 30,
  "added": 0,
  "removed": 0,
  "minor": 0,
  "significant": true,
  "matches_official_correction": true,
  "official_correction_date": "2027-03-14",
  "first_seen_at": "2026-12-30T07:30:12+01:00",
  "days_ahead_when_first_seen": 74,
  "compared_with_date": "2027-03-08",
  "trains": [
    {
      "train_number": "33488",
      "before": {"departure": "22:36", "arrival": "23:04"},
      "after": {"departure": "23:06", "arrival": "23:34"},
      "dep_delta_min": 30,
      "arr_delta_min": 30
    },
    {
      "train_number": "33282",
      "before": {"departure": "17:10", "arrival": "17:38"},
      "after": {"departure": "16:53", "arrival": "17:21"},
      "dep_delta_min": -17,
      "arr_delta_min": -17
    }
  ]
}
```

Temporary example (`30684`, +2 min arrival, 10–16 Jan 2027). Arrival clocks are a shape example; a live run stores whatever PLK returns:

```json
{
  "effective_date": "2027-01-10",
  "valid_to": "2027-01-16",
  "days_until": 11,
  "kind": "temporary",
  "changed": 1,
  "added": 0,
  "removed": 0,
  "minor": 0,
  "significant": false,
  "matches_official_correction": false,
  "official_correction_date": null,
  "first_seen_at": "2026-12-30T07:30:12+01:00",
  "days_ahead_when_first_seen": 11,
  "compared_with_date": "2027-01-03",
  "trains": [
    {
      "train_number": "30684",
      "before": {"departure": "18:12", "arrival": "18:40"},
      "after": {"departure": "18:12", "arrival": "18:42"},
      "dep_delta_min": 0,
      "arr_delta_min": 2
    }
  ]
}
```

A 1-train temporary edit is `significant: false` under the default `N=3` rule, so the default endpoints hide it unless `include_minor=true`. The default list still returns **significant** temporary changes (`include_temporary` defaults to true). Tests that need the 30684 row on the default list should either set `TIMETABLE_SIGNIFICANT_CHANGED=1` or call `include_minor=true`.

`trains` is copied from precomputed `details_json`. `next_annual_timetable_published` uses `trains: []` and still includes `kind`.

### 10.3 `GET /api/v1/timetable-changes`

`200`:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "last_checked_at": "2026-12-30T07:30:12+01:00",
  "changes": [
    {
      "effective_date": "2027-01-10",
      "valid_to": "2027-01-16",
      "days_until": 11,
      "kind": "temporary",
      "changed": 1,
      "added": 0,
      "removed": 0,
      "minor": 0,
      "significant": false,
      "matches_official_correction": false,
      "official_correction_date": null,
      "first_seen_at": "2026-12-30T07:30:12+01:00",
      "days_ahead_when_first_seen": 11,
      "compared_with_date": "2027-01-03",
      "trains": [
        {
          "train_number": "30684",
          "before": {"departure": "18:12", "arrival": "18:40"},
          "after": {"departure": "18:12", "arrival": "18:42"},
          "dep_delta_min": 0,
          "arr_delta_min": 2
        }
      ]
    },
    {
      "effective_date": "2027-03-14",
      "valid_to": null,
      "days_until": 74,
      "kind": "persistent",
      "changed": 30,
      "added": 0,
      "removed": 0,
      "minor": 0,
      "significant": true,
      "matches_official_correction": true,
      "official_correction_date": "2027-03-14",
      "first_seen_at": "2026-12-30T07:30:12+01:00",
      "days_ahead_when_first_seen": 74,
      "compared_with_date": "2027-03-08",
      "trains": [
        {
          "train_number": "33488",
          "before": {"departure": "22:36", "arrival": "23:04"},
          "after": {"departure": "23:06", "arrival": "23:34"},
          "dep_delta_min": 30,
          "arr_delta_min": 30
        }
      ]
    }
  ],
  "official_dates": [
    {"date": "2027-03-14", "status": "change_detected"},
    {"date": "2027-06-13", "status": "no_change_on_official_date"}
  ]
}
```

The January object appears on the default list only when it is significant, or when `include_minor=true`. It is shown here so the temporary shape is documented.

`changes` sorted by `effective_date` ascending, then `id`. Empty list is still `200` with `"changes": []`.

`official_dates` is the precomputed `official_status_json` from meta. The handler does not load the corrections file.

### 10.4 `GET /api/v1/timetable-changes/next`

Return only the nearest change using the same filters as §10.1 (default: significant persistent + temporary + next-annual). A row dated today is eligible only when it was first seen before today.

When a nearest change exists, `200` body = change object plus `"last_checked_at"`. On 2026-12-30 the nearest default significant change is the January temporary row if it is significant; otherwise the 14 Mar persistent row. `/next` uses the same significance rules as the list.

When none:

```json
{
  "effective_date": null,
  "last_checked_at": "2026-12-30T07:30:12+01:00"
}
```

---

## 11. systemd & LXC (Phase 1)

Same user, env file, and `StateDirectory=pkp-api` as the API. LXC timezone `Europe/Warsaw`.

### 11.1 Service

```
[Unit]
Description=PKP timetable watch (oneshot)
After=network-online.target
Wants=network-online.target

[Service]
Type=oneshot
User=pkp-api
Group=pkp-api
WorkingDirectory=/opt/pkp-api
EnvironmentFile=/etc/pkp-api.env
Environment=PYTHONUNBUFFERED=1
ExecStart=/opt/pkp-api/.venv/bin/python -m app.timetable_watch
NoNewPrivileges=true
PrivateTmp=true
ProtectSystem=strict
ProtectHome=true
StateDirectory=pkp-api
```

### 11.2 Timer

```
[Unit]
Description=Daily PKP timetable watch

[Timer]
OnCalendar=*-*-* 07:30:00
Persistent=true
Unit=pkp-api-timetable-watch.service

[Install]
WantedBy=timers.target
```

### 11.3 deploy.sh

After the existing API install/restart/health check: install both units, `daemon-reload`, `systemctl enable --now pkp-api-timetable-watch.timer`. Do not start the oneshot on every deploy. Do not print `/etc/pkp-api.env`.

### 11.4 docs/deploy-lxc.md

Document the timer, Phase 1 env vars, `journalctl -u pkp-api-timetable-watch.service`, manual `systemctl start`, sqlite3 inspection of the new tables, and:

```
curl -sS http://<lxc-ip>:8000/api/v1/timetable-changes
curl -sS http://<lxc-ip>:8000/api/v1/timetable-changes/next
```

Phase 2 later adds HA egress and `HA_WEBHOOK_URL`.

---

## 12. Phase 2 — Home Assistant push (optional)

Implement only after Phase 1 is done. Keep this design.

- POST JSON to `HA_WEBHOOK_URL` with `HA_TIMEOUT_SECONDS` default `5`. If unset: skip, log info.
- Never log the URL. Success = HTTP 2xx, then set `notified_at`. Failure: leave NULL, retry next run, job still exits `0`.
- Payload: `{title, message, effective_date, kind, changed, added, removed, url?}`.
- Polish message example: `Od 14.03 zmiana rozkładu Staniątki→Kraków: 30 pociągów zmienia godziny`.
- Push significant persistent changes and `next_annual_timetable_published`. Temporary/minor only if explicitly enabled.
- First successful Phase 2 run: one digest of currently known significant persistent changes, not one alert per row.
- Example HA automation: webhook trigger, `local_only: true`, `notify.mobile_app_<phone>` using `trigger.json.title` / `trigger.json.message`.

Phase 2 tests: webhook called once; unset URL → no call; first-run digest; dedupe on second run.

---

## 13. Integration tests (Phase 1)

`pytest` + `respx`. Stub only PKP HTTP. Freeze Warsaw today to `2026-12-30T07:30:00+01:00` unless a case needs another day. Temp `PLK_LOG_DB_PATH`. `PLK_API_KEY=test-key`.

**Build fixtures programmatically.** Do not commit huge real PLK JSON. A helper creates direct Staniątki→Kraków routes with `operatingDates`, clocks, carrier, category. A March helper builds ~41 weekday trains (42 on Friday with one `dep_day=1`), ~37 weekend trains, identical weeks before 14 Mar, and from 14 Mar shifts 30 weekday trains (27 on weekend), including `33488` `22:36`→`23:06` and `33282` 17 minutes earlier.

The stub must answer every 31-day range the scanner requests, including lookback and the next-annual probe. Assert `X-API-Key`, `user_agent='timetable-watch'`, and that the key never appears in logs or responses.

### 13.1 Job

1. **No change** — identical same-weekday diagrams through the published end; probe empty. No persistent row. Snapshots stored. Exit `0`.
2. **March boundary** — weeks before 14 Mar identical; from 14 Mar the weekday representative diff has `changed=30`. One `persistent` row, `effective_date=2027-03-14`, `valid_to=null`, `matches_official_correction=true`, `days_ahead_when_first_seen=74`. Must not create one row per day.
3. **Temporary revert** — one train +2 min only 10–16 Jan, then back. One `temporary` row, `effective_date=2027-01-10`, `valid_to=2027-01-16`. The 17–23 Jan revert echo must not become a second change.
4. **Holiday in the window** — 1 Jan 2027 (and D-7 = 25 Dec 2026) use a holiday train count. No change row whose `effective_date` is 1 Jan. 8 Jan vs fallback baseline is not flagged solely because 1 Jan was a holiday.
5. **Empty range ends the scan** — after the last non-empty date, the next fully empty 31-day range stops further forward fetches (except the explicit next-annual probe if still needed).
6. **Next annual appears on a later run** — first run: probe empty, no annual row. Second run: probe returns trains on 2027-12-12. One `next_annual_timetable_published` row.
7. **Official match false** — an ad-hoc persistent change on a non-official date gets `matches_official_correction=false`.
8. **Official date with no route change** — horizon covers 2027-06-13, diagrams unchanged that week. Meta/list status `no_change_on_official_date`. No change row for that date.
9. **Revision** — second run changes one future date vs its stored fingerprint. `prev_fingerprint_hash` set; one `revision` row.
10. **Dedupe / first_seen preserved** — second identical run inserts no new row and does not change `first_seen_at`.
11. **Quota skip** — `daily_remaining=50` → exit `0`, no PLK call.
12. **Fetch failure** — 429 on a later range → exit `1`, previous snapshots unchanged.

### 13.2 Endpoints

1. After the March fixture job: `GET /api/v1/timetable-changes` lists the 14 Mar persistent change with `kind=persistent` and `valid_to=null`; `/next` returns that change with `changed=30`, `days_until=74`, trains including `33488` and `33282` shape, Warsaw `last_checked_at`. Every change object includes `kind`. No PLK call.
2. After a fixture that also stores the 30684 temporary row: with `include_minor=true` (or `TIMETABLE_SIGNIFICANT_CHANGED=1`) the list contains both the temporary `2027-01-10`..`2027-01-16` object (`kind=temporary`, `arr_delta_min=2`) and the March persistent object. Default `include_temporary` is true, so a **significant** temporary row appears without an extra flag. `include_temporary=false` hides temporary rows.
3. `/next` returns only the nearest row with `effective_date >= today`. Seed a persistent row with `effective_date` yesterday and another with a future date: `/next` returns the future row, not the already-started one. If every remaining row has `effective_date < today`, `/next` is `200` with `effective_date: null`.
4. No changes: list `changes: []`; `/next` `effective_date: null`.
5. Never ran / stale > 48 h: both endpoints `503` `{"error":"timetable_watch_stale"}`.
6. Default hides minor (`include_minor=false`); `include_minor=true` reveals them.
7. `include_minor=maybe` → `422`.
8. **Precompute / snapshots unused:** insert ready-to-serve `timetable_changes` + `timetable_watch_meta` rows only. Leave `timetable_snapshots` empty or drop that table. Both endpoints return the stored March/temporary payloads, compute only `days_until` / timestamp format, and make **zero** PLK calls.
9. Existing `/api/v1/departures` tests still pass and still hit live PLK stubs.

---

## 14. Phase 1 implementation order

1. Config, `.env.example`, `app/data/plk_corrections.json`
2. `holidays.py`, schedules-only fetch, `timetable.py`, `timetable_watch.py`
3. Both FastAPI routes
4. Tests in §13; keep existing tests green
5. systemd units, `deploy.sh`, docs, README, AGENTS.md layout
6. `uv run pytest`
7. Manual checklist when a real key is available

Do not implement §12 in the Phase 1 change.

---

## 15. Manual verification (Phase 1)

- [ ] `uv run pytest` passes
- [ ] `uv run python -m app.timetable_watch` exits `0` and logs ~12–14 schedules fetches covering the published year plus the next-annual probe
- [ ] sqlite shows snapshots through the last published date, `last_success_at` set, `user_agent=timetable-watch`
- [ ] If 14 Mar 2027 is still in the future, one persistent row exists with that date, `changed_count` near 30 on the representative weekday, `matches_official_correction=1`, and `days_ahead_when_first_seen` equals days from the run date to 14 Mar
- [ ] Second run preserves `first_seen_at`
- [ ] curl both endpoints; confirm payloads come from SQLite with the API process making no PLK call for those URLs
- [ ] `/api/v1/departures?limit=1` still returns live data
- [ ] LXC timer listed; secrets absent from git

Phase 1 is done when tests pass, both endpoints match §10, the job scans the published horizon, the timer is installed, and departures remain uncached live fetches.

---

## 16. Out of scope

- Reverse direction, other station pairs, Kraków Zabłocie
- Scraping PLK/carrier HTML for announcements (the JSON calendar is a static cross-check)
- Firmware / OTA. Drawing the countdown on the Inkplate is specified in [`docs/inkplate-change-table-plan.md`](inkplate-change-table-plan.md). The watch job and the two timetable endpoints stay unchanged.
- `/api/v1/data-version` as a detector
- Caching snapshots onto `/api/v1/departures`
- Authenticating this API
- Renaming `plk_logs.db`
- Phase 2 HA, unless a later change explicitly asks for it

---

## 17. Local commands (Phase 1)

```
uv sync
uv run pytest
uv run python -m app.timetable_watch
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
curl -sS http://127.0.0.1:8000/api/v1/timetable-changes
curl -sS http://127.0.0.1:8000/api/v1/timetable-changes/next
curl -sS "http://127.0.0.1:8000/api/v1/timetable-changes?include_temporary=false"
curl -sS "http://127.0.0.1:8000/api/v1/timetable-changes?include_minor=true"
```
