# Timetable changes — Cursor implementation plan

This document is the executable specification for detecting PKP planned-timetable changes on **Staniątki → Kraków Główny**, storing them in SQLite, notifying Home Assistant, and exposing `GET /api/v1/timetable-changes/next`. Implement it as written.

It extends the live v1 service described in [`docs/api-plan.md`](api-plan.md) and deployed as in [`docs/deploy-lxc.md`](deploy-lxc.md). The live `/api/v1/departures` contract does **not** change: every departures request still fetches PKP PLK live. SQLite gains timetable **snapshots for monitoring only**. Those snapshots must never be served as departures.

Verified against PKP PLK OpenAPI `v1.4.2` (`https://pdp-api.plk-sa.pl/swagger/v1/swagger.json`) and live schedules on 2026-12-30.

This planning change adds only this file and a pointer in `AGENTS.md`. Application code, deploy units, tests, `.env.example`, `README.md`, and `docs/deploy-lxc.md` are updated in the later implementation change.

---

## 1. Goal & scope

Detect **upcoming** and **already-applied** changes of the planned timetable for the existing route, push a short Polish notification to Home Assistant, and let LAN clients (Inkplate, HA, curl) read the nearest upcoming change from SQLite.

Hard scope:

- Route: Staniątki (`stationId=79632`) → Kraków Główny (`stationId=80416`) only, direct trains only. Same four directness checks as `docs/api-plan.md` §5.2.
- Timezone: `Europe/Warsaw`. “Today” is the Warsaw calendar date.
- Stack: existing Python 3.12, FastAPI, uvicorn, uv, stdlib `sqlite3`, `httpx`, `zoneinfo`. No new runtime dependency.
- Daily job: `uv run python -m app.timetable_watch` (systemd oneshot + timer on the LXC).
- HTTP: one new read-only endpoint on the existing FastAPI app. It reads SQLite only and never calls PKP PLK.
- Push: optional HTTP POST to a Home Assistant webhook.
- Keep the codebase flat. No ORM, no repository/service/factory layers, no extra packages.

Quota reminder: Basic keys share **100 requests/hour** and **1000/day** with the live departures API. A successful watch run costs **3** `GET /api/v1/schedules` calls. Do not call `/api/v1/operations` from this job.

### 1.1 Research facts the algorithm must respect

- `GET /api/v1/schedules?fromStations=79632&toStations=80416&dateFrom=&dateTo=&fullRoute=false&dictionaries=false` returns the planned timetable. Maximum span is **31 days** per query (`dateTo` max 31 dni).
- Planned data currently exists through **2027-12-11** (end of annual timetable 2026/27). Dates beyond that return HTTP 200 with **0 routes**.
- Each route has `operatingDates` (restricted to the requested range) and stops with planned times.
- Train identity for matching: **train number** (+ carrier). `orderId` / route ids are **not** stable across corrections. `scheduleId` is the annual timetable (2027), not a per-correction id.
- `GET /api/v1/data-version` field `schedulesVersion` is a **global** cache GUID. It changes when any planned data anywhere is updated. It may be used only as an optional cheap trigger, **never** as the decision that this route changed. This plan does **not** call `/api/v1/data-version` (saves a quota unit; the daily 3-range fetch is the source of truth).
- Typical counts: weekday ~41 trains, Friday ~42 (a train just after midnight), weekend ~37. Holidays differ (1 Jan 2027: 37, 6 Jan 2027: 36). Counting trains alone misses a correction that keeps the same numbers.
- Already visible on 2026-12-30:
  - March 2027 correction, effective **Sunday 14 Mar 2027**: 17 Mar vs 10 Mar → **30 of 41** trains change planned times, same train numbers and same count.
  - Small: `33488` arrival `23:04` → `23:18` from 10 Jan.
  - Small: `30684` +2 min only 10–16 Jan.
  - Small: `33052` category `K7` → `K7P` only (category-only; minor).
- Official correction dates 2026/27 (PLK Regulamin sieci zał. 5.2): **14 Mar, 13 Jun, 29 Aug, 24 Oct 2027**; next annual timetable **12 Dec 2027**. PLK publishes on the website 21 days before. Changes start on Sundays, but ad-hoc local changes happen in between. Do **not** hard-code those correction dates as the detector; they are documentation. Detection is data-driven. The official dates are useful in the manual checklist.

### 1.2 Decisions locked by this plan

| Topic | Decision |
| --- | --- |
| SQLite file | Same file as today: `PLK_LOG_DB_PATH` (production `/var/lib/pkp-api/plk_logs.db`). New tables in that file. Do **not** rename the file or the env var in this change. |
| Snapshot retention | **Latest + previous** fingerprint per `service_date`. Enough for revision detection. No full history table. |
| Stale / never-ran endpoint | HTTP **503** `{"error": "timetable_watch_stale"}`. See §8.4. |
| `data-version` | Not used. |
| Push of minor changes | Never, including when `TIMETABLE_NOTIFY_MINOR=false` (the default). Optional env can enable minor pushes later; default stays off. |
| First run | One digest notification, not one alert per change. |
| `/api/v1/departures` | Unchanged. No `stale` field. No reading of timetable snapshots. |

Rename concern (do not act on it now): `plk_logs.db` will hold more than the call log. A later rename to e.g. `pkp-api.db` would need an LXC file move, env update, and a deploy note. Keep the current path so existing installs keep working.

---

## 2. Proposed file layout

Add or edit only what this table lists. Keep one responsibility per file.

| Path | Responsibility |
| --- | --- |
| `app/config.py` | Add the new env vars in §3. Keep `load_settings()` / frozen `Settings`. |
| `app/plk_client.py` | Reuse `fetch_schedules`. Add a small helper that opens one `httpx.AsyncClient` and fetches **schedules only** (no operations) with a caller-supplied timeout and `user_agent`. |
| `app/plk_logs.py` | Unchanged call-log writer. Job reuses `record_plk_log` through the client. |
| `app/holidays.py` | Polish public-holiday predicate for a `date` (fixed dates + Easter computus). Pure functions. |
| `app/timetable.py` | Expand routes to per-date fingerprints, hash, diff, group, significance, Polish message text, SQLite schema + reads/writes for the new tables. |
| `app/timetable_watch.py` | CLI entrypoint (`python -m app.timetable_watch`): quota gate, 3-range fetch, detect, persist, notify, exit code. |
| `app/main.py` | Register `GET /api/v1/timetable-changes/next`. Do not call PLK from this handler. |
| `tests/test_timetable_watch.py` | Integration tests for the job (stub PLK + stub HA). |
| `tests/test_timetable_changes_api.py` | Integration tests for the new HTTP endpoint. |
| `deploy/pkp-api-timetable-watch.service` | systemd oneshot. |
| `deploy/pkp-api-timetable-watch.timer` | Daily 07:30 timer, `Persistent=true`. |
| `deploy/deploy.sh` | Install both units, `daemon-reload`, `enable --now` the timer. |
| `docs/deploy-lxc.md` | Document the timer, env vars, logs, manual run. |
| `docs/api-plan.md` | Short cross-link: SQLite also stores timetable snapshots; departures stay live. Do not rewrite the v1 departures contract. |
| `.env.example` | Placeholder / default lines for the new vars. `HA_WEBHOOK_URL` empty. |
| `README.md` | Local job command + curl of the new endpoint. |
| `AGENTS.md` | Already pointed at this plan in the planning PR; keep the layout list in sync when the new files exist. |
| `Dockerfile` / `docker-compose.yml` | Image already copies `app/`. No second container. Document that the job is a host/LXC timer, not the API process. Optional: compose volume already persists `./data`. |

Do **not** add `requirements.txt`, an ORM, `app/services/`, or a second SQLite file.

`python -m app.timetable_watch` requires `app/timetable_watch.py` to run `main()` under `if __name__ == "__main__"`.

---

## 3. Configuration & environment variables

Read at process start, same style as today (`os.environ`, strip, defaults). Support the existing `.env` / `/etc/pkp-api.env` files.

Existing vars stay as in `docs/api-plan.md` §3. New vars:

| Variable | Required | Default | Notes |
| --- | --- | --- | --- |
| `HA_WEBHOOK_URL` | no | empty | Full webhook URL. Secret. If missing or blank, skip push and log info. Never log, print, or commit the value. |
| `HA_TIMEOUT_SECONDS` | no | `5.0` | `httpx` timeout for the HA POST. |
| `TIMETABLE_WATCH_TIMEOUT_SECONDS` | no | `20.0` | Per schedules request in the job. Larger than the live API’s 8 s because a 31-day payload is bigger. |
| `TIMETABLE_HORIZON_DAYS` | no | `93` | Inclusive day count: `today .. today+92`. Must stay 93 unless the 31-day chunking in §5 is updated with it. |
| `TIMETABLE_MIN_DAILY_REMAINING` | no | `100` | Skip the run when last known `plk_logs.daily_remaining` is **strictly less** than this. |
| `TIMETABLE_SIGNIFICANT_CHANGED` | no | `3` | Push / default endpoint “significant” when `changed >= N` **or** `added > 0` **or** `removed > 0`. |
| `TIMETABLE_NOTIFY_MINOR` | no | `false` | If `true`, also POST HA for stored minor upcoming/revision rows. Default `false`. |
| `TIMETABLE_STALE_AFTER_HOURS` | no | `48` | Endpoint returns 503 when last **successful** watch is older than this, or missing. |
| `TIMETABLE_PUBLISHED_UNTIL` | no | `2027-12-11` | Last date of the currently published annual timetable (`YYYY-MM-DD`). Dates after this may be empty until PLK publishes the next annual timetable. |
| `TIMETABLE_PUBLIC_URL` | no | empty | Optional absolute URL copied into the HA payload field `url` (example: `http://192.168.1.10:8000/api/v1/timetable-changes/next`). Omit `url` from JSON when blank. |

Boolean env parsing: treat `1`, `true`, `yes`, `on` (case-insensitive) as true; anything else, including blank, as false.

`.env.example` additions (placeholders / defaults only):

```
HA_WEBHOOK_URL=
HA_TIMEOUT_SECONDS=5.0
TIMETABLE_WATCH_TIMEOUT_SECONDS=20.0
TIMETABLE_HORIZON_DAYS=93
TIMETABLE_MIN_DAILY_REMAINING=100
TIMETABLE_SIGNIFICANT_CHANGED=3
TIMETABLE_NOTIFY_MINOR=false
TIMETABLE_STALE_AFTER_HOURS=48
TIMETABLE_PUBLISHED_UNTIL=2027-12-11
TIMETABLE_PUBLIC_URL=
```

Rules:

- Missing `PLK_API_KEY`: the **job** logs an error and exits `1`. It must not call PLK. The HTTP endpoint does **not** require the key (it never calls PLK).
- Missing `HA_WEBHOOK_URL` does not fail the job.
- Never include `PLK_API_KEY` or `HA_WEBHOOK_URL` in logs, exception messages, HA payloads, HTTP responses, or test snapshots. Tests may assert that `"test-key"` and a fake webhook URL path token do not appear in logs.

---

## 4. CLI job

### 4.1 Invocation

```
uv run python -m app.timetable_watch
```

Production `ExecStart`:

```
/opt/pkp-api/.venv/bin/python -m app.timetable_watch
```

Working directory `/opt/pkp-api`. Environment from `/etc/pkp-api.env`. User `pkp-api`. The process is oneshot: it runs, writes SQLite, maybe POSTs HA, and exits.

Log to stderr/stdout with the existing `pkp_api` logger (INFO). systemd captures it in the journal.

### 4.2 Exit codes

| Code | When |
| --- | --- |
| `0` | Successful fetch + persist + detect. Also `0` when the run is **skipped** for low quota (warning log). Also `0` when HA is unset or HA POST fails after a successful persist (warning log; `notified_at` stays NULL). |
| `1` | Missing API key; any of the 3 schedule fetches fails (timeout, connection, non-2xx including 429, invalid JSON); SQLite error that prevents reading previous state or writing the new snapshots. |

On exit `1` after a failed fetch: **keep previous snapshots and change rows**. Do not bump `last_success_at`. Do not send an alert. systemd marks the oneshot failed.

Quota skip is success from systemd’s point of view so a busy departures day does not look like a broken timer. The warning must be obvious in the journal.

### 4.3 Run algorithm

Compute `today` in `Europe/Warsaw`. Horizon dates: `today + i` for `i` in `0 .. TIMETABLE_HORIZON_DAYS-1` (default 93 dates).

```
ensure new SQLite tables exist
if PLK_API_KEY missing:
    log error; exit 1

remaining = last non-null daily_remaining from plk_logs (ORDER BY id DESC)
if remaining is not NULL and remaining < TIMETABLE_MIN_DAILY_REMAINING:
    log warning "skip timetable watch: daily_remaining=… < …"
    exit 0

fetch 3 schedule ranges (user_agent "timetable-watch")
if any fetch fails:
    log error; exit 1   # previous DB rows unchanged

build fingerprint per horizon date
BEGIN IMMEDIATE
  detect revisions against stored current fingerprints
  write latest+previous snapshots for each horizon date
  detect upcoming (D vs D-7), group, insert new change rows
  detect applied for today
  detect annual-timetable appearance
  prune snapshots older than today-14
  set last_success_at / last_checked_at
COMMIT

notify HA for rows that need a push (see §7)
exit 0
```

Use one SQLite connection for the job. `PRAGMA busy_timeout=5000`. Create tables with `CREATE TABLE IF NOT EXISTS` (same pattern as `plk_logs`). The live API process may write `plk_logs` concurrently; keep transactions short.

`last_checked_at` is updated on every run that **starts detection after a successful fetch**, including a run that finds no changes. Quota skip does **not** update `last_checked_at` or `last_success_at`. A failed fetch does not update them either.

Store timestamps as Unix epoch seconds UTC (`int(time.time())`), same as `plk_logs.requested_at`. Convert to Warsaw ISO-8601 only when building HTTP JSON or HA text.

### 4.4 Concurrency with the API

The API and the job share the DB file. The endpoint is read-only. The job is the only writer of the new tables. `plk_logs` inserts from both processes are already one-row autocommit writes; leave that as is.

---

## 5. Fetch

### 5.1 Three ranges

Default horizon 93 days, 31-day maximum:

| Request | `dateFrom` | `dateTo` | Day count |
| --- | --- | --- | --- |
| 1 | `today` | `today+30` | 31 |
| 2 | `today+31` | `today+61` | 31 |
| 3 | `today+62` | `today+92` | 31 |

Query string, same station rules as v1:

```
GET {PLK_API_BASE_URL}/api/v1/schedules
  ?fromStations={FROM_STATION_ID}
  &toStations={TO_STATION_ID}
  &dateFrom={dateFrom}
  &dateTo={dateTo}
  &fullRoute=false
  &dictionaries=false
```

Header `X-API-Key`. Log each HTTP response through `record_plk_log(..., user_agent="timetable-watch")`. Timeouts and connection errors produce no log row (existing client behaviour).

Issue the three requests **sequentially**. If request 2 or 3 fails, discard the in-memory routes from earlier requests and exit `1`. Do not persist a partial horizon.

Concatenate `routes[]` from the three responses. A route whose `operatingDates` spans a chunk boundary appears in two responses; expansion in §6.1 is per date, so duplicates collapse when building that date’s fingerprint (same train number twice on one date: see §6.2).

Do **not** call `/api/v1/operations`.

### 5.2 Quota gate

```
SELECT daily_remaining FROM plk_logs
 WHERE daily_remaining IS NOT NULL
 ORDER BY id DESC
 LIMIT 1
```

- No row, or table missing: treat remaining as unknown and **proceed** (first install).
- Value `>= TIMETABLE_MIN_DAILY_REMAINING`: proceed.
- Value `< TIMETABLE_MIN_DAILY_REMAINING`: skip, exit `0`.

The threshold default `100` means: if the last observed remaining is already under 100, do not spend 3 more calls. After a skip, the live API may still run; the next morning’s timer tries again.

Also skip (exit `0`, warning) when the last known `hourly_remaining` is not NULL and is `< 3`. This is a small extra guard so the job does not immediately 429. If `hourly_remaining` is unknown, proceed.

### 5.3 Client helper

Add something equivalent to `fetch_schedules_only(settings, date_from, date_to, user_agent, timeout_seconds)` in `app/plk_client.py` that:

- builds `httpx.AsyncClient` with `X-API-Key` and the watch timeout,
- calls existing `fetch_schedules`,
- maps failures to `UpstreamError`.

The job may `asyncio.run(...)`. Do not reuse `fetch_upstream` (that also pulls operations).

---

## 6. Fingerprint, diff, grouping

### 6.1 Direct-train filter (same as departures)

Keep a route only when all are true:

1. `stations` contains `FROM_STATION_ID`.
2. `stations` contains `TO_STATION_ID`.
3. Staniątki stop has a parseable `departureTime`.
4. `from_stop.orderNumber < to_stop.orderNumber`.

Expand each kept route to one candidate per `operatingDates[]` entry that falls inside the horizon.

Reuse `parse_departure_clock` from `app/departures.py` for both `departureTime` and `arrivalTime` (same TimeSpan formats, including optional `1.` day prefix). Missing day offsets count as `0`.

### 6.2 Per-train fingerprint object

One object per surviving candidate:

| Field | Source | Format |
| --- | --- | --- |
| `train_number` | Staniątki `departureTrainNumber`, else route `nationalNumber`, else `""` | string |
| `carrier` | route `carrierCode`, else `""` | string |
| `category` | Staniątki `departureCommercialCategory`, else route `commercialCategorySymbol`, else `""` | string |
| `dep` | Staniątki `departureTime` | `"HH:MM"` |
| `dep_day` | Staniątki `departureDay`, default `0` | int |
| `arr` | Kraków Główny `arrivalTime` | `"HH:MM"` or `""` if missing |
| `arr_day` | Kraków Główny `arrivalDay`, default `0` | int |
| `platform` | Staniątki departure platform, honouring `platformVariants` for this operating date (same helper idea as departures) | string or `""` |
| `track` | Staniątki departure track, same variant rule | string or `""` |

Match key for diffing: **`train_number`**. If two candidates on the same date share a `train_number`, keep both in the list and, when matching, pair leftovers by `(train_number, carrier, dep, dep_day)`. Log a warning when a date has duplicate numbers. Do not use `orderId`.

Drop candidates with empty `train_number` after a warning; they cannot be matched stably.

### 6.3 Canonical fingerprint JSON and hash

A date fingerprint is a JSON array of train objects, sorted by:

1. `dep_day` ascending
2. `dep` ascending
3. `train_number` ascending
4. `carrier` ascending

Canonical encoding for hashing and for equality:

- UTF-8
- `json.dumps(..., ensure_ascii=False, separators=(",", ":"), sort_keys=True)`
- object keys sorted, no extra whitespace

`fingerprint_hash` = lowercase hex SHA-256 of that canonical string (`hashlib.sha256`).

Empty date (no surviving trains): fingerprint `[]`, hash of `[]`.

Store the canonical JSON in `fingerprint_json`.

### 6.4 Diff of two fingerprints

Input: `before` list, `after` list.

```
index trains by match key
added    = keys in after not in before
removed  = keys in before not in after
for each key in both:
    primary_changed if any of:
        carrier, dep, dep_day, arr, arr_day differ
    else minor_changed if any of:
        category, platform, track differ
    else unchanged
```

Primary comparison fields are exactly: `train_number` (identity) + `carrier` + `dep` + `dep_day` + `arr` + `arr_day`.

Category-only, platform-only, and track-only changes are **minor**. A minor change never increments `changed`. It increments `minor`.

Counts:

| Count | Meaning |
| --- | --- |
| `changed` | Number of matched trains with a primary change. |
| `added` | Trains only in `after`. |
| `removed` | Trains only in `before`. |
| `minor` | Matched trains with only category/platform/track differences. |

`details_json` shape (stored and reused by the endpoint):

```json
{
  "changed": [
    {
      "train_number": "33488",
      "before": {"departure": "22:36", "arrival": "23:04", "dep_day": 0, "arr_day": 0, "carrier": "KMŁ"},
      "after": {"departure": "22:36", "arrival": "23:18", "dep_day": 0, "arr_day": 0, "carrier": "KMŁ"}
    }
  ],
  "added": [
    {
      "train_number": "40999",
      "after": {"departure": "06:10", "arrival": "06:38", "dep_day": 0, "arr_day": 0, "carrier": "KMŁ"}
    }
  ],
  "removed": [
    {
      "train_number": "40111",
      "before": {"departure": "05:50", "arrival": "06:18", "dep_day": 0, "arr_day": 0, "carrier": "KMŁ"}
    }
  ],
  "minor": [
    {
      "train_number": "33052",
      "before": {"category": "K7", "platform": "1", "track": "2"},
      "after": {"category": "K7P", "platform": "1", "track": "2"}
    }
  ]
}
```

Sort `changed` / `added` / `removed` / `minor` by `train_number`. The HTTP `trains` array is built from `changed`, then `added`, then `removed` (see §8).

Diff signature used for grouping: canonical JSON of `{changed, added, removed, minor}` with the arrays above. Two dates have the **same diff** when their signatures are equal.

A diff is **empty** when `changed = added = removed = minor = 0`.

A diff is **primary-empty** when `changed = added = removed = 0` (minor may still be > 0).

### 6.5 Significance

A change row is **significant** when:

```
added > 0 OR removed > 0 OR changed >= TIMETABLE_SIGNIFICANT_CHANGED
```

Otherwise it is **minor** (includes 1–2 time changes, and category-only rows).

Default `N = 3`. The March correction (`changed = 30`) is significant. `33488` alone (`changed = 1`) is stored and visible with `include_minor=true`, and does not push.

`kind=annual` is always treated as significant for notify + default endpoint purposes (see §7.6).

### 6.6 Polish public holidays

Skip holiday dates so a Sunday/holiday diagram is not reported as a timetable correction.

A date is a Polish public holiday when it is any of:

Fixed (every year):

| Date | Name |
| --- | --- |
| 01-01 | Nowy Rok |
| 01-06 | Święto Trzech Króli |
| 05-01 | Święto Pracy |
| 05-03 | Święto Narodowe Trzeciego Maja |
| 08-15 | Wniebowzięcie NMP |
| 11-01 | Wszystkich Świętych |
| 11-11 | Narodowe Święto Niepodległości |
| 12-25 | Boże Narodzenie (pierwszy dzień) |
| 12-26 | Boże Narodzenie (drugi dzień) |

Easter-based (compute Western Easter Sunday with the Anonymous Gregorian computus; no extra dependency):

| Offset from Easter Sunday | Name |
| --- | --- |
| 0 | Niedziela Wielkanocna |
| +1 | Poniedziałek Wielkanocny |
| +49 | Zielone Świątki |
| +60 | Boże Ciało |

Include Easter Sunday and Pentecost because regional trains often run a holiday diagram even though those days are Sundays. The user-facing examples that must work: Easter Monday, Corpus Christi, 1 Jan, 6 Jan.

Computus (Anonymous Gregorian), input year `Y`, output month `M` and day `D` of Easter Sunday:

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

Sanity values for tests: Easter Sunday 2026-04-05, 2027-03-28. Corpus Christi 2027-05-27. Easter Monday 2027-03-29.

**Skip rules for upcoming comparison of date D vs D-7:**

- If `D` is a holiday: do not emit an upcoming diff for `D`.
- If `D-7` is a holiday: do not emit an upcoming diff for `D` (the baseline is a holiday diagram).

Holiday dates still get snapshots stored. Revisions (same date vs its previous fingerprint) still run on holidays: a PLK correction published on a holiday is real.

Why skip: 1 Jan 2027 has 37 trains vs a normal Friday ~42. Comparing 1 Jan with 25 Dec, or 8 Jan with 1 Jan, would look like a mass change. The skip removes those false positives. The cost is that a real correction whose first day is a holiday is reported on the next non-skipped date; official corrections start on Sundays, which are compared with the previous Sunday.

---

## 7. Detection

All detection uses fingerprints built from **this run’s fetch** plus SQLite state from earlier successful runs.

Let `fp(D)` be this run’s fingerprint for date `D`. Let `stored(D)` be the current snapshot row for `D` **before** this run overwrites it.

### 7.1 Revision (published future data changed)

For each horizon date `D`:

- If there is no `stored(D)`, this is the first observation of `D`. No revision.
- If `stored(D).fingerprint_hash == hash(fp(D))`, no revision.
- If the hashes differ, compute `diff(stored fingerprint, fp(D))`. If the diff is empty, no revision (hash mismatch should not happen if canonicalization is stable; if it does, log a warning and treat as no revision).
- If the diff is non-empty, `D` is a revision date.

Group consecutive revision dates that share the same diff signature. Holiday dates do **not** get a special skip here. A gap of one or more non-revision dates ends the group.

For each group:

- `kind = "revision"`
- `effective_date` = first date of the group
- `compared_with_date` = NULL (the baseline is the previous snapshot of those dates, not D-7)
- counts and `details_json` from the group’s diff (identical across the group)
- `significant` from §6.5
- `group_end_date` = last date of the group

A one-day ad-hoc change (example: `30684` +2 min only 10–16 Jan, when PLK updates those published dates) appears as a revision group covering 10–16 Jan if those dates were already snapshotted, **and** later as an upcoming D vs D-7 group. Both rows may exist. Notify according to §7.7; do not send two HA messages in the same run for the same `effective_date` + same signature if both revision and upcoming would fire — prefer **one** push: if an upcoming row with the same `effective_date` and same signature is inserted in this run, mark the revision row `notified_at` to the same value without a second POST, or skip inserting a duplicate notify. Simplest rule: **notify upcoming and annual first; notify a revision only when no upcoming/annual row in this run shares its `effective_date` and `details` signature.**

### 7.2 Upcoming (D vs D-7)

For each horizon date `D` where `D >= today`:

1. If `D` is a holiday or `D-7` is a holiday: skip `D`.
2. Baseline fingerprint:
   - If `D-7` is inside this run’s horizon, use `fp(D-7)`.
   - Else if `D-7 >= today-14` and a snapshot for `D-7` exists, use that stored current fingerprint (covers the first 7 horizon days, whose D-7 is before `today`).
   - Else skip `D` (no baseline). On a fresh install the first 7 dates often have no D-7 snapshot until the job has been running for a week. That is accepted. The March 2027 correction is far enough ahead that both 14 Mar and 7 Mar sit inside a 93-day horizon from late December 2026.
3. `diff(baseline, fp(D))`. If empty, `D` is unchanged.
4. If primary-empty and `minor > 0`, `D` is a minor upcoming date.
5. If primary counts are non-zero, `D` is a primary upcoming date.

Group consecutive **calendar** dates that:

- were not skipped, and
- have a non-empty diff, and
- share the same diff signature.

Holiday skips break consecutiveness: 13 Mar and 15 Mar are not consecutive if 14 Mar was skipped. That is intended.

For each group:

- `kind = "upcoming"`
- `effective_date` = first date of the group
- `compared_with_date` = `effective_date - 7 days`
- `group_end_date` = last date of the group
- counts / details / significant from the shared diff

Example, March 2027, job running in December 2026 / January 2027:

- 7 Mar and 14 Mar both in horizon, neither skipped (assume not holidays).
- 10 Mar vs 3 Mar: same diagram → no diff.
- 14 Mar vs 7 Mar: 30 trains change times → upcoming dates start.
- 15, 16, 17 Mar vs their D-7: same 30-train signature → one group.
- Result: **one** upcoming row, `effective_date = 2027-03-14`, `compared_with_date = 2027-03-07`, `changed = 30`.

Small January examples become their own groups with `changed = 1` (minor unless `N = 1`).

If a later run sees the same group still present, uniqueness in §9 prevents a second row and a second push.

If PLK edits the correction (the 30-train signature changes), the signature changes, a **new** upcoming row is inserted, and that new row may notify if significant.

### 7.3 Applied

After upcoming detection, emit at most one applied confirmation for **today**:

Emit `kind = "applied"` when **either**:

A. There exists a stored `upcoming` row with `effective_date = today` (significant or minor), **or**
B. Today is not skipped by the holiday rules, a baseline for `today-7` exists, and `diff(baseline, fp(today))` is non-empty.

Fields:

- `effective_date = today`
- `compared_with_date = today - 7 days` when B was used or the matching upcoming row has that value; otherwise copy from the upcoming row
- counts / details from the matching upcoming row if present, else from `diff(today-7, today)`
- `group_end_date = today` unless an upcoming row for today has a later `group_end_date`; then copy that end date

Uniqueness: one applied row per `effective_date` (see §9). A second run on the same day inserts nothing.

Do not emit applied on a holiday unless rule A matched an upcoming row whose `effective_date` is today (a correction that started on a holiday).

Applied notifications: push only when the applied row is significant (same HA rules as upcoming). Message uses the applied template in §10.

### 7.4 Empty dates

For each horizon date `D`:

- If `fp(D)` is empty **and** `D <= TIMETABLE_PUBLISHED_UNTIL`: log warning `empty timetable date {D} inside published horizon`. No alert. Do not treat this as “all trains removed” for upcoming detection; **skip upcoming comparison for that D** (and do not use an empty D as a D-7 baseline). Still store the empty snapshot so a later fill-in is a revision.
- If `fp(D)` is empty **and** `D > TIMETABLE_PUBLISHED_UNTIL`: expected. Next annual timetable is not published yet. No warning beyond a single INFO line for the run (`next annual timetable not in horizon` or `… still unpublished`).
- If `D > TIMETABLE_PUBLISHED_UNTIL` and `fp(D)` is **non-empty**: the next annual timetable has appeared. See §7.6.

### 7.5 First run

First run means: `timetable_watch_meta.last_success_at` is NULL **before** this run (no successful watch yet).

On first run:

- Persist snapshots and insert all detected change rows as usual.
- Do **not** POST one HA message per row.
- Build **one** digest of currently known **significant upcoming** changes with `effective_date >= today`, ordered by `effective_date`.
- If the digest list is empty, send nothing (INFO log).
- If HA is configured, POST one digest payload (§10.3). On success, set `notified_at` on every significant upcoming/revision/annual row that exists after this first run (so the next day does not replay them). On HA failure, leave those `notified_at` NULL and retry the digest on the next successful run while `first_digest_done` is still 0.
- Set `first_digest_done = 1` only after the digest was sent successfully **or** there was nothing to send **or** HA is unset. If HA is unset, still set `first_digest_done = 1` so a later webhook configuration does not dump a stale digest of old rows; those rows stay `notified_at` NULL and §7.7 will send them individually if they are still upcoming and significant.

### 7.6 Next annual timetable

`kind = "annual"`:

- Insert once when any horizon date `D > TIMETABLE_PUBLISHED_UNTIL` first has a non-empty fingerprint.
- `effective_date` = earliest such `D` in this run (normally `2027-12-12` once that date enters the horizon **and** PLK has published).
- `compared_with_date` = NULL
- `changed/added/removed/minor` = 0
- `details_json` = `{"published_from": "<effective_date>", "train_count": <n>}`
- `significant = 1`
- Unique on `(kind, effective_date)` so it notifies once.

Until that happens, empty dates after `TIMETABLE_PUBLISHED_UNTIL` are silent.

When the next annual timetable’s end date is known, the operator updates `TIMETABLE_PUBLISHED_UNTIL`. That env change is out of band; this job does not scrape PLK HTML.

### 7.7 What gets pushed (after first digest)

After `first_digest_done = 1`, on each successful run, consider rows with `notified_at IS NULL`:

Push a row when all are true:

- HA URL is set
- `kind` in (`upcoming`, `revision`, `applied`, `annual`)
- `significant = 1`, **or** `TIMETABLE_NOTIFY_MINOR=true`
- For `upcoming` and `revision`: `effective_date >= today` (do not push a change that already started; applied covers today)
- For `applied`: `effective_date = today` (the run that inserted it)
- Revision suppression rule in §7.1

Send **one POST per qualifying row**, oldest `effective_date` first, then `id`. If a POST fails, stop further POSTs in this run, leave remaining `notified_at` NULL, log warning, exit `0`.

Retry: the next successful run selects `notified_at IS NULL` again.

Do not push quota skips or fetch failures.

---

## 8. HTTP API — `GET /api/v1/timetable-changes/next`

Base URL local: `http://127.0.0.1:8000`. JSON, snake_case, no `{ "data": ... }` wrapper. Same style as `docs/api-plan.md` §4.

This handler reads SQLite only. It must not import a live PLK fetch. It does not require `PLK_API_KEY`.

### 8.1 Query parameters

| Name | Type | Default | Validation |
| --- | --- | --- | --- |
| `include_minor` | bool | `false` | FastAPI bool. Invalid values → `422`. |

When `include_minor=false` (default), consider only rows with `significant = 1`.
When `include_minor=true`, also consider minor upcoming rows.

### 8.2 Success with a nearest change — `200`

Nearest change =

```
kind IN ('upcoming', 'annual')
AND effective_date >= today   -- Warsaw
AND (significant = 1 OR include_minor = true)
ORDER BY effective_date ASC, id ASC
LIMIT 1
```

`annual` rows are included in the default (significant) view so a client can see that the next yearly timetable appeared.

Exact top-level schema when a row exists:

```json
{
  "effective_date": "2027-03-14",
  "days_until": 74,
  "detected_at": "2026-12-30T07:30:12+01:00",
  "kind": "upcoming",
  "changed": 30,
  "added": 0,
  "removed": 0,
  "minor": 0,
  "significant": true,
  "trains": [
    {
      "train_number": "33488",
      "before": {"departure": "22:36", "arrival": "23:04"},
      "after": {"departure": "23:06", "arrival": "23:34"}
    }
  ],
  "last_checked_at": "2026-12-30T07:30:12+01:00"
}
```

| Field | Type | Meaning |
| --- | --- | --- |
| `effective_date` | string | `YYYY-MM-DD`. |
| `days_until` | int | `(effective_date - today).days` in Warsaw. `0` means today. |
| `detected_at` | string | Row `detected_at` as Warsaw ISO-8601 with offset, seconds precision. |
| `kind` | string | `"upcoming"` or `"annual"`. |
| `changed` / `added` / `removed` / `minor` | int | Counts from the row. |
| `significant` | bool | Row flag. |
| `trains` | array | See below. Empty array for `kind=annual`. |
| `last_checked_at` | string | Meta `last_success_at` as Warsaw ISO-8601. |

`trains[]` is built from `details_json`:

1. Every `changed[]` item: `train_number`, `before: {departure, arrival}`, `after: {departure, arrival}`. Use `dep`/`arr` stored in details; expose them as `departure` / `arrival` in the HTTP JSON (clock `"HH:MM"` only; day offsets stay in SQLite details and are omitted from this compact HTTP object unless a day offset is not 0 — if `dep_day` or `arr_day` is not 0, also include `"dep_day"` / `"arr_day"` on that before/after object).
2. Every `added[]` item: `before: null`, `after: {departure, arrival}`.
3. Every `removed[]` item: `before: {departure, arrival}`, `after: null`.
4. If `include_minor=true`, append `minor[]` items with `before`/`after` objects that contain `category`, `platform`, `track` (and still `departure`/`arrival` from the snapshot if convenient). Default `include_minor=false` **omits** minor trains from `trains` even when the selected row is significant and also has minor edits.

Sort is already by `train_number` inside each group; concatenate changed, added, removed, then optional minor.

Keep the payload small enough for a phone notification and a LAN curl. Do not include the full 41-train fingerprint.

`days_until` example: today `2026-12-30`, effective `2027-03-14` → `74`.

### 8.3 Success with no upcoming change — `200`

```json
{
  "effective_date": null,
  "last_checked_at": "2026-12-30T07:30:12+01:00"
}
```

No other keys. Clients treat `effective_date: null` as “watch is healthy, nothing upcoming in the current filter”.

### 8.4 Stale or never ran — `503`

Return `503` `{"error": "timetable_watch_stale"}` when any of:

- DB file missing, or meta table missing, or `last_success_at` is NULL (job never succeeded),
- `now_utc - last_success_at > TIMETABLE_STALE_AFTER_HOURS * 3600` (default 48 h).

Justification for 503 rather than `200` + `"stale": true`:

- v1 already uses `503` + `{"error": "..."}` for “this payload is not usable” (`missing_api_key`, `upstream_unavailable`).
- The Inkplate / a simple HA REST sensor can fail closed on non-200 without parsing a flag.
- `docs/api-plan.md` forbids a `stale` field on **departures**. This endpoint is a different resource, but using the same error style keeps clients simple.
- A 200 with old change data would look like a live “no change” or a live countdown after the timer has been dead for days.

Do not include `last_checked_at` on the 503 body.

### 8.5 Other status codes

| Condition | Status | Body |
| --- | --- | --- |
| `include_minor` invalid | `422` | FastAPI default |
| SQLite read error | `503` | `{"error": "timetable_watch_stale"}` |
| Healthy, no matching row | `200` | §8.3 |
| Healthy, matching row | `200` | §8.2 |

`GET /health` stays `{"status": "ok"}` and still does not read SQLite.

### 8.6 Clock

`today` and ISO formatting use `Europe/Warsaw` via `zoneinfo`, same as departures. Tests freeze the clock (inject `now_warsaw` or equivalent).

---

## 9. SQLite schema

File: `PLK_LOG_DB_PATH`. Existing table `plk_logs` stays. Add the following. Create them from both the job and, if needed, the endpoint reader (`CREATE TABLE IF NOT EXISTS`) so a fresh API process does not 500 before the first job run — the endpoint still returns 503 stale until `last_success_at` is set.

Use stdlib `sqlite3`. No migrations framework. Adding columns later would be a new plan.

### 9.1 `timetable_snapshots`

Latest + previous fingerprint per service date.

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

| Column | Meaning |
| --- | --- |
| `service_date` | `YYYY-MM-DD` operating date. |
| `fetched_at` | Epoch UTC of the run that wrote the current fingerprint. |
| `fingerprint_json` | Canonical JSON array (§6.3). |
| `fingerprint_hash` | SHA-256 hex of that JSON. |
| `prev_*` | Previous current values, filled when the hash changes. NULL until the first revision of that date. |

Write rule for date `D` after a successful fetch:

```
if no row:
    INSERT current, prev_* NULL
else if new_hash == fingerprint_hash:
    UPDATE fetched_at only
else:
    UPDATE prev_* = old current, current = new, fetched_at = now
```

Revision detection reads the row **before** this update.

Prune: after a successful run, `DELETE FROM timetable_snapshots WHERE service_date < date(today, '-14 days')`. Fourteen days keeps D-7 baselines for the start of the horizon and a short tail for applied checks. Change rows in `timetable_changes` are **not** pruned by this job.

### 9.2 `timetable_changes`

```sql
CREATE TABLE IF NOT EXISTS timetable_changes (
    id INTEGER PRIMARY KEY,
    kind TEXT NOT NULL,
    effective_date TEXT NOT NULL,
    compared_with_date TEXT,
    group_end_date TEXT,
    significant INTEGER NOT NULL,
    changed_count INTEGER NOT NULL,
    added_count INTEGER NOT NULL,
    removed_count INTEGER NOT NULL,
    minor_count INTEGER NOT NULL,
    details_json TEXT NOT NULL,
    signature TEXT NOT NULL,
    detected_at INTEGER NOT NULL,
    notified_at INTEGER,
    UNIQUE (kind, effective_date, signature)
);
```

| Column | Meaning |
| --- | --- |
| `kind` | `upcoming` \| `revision` \| `applied` \| `annual` |
| `effective_date` | First date of the grouped change, or today for applied, or first published annual date. |
| `compared_with_date` | D-7 baseline date for upcoming/applied; NULL for revision/annual. |
| `group_end_date` | Last date of the group; equals `effective_date` for a one-day group. |
| `significant` | `1` or `0` |
| `*_count` | Integers from §6.4 |
| `details_json` | Object in §6.4 (or the annual object in §7.6) |
| `signature` | SHA-256 hex of the canonical diff signature (or of the annual details). Dedupes alerts. |
| `detected_at` | Epoch UTC |
| `notified_at` | Epoch UTC of successful HA POST; NULL if not sent |

`INSERT OR IGNORE` on the UNIQUE key. Ignored insert = already known = no new alert.

Index: `(kind, effective_date)`.

Applied uniqueness: `signature` for applied is the hash of `{"kind":"applied","effective_date": today}` so only one applied row exists per date even if details were recomputed.

### 9.3 `timetable_watch_meta`

Single-row meta. Avoid a key-value soup.

```sql
CREATE TABLE IF NOT EXISTS timetable_watch_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_success_at INTEGER,
    last_attempt_at INTEGER,
    first_digest_done INTEGER NOT NULL DEFAULT 0
);
```

Insert `id = 1` on first job start. Update `last_attempt_at` at the beginning of every run that passes the API-key check (including quota skip). Update `last_success_at` only after a successful fetch+commit.

### 9.4 What SQLite still must not do

- Do not write `/api/v1/departures` responses.
- Do not write operations payloads.
- Do not read snapshots to answer `/api/v1/departures`.
- Call logging stays best-effort (never fail the API). Snapshot writes in the **job** are required: a failed snapshot commit is exit `1`.

---

## 10. Home Assistant push

### 10.1 Request

If `HA_WEBHOOK_URL` is blank: log `INFO` `HA_WEBHOOK_URL unset; skip timetable notify` and return.

Otherwise:

```
POST {HA_WEBHOOK_URL}
Content-Type: application/json
timeout: HA_TIMEOUT_SECONDS
```

No `PLK_API_KEY` header. Do not follow redirects to a different host if that would leak the webhook id into logs; default `httpx` redirect following is acceptable, but log only `HTTP status` and never the URL.

Success: HTTP 2xx. Then set `notified_at`.

Failure (timeout, connection, non-2xx): leave `notified_at` NULL, log warning with status or exception class name only.

### 10.2 Payload (single change)

```json
{
  "title": "Rozkład Staniątki→Kraków",
  "message": "Od 14.03 zmiana rozkładu Staniątki→Kraków: 30 pociągów zmienia godziny",
  "effective_date": "2027-03-14",
  "kind": "upcoming",
  "changed": 30,
  "added": 0,
  "removed": 0
}
```

Include `"url": "<TIMETABLE_PUBLIC_URL>"` only when that env var is non-blank.

`title` is always `Rozkład Staniątki→Kraków`.

Message templates (Polish, short). Date in the message is `DD.MM` from `effective_date` (no year). Use the Unicode arrow `→`.

| Case | Message |
| --- | --- |
| upcoming, times changed, none added/removed | `Od {DD.MM} zmiana rozkładu Staniątki→Kraków: {changed} pociągów zmienia godziny` |
| upcoming, only added | `Od {DD.MM} zmiana rozkładu Staniątki→Kraków: {added} nowe pociągi` |
| upcoming, only removed | `Od {DD.MM} zmiana rozkładu Staniątki→Kraków: {removed} pociągów mniej` |
| upcoming, mixed | `Od {DD.MM} zmiana rozkładu Staniątki→Kraków: {changed} zmienia godziny, {added} nowe, {removed} mniej` (omit a zero clause) |
| upcoming, minor only (`TIMETABLE_NOTIFY_MINOR`) | `Od {DD.MM} drobna zmiana rozkładu Staniątki→Kraków: {minor} pociągów` |
| revision | `Korekta rozkładu Staniątki→Kraków od {DD.MM}: {changed} pociągów zmienia godziny` (same added/removed clauses as upcoming when needed) |
| applied | `Od dziś obowiązuje nowy rozkład Staniątki→Kraków ({changed} pociągów zmienia godziny)` |
| annual | `Opublikowano nowy rozkład roczny Staniątki→Kraków od {DD.MM}` |

Polish plural: for this private notifier, keep the templates above even when the count is 1 (`1 pociągów` is acceptable). Do not add a pluralization library.

Grammar note: the March example in the product request is exactly `Od 14.03 zmiana rozkładu Staniątki→Kraków: 30 pociągów zmienia godziny`. Match that string when `changed=30`, `added=0`, `removed=0`, `kind=upcoming`, date 14 March.

### 10.3 First-run digest payload

```json
{
  "title": "Rozkład Staniątki→Kraków",
  "message": "Znane zmiany rozkładu Staniątki→Kraków: od 10.01 (1), od 14.03 (30)",
  "effective_date": "2027-01-10",
  "kind": "digest",
  "changed": 31,
  "added": 0,
  "removed": 0
}
```

Rules:

- `kind` is `"digest"` only in this HA payload. Digest is not a `timetable_changes.kind`.
- `effective_date` is the earliest significant upcoming date in the digest.
- `changed` / `added` / `removed` are **sums** across the digest rows.
- Message lists each significant upcoming change as `od {DD.MM} ({changed})`, comma-separated, prefixed with `Znane zmiany rozkładu Staniątki→Kraków: `.
- If the list would exceed ~180 characters, keep the prefix and the first three items, then ` i kolejne`.

### 10.4 Example Home Assistant automation

Create a webhook automation. `local_only: true` keeps the webhook reachable only from the LAN / HA’s local network. Replace `mobile_app_<phone>` with the real notify service. The webhook id is a secret; do not commit a real id.

```yaml
alias: PKP timetable change
mode: single
triggers:
  - trigger: webhook
    webhook_id: replace-with-long-random-id
    allowed_methods:
      - POST
    local_only: true
actions:
  - action: notify.mobile_app_<phone>
    data:
      title: "{{ trigger.json.title }}"
      message: "{{ trigger.json.message }}"
```

Set `HA_WEBHOOK_URL` to `http://<ha-lan-ip>:8123/api/webhook/replace-with-long-random-id`.

The LXC must be able to reach that URL. If HA is on another VLAN, open only that path.

---

## 11. systemd & LXC deploy

Production remains the Debian 12 LXC in `docs/deploy-lxc.md`. Same user `pkp-api`, same `/etc/pkp-api.env`, same `StateDirectory=pkp-api` so the job can write `/var/lib/pkp-api/plk_logs.db`.

The LXC timezone must be `Europe/Warsaw` (`timedatectl set-timezone Europe/Warsaw`) so `OnCalendar=07:30` is Warsaw morning. Document this in `docs/deploy-lxc.md` if it is not already implied by `tzdata`.

### 11.1 `deploy/pkp-api-timetable-watch.service`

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

No `[Install]` section. The timer starts it.

Hardening matches `pkp-api.service`. The job needs outbound HTTPS to PKP PLK and, when configured, HTTP to the LAN HA webhook. `ProtectSystem=strict` still allows `StateDirectory`.

### 11.2 `deploy/pkp-api-timetable-watch.timer`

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

`Persistent=true` runs the job after boot if 07:30 was missed while the LXC was off.

### 11.3 `deploy/deploy.sh` changes

After installing `pkp-api.service` and restarting the API (keep the existing health check):

1. Require `deploy/pkp-api-timetable-watch.service` and `.timer` to exist.
2. `install -m 644` both into `/etc/systemd/system/`.
3. `systemctl daemon-reload`
4. `systemctl enable --now pkp-api-timetable-watch.timer`
5. Do **not** start the oneshot on every deploy (avoids surprise quota use). Document a manual `systemctl start pkp-api-timetable-watch.service` for the first fill.
6. Keep the script from printing `/etc/pkp-api.env`.

If the timer enable fails, deploy fails.

### 11.4 `docs/deploy-lxc.md` additions

- `/etc/pkp-api.env` example includes the new vars; `HA_WEBHOOK_URL` commented or empty until HA is ready.
- Outbound HTTP from the LXC to the HA webhook host/port, in addition to existing HTTPS egress.
- `systemctl list-timers pkp-api-timetable-watch.timer`
- `journalctl -u pkp-api-timetable-watch.service -n 50`
- Manual run: `systemctl start pkp-api-timetable-watch.service`
- sqlite3 examples:

```bash
sqlite3 /var/lib/pkp-api/plk_logs.db "SELECT service_date, fetched_at, fingerprint_hash FROM timetable_snapshots ORDER BY service_date LIMIT 10;"
sqlite3 /var/lib/pkp-api/plk_logs.db "SELECT id, kind, effective_date, changed_count, significant, notified_at FROM timetable_changes ORDER BY id;"
sqlite3 /var/lib/pkp-api/plk_logs.db "SELECT * FROM timetable_watch_meta;"
```

- curl: `curl -sS http://<lxc-ip>:8000/api/v1/timetable-changes/next`

### 11.5 `/etc/pkp-api.env`

Operators add the new keys. File mode stays `640` `root:pkp-api`. `HA_WEBHOOK_URL` is a secret like the PLK key.

---

## 12. Integration tests

Follow existing tests: `pytest`, `respx`, stub **only** external HTTP (PKP PLK and the HA webhook). Do not call the real PLK API. Prefer observable behaviour: job exit code, SQLite rows, HA POST body, HTTP endpoint JSON.

Point `PLK_LOG_DB_PATH` at a temp file (existing autouse fixture). Freeze Warsaw “today”. Set `PLK_API_KEY=test-key`. Use a fake `HA_WEBHOOK_URL=http://ha.test/api/webhook/test-hook`.

The job fetch must request exactly the three ranges in §5.1 for the frozen today. Assert `X-API-Key: test-key` on PLK calls. Assert PLK log rows exist with `user_agent='timetable-watch'` and `endpoint='schedules'`. Assert the key and the webhook URL are absent from captured logs.

Helper: build a minimal schedules payload of direct Staniątki→Kraków routes with `operatingDates`, departure/arrival clocks, carrier, category.

### 12.1 Required job scenarios

1. **No change**  
   All horizon dates share the same weekday pattern (weekday vs weekend counts may differ; D vs D-7 matches). After two successful runs with identical payloads: no significant upcoming row. HA not called (or called only if a first-run digest had something; with no changes, first run sends nothing). Exit `0`. Snapshots exist for the horizon.

2. **March-like correction**  
   From frozen today, fabricate 7 Mar and 14 Mar (and the following days through at least 17 Mar) so that 14 Mar vs 7 Mar (and 15–17 vs their D-7) shift times on 30 trains, same train numbers, same count. After one successful run: **one** `upcoming` row, `effective_date` = that Sunday, `compared_with_date` = Sunday minus 7 days, `changed_count = 30`, `significant = 1`. Grouping must not create one row per day.

3. **Holiday not flagged**  
   Include 1 January (or a computed Easter Monday) with a holiday train count that differs from D-7. Assert no upcoming row whose `effective_date` is that holiday, and no upcoming row whose comparison baseline is that holiday.

4. **Revision detection**  
   First run stores date D. Second run returns a different departure for one train on D only. Assert snapshot `prev_fingerprint_hash` is set, and a `revision` row exists for D (or the group starting at D).

5. **Dedupe**  
   After a significant upcoming row was notified (`notified_at` set), a second run with the same PLK payloads inserts no new change row and does **not** POST HA again.

6. **HA webhook called once with expected payload**  
   March-like significant change, HA URL set, not first-run-digest path **or** assert the digest/single payload fields: `title`, `message` containing `Staniątki→Kraków`, `effective_date`, `kind`, `changed`, `added`, `removed`. For a non-first-run single upcoming notify, `message` equals the §10.2 March template when the fixture uses 14.03 and 30 trains.

7. **HA unset → no call**  
   `HA_WEBHOOK_URL` empty. Job still stores the change. respx must not see a POST. `notified_at` stays NULL.

8. **Quota-low skip**  
   Insert a `plk_logs` row with `daily_remaining = 50`. Run the job. Exit `0`. No PLK HTTP call. Snapshots unchanged. Warning logged.

9. **Fetch failure keeps previous data**  
   Seed snapshots. Second run: PLK returns 429. Exit `1`. Snapshot hashes unchanged. `last_success_at` unchanged. HA not called.

10. **Applied confirmation**  
    Seed an upcoming row with `effective_date = today`. Run the job with today’s fingerprint matching the new diagram. Assert one `applied` row for today. Second run the same day does not insert another applied row.

11. **First-run digest**  
    Empty DB. Horizon contains two significant upcoming corrections on different dates. HA receives **one** POST with `kind=digest`. Both change rows get `notified_at` set. A following identical run sends nothing.

### 12.2 Required endpoint scenarios

1. After a successful job that stored the March-like row: `GET /api/v1/timetable-changes/next` → `200`, `effective_date` is that Sunday, `changed=30`, `days_until` matches frozen today, `trains` non-empty, `last_checked_at` has a Warsaw offset. No PLK call (respx can assert zero schedules requests).

2. Successful job, no upcoming rows: `200` and `{"effective_date": null, "last_checked_at": "..."}`.

3. Empty DB / never ran: `503` `{"error": "timetable_watch_stale"}`.

4. `last_success_at` older than 48 h: `503` `{"error": "timetable_watch_stale"}`.

5. Only a minor (`changed=1`) upcoming row: default GET returns the next **significant** row or null; `?include_minor=true` returns the minor row.

6. `GET /api/v1/departures` still hits live PLK stubs and does not read timetable snapshots (existing tests must keep passing).

7. `include_minor=maybe` → `422`.

### 12.3 Clock and holidays in tests

Do not depend on the real “today” of the CI machine. Freeze `2026-12-30` or another explicit Warsaw datetime. For the holiday test, freeze a today such that 1 Jan 2027 is inside the 93-day horizon (true for 2026-12-30: horizon ends 2027-04-01).

---

## 13. Implementation order for Cursor

1. Extend `app/config.py` and `.env.example`.
2. Add `app/holidays.py`, `app/timetable.py`, schedules-only fetch helper, `app/timetable_watch.py`.
3. Add the FastAPI route in `app/main.py`.
4. Add `tests/test_timetable_watch.py` and `tests/test_timetable_changes_api.py`. Keep existing tests green.
5. Add systemd units; update `deploy/deploy.sh`, `docs/deploy-lxc.md`, `README.md`, `docs/api-plan.md` cross-link, `AGENTS.md` layout.
6. `uv run pytest`.
7. Manual checklist in §14 when a real `PLK_API_KEY` is available.

---

## 14. Manual verification checklist

Use a real key only on a trusted machine. Do not paste the key into tickets or logs.

- [ ] `uv run pytest` passes, including every case in §12 and the existing departures / `plk_logs` tests.
- [ ] Local DB: `export PLK_LOG_DB_PATH=./data/plk_logs.db` and `export PLK_API_KEY=...`
- [ ] `uv run python -m app.timetable_watch` exits `0` and logs three schedules fetches.
- [ ] `sqlite3 ./data/plk_logs.db` shows ~93 `timetable_snapshots` rows, `timetable_watch_meta.last_success_at` set, and `plk_logs.user_agent = 'timetable-watch'`.
- [ ] If the March 2027 correction is still in the future relative to the run date, `timetable_changes` contains one grouped `upcoming` row with `effective_date=2027-03-14` and `changed_count` near 30.
- [ ] Second immediate run inserts no duplicate change rows.
- [ ] Start the API and `curl -sS http://127.0.0.1:8000/api/v1/timetable-changes/next` matches §8.
- [ ] `curl -sS "http://127.0.0.1:8000/api/v1/departures?limit=1"` still returns live departures.
- [ ] HA: set `HA_WEBHOOK_URL` to the automation webhook and re-run only if `notified_at` is NULL (or use curl to POST the §10.2 JSON to the webhook and confirm the phone notification).
- [ ] `HA_WEBHOOK_URL` unset: job logs skip and does not POST.
- [ ] On the LXC after deploy: timer is listed, `StateDirectory` DB is writable by `pkp-api`, journal of the oneshot shows success or a quota skip.
- [ ] `PLK_API_KEY` and `HA_WEBHOOK_URL` are absent from git.

Definition of done for the implementation change: all automated tests pass, the new endpoint matches §8, the job matches §4–§7, deploy installs the timer, and departures remain uncached live fetches.

---

## 15. Out of scope

- Reverse direction Kraków Główny → Staniątki, and any other station pair.
- Kraków Zabłocie or other intermediate stops as origin/destination.
- Scraping carrier or PLK HTML news pages for correction announcements.
- Firmware / OTA updates, and drawing the change countdown on the Inkplate (a later firmware change may call the new endpoint).
- Using `/api/v1/data-version` as proof that this route changed.
- Caching or replaying snapshots on `/api/v1/departures`.
- Authenticating this API.
- Renaming `plk_logs.db`.
- Push channels other than the Home Assistant webhook (no email, no ntfy, no direct mobile-app API).

---

## 16. Local commands (implementation)

```
uv sync
uv run pytest
uv run python -m app.timetable_watch
uv run uvicorn app.main:app --host 0.0.0.0 --port 8000
curl -sS http://127.0.0.1:8000/api/v1/timetable-changes/next
curl -sS "http://127.0.0.1:8000/api/v1/timetable-changes/next?include_minor=true"
```
