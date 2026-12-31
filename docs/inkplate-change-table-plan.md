# Inkplate change-countdown table — Cursor implementation plan

This document is the executable specification for showing upcoming timetable-change countdowns on the Inkplate 2. Implement it as written.

It extends the live departures contract in [`docs/api-plan.md`](api-plan.md), the timetable-watch storage in [`docs/timetable-changes-plan.md`](timetable-changes-plan.md), and the firmware layout in [`docs/firmware-plan.md`](firmware-plan.md). The current code on `main` is the baseline: `app/main.py`, `app/departures.py`, `app/timetable.py`, and `firmware/src/*`.

This planning change is docs only. Application code, firmware, tests, `docs/api-plan.md`, `docs/firmware-plan.md`, and `README.md` are updated in the later implementation change.

---

## 1. Goal & scope

On the Inkplate 2 (212×104 px, 3-color e-paper) draw a one-column, two-row change table glued to the right edge:

- **Top row:** countdown in days to the nearest upcoming **persistent** significant timetable change.
- **Bottom row:** countdown in days to the nearest upcoming **temporary** significant change, or that change’s end date while it is active today.

Hard scope:

- Route stays Staniątki → Kraków Główny, direct trains only.
- Timezone stays `Europe/Warsaw`. “Today” is the Warsaw calendar date of the same `generated_at` already used by `/api/v1/departures`.
- **No new board request.** Extend the existing `GET /api/v1/departures` JSON with three flat fields. The firmware still calls `GET /api/v1/departures?limit=2`.
- The three fields are computed **server-side** by reading SQLite `timetable_changes` and `timetable_watch_meta` written by the daily watch job. Departures stay a live PKP PLK fetch. Do not cache schedules, operations, or departures responses. Do not serve snapshots as departures.
- If the timetable tables are missing, empty, unreadable, or the watch is stale under the existing rule (`TIMETABLE_STALE_AFTER_HOURS`, default 48), the three fields are JSON `null` and departures still returns `200` with the live train list. A timetable-read failure must never turn a successful departures response into `503`.
- Keep the JSON flat. No nested objects. Existing fields stay unchanged.
- Firmware treats missing fields as `null` so an older API still draws trains.
- No extra wakeups and no change to sleep scheduling. Include the three fields in the RTC content hash so the panel redraws on the next normal train-driven wake when a displayed value changes (at most once per calendar day for the countdown itself).
- ASCII only on the panel. The default Adafruit GFX font has no Polish glyphs. Never send or draw non-ASCII in these fields or labels.

Out of scope: see §12.

---

## 2. Locked decisions

| Topic | Decision |
| --- | --- |
| Transport | Additive fields on `GET /api/v1/departures`. No new route. |
| Source of truth | Precomputed `timetable_changes` rows. Request-time work is SELECT + `days = (effective_date - today).days` + `D.MM` formatting. |
| Stale / missing | Same staleness predicate as the timetable-changes endpoints, but the departures handler maps it to `null` fields and HTTP `200`, not `503`. |
| Persistent cell | Nearest `kind IN ('persistent', 'next_annual_timetable_published')` and `significant = 1` with `effective_date >= today`. |
| Temporary cell | If any significant temporary row is active today, show its `valid_to` as `D.MM`. Otherwise show days until the nearest significant temporary `effective_date >= today`. |
| Day 0 | Persistent or upcoming temporary change whose `effective_date` is today yields `0`. Do **not** apply the `/next` rule that hides a same-day row first seen today. The panel must be able to show `dzis` on the effective date. |
| Minor rows | `significant = 0` is ignored for both cells. |
| Revisions | `kind = revision` is ignored. |
| Special days | The watch job already refuses to insert a change whose `effective_date` is a special day. The departures reader does not re-check holidays. It trusts stored rows. |
| Firmware table | One column, two rows, glued to the right edge below the header. Outer box `x=160..211`, `y=15..103`. Exact pixels in §6. |
| Left content | Trains, badges, and the empty-state text stay in `x=0..156`. The column starts at `x=160`. |
| Train #1 badge | Moved under the size-4 time, left-aligned at `x=2`, `y=58`, size 2, red. `ODWOLANY` at size 2 is 96 px and ends at `x=97`, so the full word stays. |
| Train #2 | Fixed `y=80`. Badge sits immediately after the time at `x=68`, size 2. The badge row under train #1 stays reserved even when train #1 is on time, so train #2 never jumps. |
| Active temporary text | `do D.MM` at size 1 on one line. Two-line split is rejected: the value band is 16 px and size-1 text is 8 px, so one line fits and stays readable. |
| Empty screen | `Brak pociagow` at size 2 is 156 px, too wide for the left area with a margin. Draw it as two size-2 lines, `Brak` and `pociagow`. Draw the column on the empty screen. |
| Alert color | `CHANGE_ALERT_DAYS = 7` in `firmware/include/config.h`. |
| Power | Same wake schedule. Hash includes the three fields. |

### 2.1 Why `next_annual_timetable_published` counts as persistent

The top row answers “when does the lasting timetable change?”. A newly published annual timetable is a lasting change (`significant = 1`, `valid_to = null`). Counting only `kind = 'persistent'` would hide 12 Dec 2027 once that row exists. Include it in the persistent SELECT. It never belongs in the temporary cell.

### 2.2 Why several active temporary rows pick the latest `valid_to`

Two significant temporary edits can overlap (example shape: one train shifted 10–16 Jan, another shifted 10 Jan–6 Feb). The bottom row then answers “until when is a temporary timetable still different from the normal diagram?”. The latest `valid_to` is the conservative end of that disruption. Tie-break: later `effective_date`, then larger `id`.

### 2.3 Why the right-edge column replaces the old badge positions

Verified against current `firmware/src/display_ui.cpp`:

- Header title: size 1 `STANIATKI -> KRAKOW` at `(2, 3)`, box `x=2..115`, `y=3..10`. 19 chars × 6 px = 114 px.
- Header clock: size 1 `HH:MM` at `y=3`, right-aligned with a 2 px margin. `x = 212 - 2 - 30 = 180`, box `x=180..209`, `y=3..10`.
- Header divider: `drawFastHLine(0, 14, 212)`, so `y=14`.
- Train #1 time: size 4 at `(2, 22)`, box `x=2..121`, `y=22..53`. Unchanged.
- Train #1 cancel badge today: size 1 `ODWOLANY` at `(162, 34)`, box `x=162..209`, `y=34..41`. That box sits inside the new column.
- Train #1 delay badge today: size 2 `+Xm` at `y=30`, right-aligned. `+100m` occupies `x=150..209`. That also sits inside the new column.
- Train #2 time today: size 2 at `(2, 74)`, box `x=2..61`, `y=74..89`.
- Train #2 badges today: size 2 at `y=74`, right-aligned, `x` up to 209. Those badges sit inside the new column.
- Empty screen today: size 2 `Brak pociagow` centered at `y=44`, box `x=28..183`, `y=44..59`. Size 1 clock centered at `y=66`. Both cross `x=160`.

A column glued to the right edge, `x=160..211`, `y=15..103`, covers every current right-aligned badge and the current empty-state text. The header clock ends at `y=10`, above the column, so the clock may stay where it is.

Chosen adjustment, documented in §6:

1. Keep the header title, header clock, header divider, and train #1 time exactly as they are today.
2. Place the change column at `x=160..211`, `y=15..103`. Inner width is 50 px (`x=161..210`).
3. Move the train #1 badge under the time: left-aligned at `(2, 58)`, size 2, red. `ODWOLANY` at size 2 is 96 px (`x=2..97`) and fits in the left area, so the full word stays. Size 1 and `ODWOL.` are unnecessary.
4. Keep train #2 at a fixed `y=80`. Place its badge immediately after the time at `x=68`, size 2. `+100m` is 60 px and ends at `x=127`, before `x=156`.
5. Reserve the train #1 badge row even when there is no delay and no cancellation. Train #2 stays at `y=80`. A fixed e-paper layout is easier to scan than a layout that jumps when the badge appears.
6. On the empty screen, draw `Brak` and `pociagow` as two size-2 lines in the left area, plus the clock under them. Draw the column on the empty screen as well: the countdown does not depend on remaining trains today.
7. Do not draw the column on the error screen. That path has no parsed JSON.

Inner width is **50 px**. Size-2 `dzis` is 48 px, size-2 `343d` is 48 px, and size-1 `do 30.11` is 48 px. All three fit with a 1 px inset on each side.

---

## 3. HTTP contract change

`GET /api/v1/departures` success stays `200`. Query params, error bodies, and every existing field stay as in `docs/api-plan.md` §4.2.

Add three top-level fields. Always present on `200`. Never omitted.

| Field | Type | Meaning |
| --- | --- | --- |
| `perm_change_days` | int \| null | Days from today to the nearest upcoming persistent-class significant change. `0` means that change’s `effective_date` is today. `null` when none exists, or when the watch data is unusable. |
| `temp_change_days` | int \| null | Days until the nearest upcoming significant temporary change starts, when **no** significant temporary change is active today. `0` means it starts today and is not classified as active (only the malformed-`valid_to` fallback in §4.3). `null` when a temporary change is active, when none is upcoming, or when watch data is unusable. |
| `temp_change_until` | string \| null | When a significant temporary change is active today, its `valid_to` as `D.MM` (day without a leading zero, month always two digits). Examples: `6.02`, `30.11`, `1.01`. `null` when no temporary change is active, or when watch data is unusable. |

Invariants the API must uphold:

- `temp_change_days` and `temp_change_until` are never both non-null.
- All three are `null` together when watch data is unusable. Do not return a mix of a live countdown and a `null` caused by staleness.
- When watch data is usable and a cell has no matching row, that cell’s field is `null` independently. Example: persistent change in 73 days, no temporary row → `perm_change_days=73`, `temp_change_days=null`, `temp_change_until=null`.
- `perm_change_days` is independent of the temporary fields.
- Values are ASCII. `temp_change_until` matches `^[0-9]{1,2}\.[0-9]{2}$` and is at most 5 characters (`30.11`).
- Days are whole calendar days in `Europe/Warsaw`, not 24-hour periods. `(date(2027,3,14) - date(2026,12,31)).days == 73`.

`generated_at` remains the Warsaw timestamp of the request. `today = generated_at.date()`.

### 3.1 Examples

No usable watch data (never ran, stale, missing tables, SQLite error). Trains still live. Existing train objects omitted here for brevity; they stay exactly as today:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2026-12-31T16:52:00+01:00",
  "perm_change_days": null,
  "temp_change_days": null,
  "temp_change_until": null,
  "departures": []
}
```

Watch is fresh, no significant persistent or temporary rows remain:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2026-12-31T16:52:00+01:00",
  "perm_change_days": null,
  "temp_change_days": null,
  "temp_change_until": null,
  "departures": []
}
```

The two “all null” bodies are identical on purpose. The panel draws `-` / `-` in both cases. Distinguishing “stale” from “no change” is left to `GET /api/v1/timetable-changes`, which still returns `503` when stale.

Persistent change on 2027-03-14 and temporary change starting 2027-01-10, requested on 2026-12-31:

- `(2027-03-14 - 2026-12-31).days = 73`
- `(2027-01-10 - 2026-12-31).days = 10`

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2026-12-31T08:00:00+01:00",
  "perm_change_days": 73,
  "temp_change_days": 10,
  "temp_change_until": null,
  "departures": []
}
```

The owner example “persistent in 73 days + temporary in 10 days” is this case with today = 2026-12-31. If today is 2026-12-30, the same rows yield `74` and `11`. Tests freeze today and assert the arithmetic; they must not hardcode `73` unless today is frozen to 2026-12-31.

Temporary change active, `valid_to = 2027-02-06`, requested on 2027-01-20. Persistent March change still 53 days away:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2027-01-20T08:00:00+01:00",
  "perm_change_days": 53,
  "temp_change_days": null,
  "temp_change_until": "6.02",
  "departures": []
}
```

Day-0 persistent change, requested on 2027-03-14. No temporary row:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2027-03-14T07:00:00+01:00",
  "perm_change_days": 0,
  "temp_change_days": null,
  "temp_change_until": null,
  "departures": []
}
```

Day-0 temporary start with a usable `valid_to` is **active**, not `temp_change_days=0`. Requested on 2027-01-10, row `2027-01-10`..`2027-02-06`:

```json
{
  "from": "Staniątki",
  "to": "Kraków Główny",
  "generated_at": "2027-01-10T07:00:00+01:00",
  "perm_change_days": 63,
  "temp_change_days": null,
  "temp_change_until": "6.02",
  "departures": []
}
```

Last active day of that temporary change, requested on 2027-02-06: still `temp_change_until="6.02"`, `temp_change_days=null`. On 2027-02-07 the row is no longer active and is not upcoming, so both temporary fields are `null` unless a later temporary row exists.

Day-0 fallback when a temporary row starts today and `valid_to` is NULL or unreadable:

```json
{
  "perm_change_days": 63,
  "temp_change_days": 0,
  "temp_change_until": null
}
```

### 3.2 What does not change

- `GET /health` unchanged.
- `GET /api/v1/timetable-changes` and `/next` unchanged, including their `503` stale behaviour and the `/next` same-day `first_seen_at` rule.
- `/api/v1/departures` still calls PKP PLK `schedules` + `operations` on every request.
- `/api/v1/departures` still returns `503` `missing_api_key` or `upstream_unavailable` under the existing conditions. Those error bodies do **not** gain the three fields.
- No `stale` field on departures.
- Firmware request stays `GET /api/v1/departures?limit=2`.

---

## 4. Selection rules

Clock: use the `generated_at` already computed in the departures handler (`departures_logic.now_warsaw()`). Pass that aware datetime into the countdown helper. Do not call `datetime.now()` a second time. Tests that freeze `app.departures.now_warsaw` then freeze the day used for both trains and countdowns.

Staleness uses the same instant: `age = generated_at.timestamp() - last_success_at`. Compare with `settings.timetable_stale_after_hours * 3600`, identical to `timetable.is_stale`.

### 4.1 Read path

After `build_departures_payload(...)` returns, and only on the success path:

1. Open a short-lived SQLite connection to `settings.plk_log_db_path`.
2. Do **not** call `ensure_tables`. A missing table is “unusable”, not a reason to CREATE from a departures request. The existing `plk_logs` insert stays the only departures-side write.
3. `SELECT last_success_at FROM timetable_watch_meta WHERE id = 1`.
4. If the row is missing, `last_success_at` is NULL, or the watch is stale: all three fields `null`.
5. Otherwise run the two SELECTs in §4.2 and §4.3.
6. Close the connection.
7. Attach the three fields to the payload dict and return `200`.

Any exception (`sqlite3.Error`, missing file that cannot be opened, corrupt date string, unexpected type) is logged as a warning **without** the API key and mapped to the three `null`s. The train payload is still returned.

The helper lives in `app/timetable.py` (SELECT + serialize only). `app/main.py` calls it. `app/departures.py` stays the live join of schedules and operations and does not read SQLite.

Do not read `timetable_snapshots`. Do not call PKP PLK. Do not read `app/data/plk_corrections.json`.

### 4.2 Persistent countdown

```sql
SELECT effective_date
FROM timetable_changes
WHERE significant = 1
  AND kind IN ('persistent', 'next_annual_timetable_published')
  AND effective_date >= :today
ORDER BY effective_date ASC, id ASC
LIMIT 1
```

- No row → `perm_change_days = null`.
- Row → `perm_change_days = (date.fromisoformat(effective_date) - today).days`.
- Ignore `valid_to`. A persistent change that started yesterday is not upcoming; the next future persistent-class row is the answer.
- Ignore `significant = 0`, `kind = 'temporary'`, and `kind = 'revision'`.
- `effective_date` that is not `YYYY-MM-DD` makes the whole countdown unusable → all three fields `null`.

### 4.3 Temporary cell

Active check first:

```sql
SELECT valid_to
FROM timetable_changes
WHERE significant = 1
  AND kind = 'temporary'
  AND effective_date <= :today
  AND valid_to IS NOT NULL
  AND valid_to >= :today
ORDER BY valid_to DESC, effective_date DESC, id DESC
LIMIT 1
```

- Row found → `temp_change_until = format_d_mm(valid_to)`, `temp_change_days = null`.
- `format_d_mm`: parse `YYYY-MM-DD`, emit `f"{day}.{month:02d}"`. `2027-02-06` → `6.02`. `2027-11-30` → `30.11`.

If no active row, upcoming check:

```sql
SELECT effective_date
FROM timetable_changes
WHERE significant = 1
  AND kind = 'temporary'
  AND effective_date >= :today
ORDER BY effective_date ASC, id ASC
LIMIT 1
```

- No row → both temporary fields `null`.
- Row → `temp_change_days = (effective_date - today).days`, `temp_change_until = null`.

A temporary row with `effective_date = today` and a usable `valid_to >= today` is caught by the active query, so the panel shows `do D.MM` on the start date. The upcoming query’s `effective_date >= today` is the fallback for a start-today row whose `valid_to` is NULL or `< today`.

A temporary row whose `valid_to < today` is finished. It matches neither query.

Minor temporary rows (`significant = 0`) match neither query. The January `30684` +2 min example is significant under the current job (`is_significant` ignores the unused `N=3` threshold and treats any time change as significant). Tests should seed `significant = 1` for rows that must appear, and `significant = 0` for the ignore case.

### 4.4 Pseudocode

```python
NULL_FIELDS = {
    "perm_change_days": None,
    "temp_change_days": None,
    "temp_change_until": None,
}

def departures_change_fields(db_path, settings, generated_at) -> dict:
    today = generated_at.date()
    today_iso = today.isoformat()
    try:
        connection = sqlite3.connect(db_path, timeout=5)
        connection.row_factory = sqlite3.Row
        meta = connection.execute(
            "SELECT last_success_at FROM timetable_watch_meta WHERE id = 1"
        ).fetchone()
        if meta is None or meta["last_success_at"] is None:
            return dict(NULL_FIELDS)
        age = generated_at.timestamp() - int(meta["last_success_at"])
        if age > settings.timetable_stale_after_hours * 3600:
            return dict(NULL_FIELDS)

        perm = connection.execute(PERM_SQL, {"today": today_iso}).fetchone()
        active = connection.execute(ACTIVE_TEMP_SQL, {"today": today_iso}).fetchone()
        upcoming = None
        if active is None:
            upcoming = connection.execute(UPCOMING_TEMP_SQL, {"today": today_iso}).fetchone()

        perm_days = None
        if perm is not None:
            perm_days = (date.fromisoformat(perm["effective_date"]) - today).days

        temp_days = None
        temp_until = None
        if active is not None:
            temp_until = format_d_mm(active["valid_to"])
        elif upcoming is not None:
            temp_days = (date.fromisoformat(upcoming["effective_date"]) - today).days

        return {
            "perm_change_days": perm_days,
            "temp_change_days": temp_days,
            "temp_change_until": temp_until,
        }
    except Exception:
        logger.warning("departures timetable countdown read failed")
        return dict(NULL_FIELDS)
    finally:
        close connection if opened
```

`PERM_SQL`, `ACTIVE_TEMP_SQL`, and `UPCOMING_TEMP_SQL` are the statements in §4.2 and §4.3.

### 4.5 Timezone

- `today` is the Warsaw calendar date of `generated_at`.
- Stored `effective_date` / `valid_to` are already Warsaw `YYYY-MM-DD` strings written by the job. Compare them as dates, not as UTC instants.
- Do not convert those date strings through UTC.
- DST does not affect calendar-day subtraction.
- `last_success_at` is Unix epoch seconds UTC, same as today. Age uses `generated_at.timestamp()`.

---

## 5. API integration tests

Add `tests/test_departures_change_fields.py`. Keep existing tests in `tests/test_api.py` passing. Those tests use a fresh temp DB from `plk_log_db` and never run the watch job, so after this change they must still get HTTP `200` and the same train assertions. They may also assert the three new keys are present and `null`. If any existing test compares the full top-level key set, update that assertion.

Stub only PKP PLK HTTP, same as `tests/test_api.py`. Seed SQLite with `timetable.connect` + `ensure_tables` + INSERT, same style as `tests/test_timetable_changes_api.py::test_endpoints_serve_precomputed_rows_with_empty_snapshots`. Do not run the watch job in these tests. Do not insert `timetable_snapshots`.

Freeze `app.departures.now_warsaw` to the case’s `generated_at`. The countdown helper must use that value, so freezing the departures clock is enough. Also freeze `app.timetable.now_warsaw` to the same instant if any helper still calls it.

`PLK_API_KEY=test-key`. Assert the key never appears in the body.

For every `200` case, assert the stubbed schedules and operations routes were called with the same query shape as the existing happy-path test, and assert **zero** extra PKP calls. A departures request must not call `/api/v1/schedules` beyond the existing today..tomorrow window, and must not call operations more than the existing pagination requires.

Required cases:

1. **No change, fresh watch.** Meta `last_success_at` = frozen now. `timetable_changes` empty. `200`, trains unchanged, all three fields `null`.
2. **Persistent in 73 days + temporary in 10 days.** Freeze today `2026-12-31`. Insert significant persistent `effective_date=2027-03-14`, `valid_to=NULL`. Insert significant temporary `2027-01-10`..`2027-01-16`. Expect `perm_change_days=73`, `temp_change_days=10`, `temp_change_until=null`.
3. **Temporary active until 6.02.** Freeze today `2027-01-20`. Same March persistent row. Temporary `2027-01-10`..`2027-02-06`. Expect `perm_change_days=53`, `temp_change_days=null`, `temp_change_until="6.02"`.
4. **Day-0 persistent.** Freeze today `2027-03-14`. Persistent row that date, `first_seen_at` equal to today (same-day first seen must still count). Expect `perm_change_days=0`.
5. **Day-0 temporary start is active.** Freeze today `2027-01-10`. Temporary `2027-01-10`..`2027-02-06`. Expect `temp_change_until="6.02"`, `temp_change_days=null`.
6. **Last active day.** Freeze today `2027-02-06`. Same temporary row. Expect `temp_change_until="6.02"`.
7. **Day after `valid_to`.** Freeze today `2027-02-07`. Temporary fields both `null` when no later temporary row exists.
8. **Two active temporary rows.** Freeze today inside both ranges. `valid_to` `2027-01-16` and `2027-02-06`. Expect `temp_change_until="6.02"`.
9. **Minor rows ignored.** Insert `significant=0` persistent and temporary rows that would otherwise be nearest. Expect them not to affect the three fields. A significant later row still wins.
10. **Revision ignored.** Insert `kind=revision`, `significant=1`, `effective_date` tomorrow. Fields stay `null` if no persistent/temporary significant row exists.
11. **`next_annual_timetable_published` counts as persistent.** Insert that kind, `significant=1`, `effective_date=2027-12-12`, no other persistent row. Freeze today `2026-12-31`. Expect `perm_change_days=346`.
12. **Past persistent ignored.** Persistent `effective_date` yesterday, another on a future date. Expect days to the future row.
13. **Tables missing.** Point `PLK_LOG_DB_PATH` at a fresh file and drop / never create `timetable_changes` and `timetable_watch_meta` after the request’s `plk_logs` setup, or use a DB that has `plk_logs` only. `200`, three fields `null`, trains present. The handler must not `CREATE` the timetable tables.
14. **Watch never succeeded.** Tables exist, `last_success_at` NULL. `200` + three `null`s.
15. **Stale watch.** `last_success_at` older than 48 h, with otherwise valid future rows. `200` + three `null`s. `GET /api/v1/timetable-changes` on the same DB still returns `503`.
16. **Unreadable DB.** Make the countdown read fail (for example monkeypatch the helper’s connection to raise `sqlite3.Error`). `200` + three `null`s + live trains.
17. **Upstream failure unchanged.** Schedules timeout still `503` `{"error":"upstream_unavailable"}` with no countdown fields.
18. **Existing `/api/v1/timetable-changes` tests stay green.**

Also assert a successful departures body still contains `from`, `to`, `generated_at`, and `departures`, and that the new keys are top-level siblings, not nested.

---

## 6. Firmware layout (212 × 104)

Use the default Adafruit GFX font. Size 1 advance is 6×8 px per character, size 2 is 12×16, size 4 is 24×32. `setTextWrap(false)`. Colors: `INKPLATE2_WHITE`, `INKPLATE2_BLACK`, `INKPLATE2_RED`. Background white. Keep every glyph inside `x=0..211`, `y=0..103`.

Add to `firmware/include/config.h`:

| Constant | Value | Meaning |
| --- | --- | --- |
| `CHANGE_ALERT_DAYS` | `7` | Countdown values `0..7` are red. |
| `CHANGE_COL_X` | `160` | Left edge of the column, inclusive. |
| `CHANGE_COL_Y` | `15` | Top edge of the column, inclusive. First row below the header divider at `y=14`. |
| `CHANGE_COL_W` | `52` | Outer width. Right edge inclusive = `211`. |
| `CHANGE_COL_H` | `89` | Outer height. Bottom edge inclusive = `103`. |
| `CHANGE_COL_INNER_X` | `161` | First inner pixel. |
| `CHANGE_COL_INNER_W` | `50` | Inner width of the column. |
| `CHANGE_ROW_H` | `43` | Inner height of each row. |
| `CHANGE_ROW1_INNER_Y` | `16` | First inner pixel of the top row. |
| `CHANGE_SEP_Y` | `59` | 1 px separator between the two rows. |
| `CHANGE_ROW2_INNER_Y` | `60` | First inner pixel of the bottom row. |
| `LEFT_CONTENT_MAX_X` | `156` | Last x allowed for trains, badges, and empty-state text. |
| `TRAIN1_BADGE_X` | `2` | Train #1 badge left edge. |
| `TRAIN1_BADGE_Y` | `58` | Train #1 badge baseline, size 2. |
| `TRAIN2_Y` | `80` | Fixed train #2 baseline. Was `74`. |
| `TRAIN2_BADGE_X` | `68` | Train #2 badge left edge, immediately after the size-2 time. |
| `TEMP_CHANGE_UNTIL_MAX` | `6` | Max stored chars; buffer size 7 including NUL. |

`MAX_DEPARTURES` stays 2. Sleep constants stay unchanged. `DISPLAY_WIDTH` stays 212. `DISPLAY_HEIGHT` stays 104.

### 6.1 Pixel map

```
x: 0                                         156 160              211
y=0   +--------------------------------------+---+----------------+
      | STANIATKI -> KRAKOW            16:52 |   |                |  header y=3, size 1
y=14  |--------------------------------------+---+----------------|  divider
y=15  |                                      |   |+--------------+|
y=22  | 08:14  (size 4, x=2..121, y=22..53)  |   ||    ZMIANA    ||  label size 1, y=24
      |                                      |   ||     73d      ||  value size 2, y=34
y=58  | +20m   (size 2, x=2.., y=58..73)     |   |+--------------+|  separator y=59
y=60  |                                      |   ||    TYMCZ     ||  label size 1, y=68
y=80  | 09:02  +3m  (size 2, y=80..95)       |   ||     10d      ||  value size 2, y=78
      |        time x=2..61, badge x=68..    |   ||              ||
y=103 |                                      |   |+--------------+|
      +--------------------------------------+---+----------------+
```

Column geometry, 1 px black border and 1 px separator:

```
outer:          x=160..211, y=15..103     width 52, height 89
inner:          x=161..210                50 px
top border:     y=15
row 1 inner:    y=16..58                  43 px
separator:      y=59
row 2 inner:    y=60..102                 43 px
bottom border:  y=103
right border:   x=211
left border:    x=160
gap to left UI: x=157..159
```

`1 + 43 + 1 + 43 + 1 = 89`. `15 + 89 - 1 = 103`. `160 + 52 - 1 = 211`.

Draw:

```
drawRect(160, 15, 52, 89, INKPLATE2_BLACK)
drawFastHLine(160, 59, 52, INKPLATE2_BLACK)
```

`drawRect(x, y, w, h)` paints `x .. x+w-1` and `y .. y+h-1`.

Vertical centering inside a 43 px row. The content block is label 8 px + 2 px gap + value slot 16 px = 26 px. `(43 - 26) / 2 = 8`, with the leftover 1 px below the block.

Top row, inner `y=16..58`:

- Label cursor `y = 16 + 8 = 24`. Label occupies `y=24..31`.
- Value slot `y=34..49`. Size-2 value cursor `y=34`.
- Size-1 value (`do D.MM`) is centered in that 16 px slot: cursor `y = 34 + (16-8)/2 = 38`.
- Space below the value slot: `y=50..58`.

Bottom row, inner `y=60..102`:

- Label cursor `y = 60 + 8 = 68`. Label occupies `y=68..75`.
- Value slot `y=78..93`. Size-2 value cursor `y=78`.
- Size-1 value cursor `y = 78 + 4 = 82`.
- Space below the value slot: `y=94..102`.

The label cursor stays fixed when the value switches from size 2 to size 1, so `TYMCZ` does not jump.

Horizontal centering inside inner `x=161..210` (50 px). Cursor x = `161 + (50 - text_width) / 2`.

Labels, size 1:

- `ZMIANA` = 36 px. Cursor `(168, 24)`. Occupies `x=168..203`.
- `TYMCZ` = 30 px. Cursor `(171, 68)`. Occupies `x=171..200`.

Values, size 2:

- `73d` / `10d` = 36 px. Cursor x = `168`.
- `7d` = 24 px. Cursor x = `161 + 13 = 174`.
- `dzis` = 48 px. Cursor x = `162`. Occupies `x=162..209`. 1 px inset each side.
- `343d` = 48 px. Same cursor x = `162`.
- `-` = 12 px. Cursor x = `161 + 19 = 180`.

Values, size 1:

- `do 6.02` = 42 px. Cursor `(165, 82)`.
- `do 30.11` = 48 px. Cursor `(162, 82)`. Occupies `x=162..209`.

Header clearance:

- Title occupies `x=2..115`, `y=3..10`. Column starts at `x=160`, `y=15`. No overlap.
- Clock occupies `x=180..209`, `y=3..10`. It sits above the column. The column top border is `y=15`. Gap `y=11..14`. No overlap.
- Divider stays at `y=14` across the full width. The column starts on the next row.

Train #1:

- Time unchanged: cursor `(2, 22)`, size 4, box `x=2..121`, `y=22..53`. Ends 38 px left of the column.
- Badge only when `cancelled` or `delay_min > 0`. Cursor `(2, 58)`, size 2, red, box `y=58..73`.
- `ODWOLANY` size 2 = 96 px, box `x=2..97`.
- `+5m` = 36 px, box `x=2..37`. `+10m` / `+99m` = 48 px, box `x=2..49`. `+100m` = 60 px, box `x=2..61`.
- All of those end well before `x=156`.
- Time ends `y=53`. Badge starts `y=58`. Gap `y=54..57`.
- When train #1 is on time, leave `y=54..79` blank. Do not move train #2 up.

Train #2, fixed `y=80`:

- Time cursor `(2, 80)`, size 2, box `x=2..61`, `y=80..95`.
- Badge cursor `(68, 80)`, size 2, red, same `y=80..95`.
- 6 px gap between the time (`x` ends 61) and the badge (`x` starts 68).
- `ODW` = 36 px, box `x=68..103`.
- `+5m` = 36 px, box `x=68..103`.
- `+10m` / `+99m` = 48 px, box `x=68..115`.
- `+100m` = 60 px, box `x=68..127`. 29 px remain before `x=156`.
- Badge row of train #1 ends `y=73`. Train #2 starts `y=80`. Gap `y=74..79`.
- Train #2 ends `y=95`. Screen ends `y=103`.

Empty screen, left area only, plus the same column:

- Size 2 `Brak pociagow` is 13 × 12 = 156 px. At `x=2` it would occupy `x=2..157`, which crosses `LEFT_CONTENT_MAX_X`. Use two lines.
- Line 1: `Brak`, size 2, cursor `(2, 32)`, box `x=2..49`, `y=32..47`.
- Line 2: `pociagow`, size 2, cursor `(2, 52)`, box `x=2..97`, `y=52..67`.
- Clock: size 1, cursor `(2, 72)`, box `x=2..31`, `y=72..79`.
- All three stay inside `x=0..156` and `y=15..103`.

Error screen: unchanged. No column. Current error strings may extend past `x=156`; that screen does not draw the column.

### 6.2 Worst-case sketches

Three-digit persistent countdown, temporary still far, both black (`days > 7`):

```
                 +--------+
                 | ZMIANA |
                 |  343d  |   size 2, black, 48 px
                 +--------+
                 | TYMCZ  |
                 |  120d  |   size 2, black, 48 px
                 +--------+
```

Both inside the alert window, both red:

```
                 +--------+
                 | ZMIANA |
                 |   7d   |   size 2, INKPLATE2_RED
                 +--------+
                 | TYMCZ  |
                 |   3d   |   size 2, INKPLATE2_RED
                 +--------+
```

Day 0 persistent, temporary active until 30.11, both red:

```
                 +--------+
                 | ZMIANA |
                 |  dzis  |   size 2, red, 48 px
                 +--------+
                 | TYMCZ  |
                 |do 30.11|   size 1, red, 48 px
                 +--------+
```

No change / unusable watch:

```
                 +--------+
                 | ZMIANA |
                 |   -    |   size 2, black
                 +--------+
                 | TYMCZ  |
                 |   -    |   size 2, black
                 +--------+
```

Full success screen, two trains, train #1 delayed, train #2 on time, persistent in 73 days, temporary in 10 days:

```
 STANIATKI -> KRAKOW                         16:52
--------------------------------------------------+--------+
 16:45                                            | ZMIANA |
                                                  |  73d   |
 +20m                                             +--------+
                                                  | TYMCZ  |
 17:40                                            |  10d   |
                                                  +--------+
```

`16:45` is red because `delay_min > 0`. `+20m` is red, size 2, at `(2, 58)`. Train #2 `17:40` is black at `(2, 80)`. Column values are black because 73 and 10 are both `> 7`. The header clock stays at the top right, above the column.

Train #1 cancelled, train #2 delayed `+100m`, both countdowns red, temporary active:

```
 STANIATKI -> KRAKOW                         07:15
--------------------------------------------------+--------+
 08:14                                            | ZMIANA |
                                                  |  dzis  |
 ODWOLANY                                         +--------+
                                                  | TYMCZ  |
 09:02  +100m                                     |do 30.11|
                                                  +--------+
```

`08:14` and `ODWOLANY` are red. `ODWOLANY` is size 2 at `(2, 58)`, box `x=2..97`. `09:02` is red. `+100m` is size 2 at `(68, 80)`, box `x=68..127`. `dzis` is size 2 red. `do 30.11` is size 1 red.

Empty screen:

```
 STANIATKI -> KRAKOW                         23:40
--------------------------------------------------+--------+
                                                  | ZMIANA |
 Brak                                             |  73d   |
 pociagow                                         +--------+
 23:40                                            | TYMCZ  |
                                                  |  10d   |
                                                  +--------+
```

`Brak` at `(2, 32)`, `pociagow` at `(2, 52)`, clock at `(2, 72)`. The column is drawn. Nothing in the left area crosses `x=156`.

### 6.3 Color and text rules

Labels `ZMIANA` and `TYMCZ`: size 1, `INKPLATE2_BLACK`. Borders and separator: `INKPLATE2_BLACK`.

Top row (`perm_change_days`):

| Input | Text | Size | Color |
| --- | --- | --- | --- |
| `null` / missing | `-` | 2 | black |
| `0` | `dzis` | 2 | red |
| `1..7` | `{n}d` | 2 | red |
| `8..999` | `{n}d` | 2 | black |
| `> 999` | `999d` | 2 | black |

Bottom row:

| Input | Text | Size | Color |
| --- | --- | --- | --- |
| `temp_change_until` non-empty | `do ` + until, e.g. `do 6.02` | 1 | red always |
| else `temp_change_days` null | `-` | 2 | black |
| else `0` | `dzis` | 2 | red |
| else `1..7` | `{n}d` | 2 | red |
| else `8..999` | `{n}d` | 2 | black |

If a buggy payload sets both temporary fields, `temp_change_until` wins.

`CHANGE_ALERT_DAYS` is the inclusive upper bound for red countdown values. Day 0 is red because `0 <= 7`. Active `do D.MM` is red even when `valid_to` is more than 7 days away: the disruption is already in effect.

All drawn strings are ASCII. Run them through the existing `polish_to_ascii` helper anyway.

### 6.4 Pure formatter

Host-compilable, no `Inkplate.h`. Declare in `firmware/src/display_ui.h`, define in `display_ui.cpp` outside the `ARDUINO` block (same pattern as `polish_to_ascii`):

```cpp
struct ChangeCellView {
    char text[9];   // "do 30.11" = 8 chars + NUL
    uint8_t size;   // 1 or 2
    bool red;
};

ChangeCellView format_change_cell(bool has_days, int days, const char *until);
```

- `until` non-NULL and non-empty → active temporary rendering. Ignore `has_days` / `days`.
- Else if `!has_days` → `-`.
- Else format the day rules above. Clamp `days < 0` to the `-` path; the parser should already have rejected negatives, and the formatter stays defensive.

Also add a host-compilable centering helper, used by the Arduino draw path:

```cpp
int change_col_text_x(int text_width_px);
// returns 161 + (50 - text_width_px) / 2
```

Native tests call both helpers directly. `draw_change_column` is Arduino-only and uses them for both rows.

---

## 7. Firmware parsing, structs, hash

### 7.1 Structs

Extend `DeparturesResponse` in `firmware/src/api_client.h`:

```cpp
struct DeparturesResponse {
    char generated_at[32];
    Departure departures[MAX_DEPARTURES];
    int count;
    bool has_perm_change_days;
    int perm_change_days;
    bool has_temp_change_days;
    int temp_change_days;
    char temp_change_until[TEMP_CHANGE_UNTIL_MAX + 1];  // empty string = null
};
```

`memset` of the response already zeroes the new fields. Empty `temp_change_until` means null.

### 7.2 Parse rules

After the existing required-field checks succeed, read the three optional keys. A missing key, JSON `null`, wrong type, or out-of-range value sets that field to the null state. It does **not** fail the parse. Older API bodies without these keys must still parse and draw trains.

- `perm_change_days`: accept only a JSON int `>= 0`. Otherwise `has_perm_change_days = false`.
- `temp_change_days`: same.
- `temp_change_until`: accept only a JSON string of length 1..6 that matches `D.MM` or `DD.MM` (one or two digits, a dot, exactly two digits). Otherwise store `""`.
- If both temporary fields are present, keep both in the struct; rendering prefers `until`.

`HTTP_BODY_MAX_BYTES` stays 4096. The added JSON is well under 80 bytes.

### 7.3 Content hash

`content_hash_success` currently builds a canonical string in a 96-byte buffer. Enlarge the buffer to **160** bytes and append:

```
|p=<perm or ->|t=<temp days or ->|u=<until or ->
```

Examples:

- missing fields: `|p=-|t=-|u=-`
- `73` / `10` / null: `|p=73|t=10|u=-`
- `0` / null / `6.02`: `|p=0|t=-|u=6.02`

Hash empty screens with the same suffix. `screen_kind_for_success` stays `SCREEN_KIND_EMPTY` when `count == 0`, and the empty screen now draws the column, so the empty-screen hash must change when the countdown changes.

Do **not** hash `generated_at`, `in_minutes`, or `estimated`. Sleep calculation stays based only on the next non-cancelled `in_minutes`.

A countdown that ticks from `8` to `7` changes both the text and the color, so the hash change causes one redraw on the next normal wake. No midnight wakeup is added. If the board sleeps across midnight and the next train-driven wake is after 07:30, the daily job has usually already stored the new day counts; the wake fetches them and redraws if the hash changed.

Error-screen hash stays unchanged.

### 7.4 Render hook

`draw_success_screen` and `draw_empty_screen` both call `draw_change_column(display, resp)` after the existing content. `draw_train1` draws the badge at `(TRAIN1_BADGE_X, TRAIN1_BADGE_Y)` when a badge is needed. `draw_train2` uses `TRAIN2_Y` (`80`) for the time and `TRAIN2_BADGE_X` (`68`) for the badge. `main.cpp` lifecycle, Wi-Fi, and sleep stay as they are.

---

## 8. Native firmware tests

Extend `firmware/test/test_parser/test_main.cpp`. `pio test -e native` must cover the existing cases plus:

Parsing:

- Payload with `perm_change_days=73`, `temp_change_days=10`, `temp_change_until=null` fills the struct.
- Payload with `temp_change_until="6.02"` and `temp_change_days=null`.
- Payload with all three JSON `null`.
- Older payload with the three keys absent: parse succeeds, all three treated as null. Existing two-train fixture `TWO_ON_TIME` is this case; update that test to assert the null state.
- Wrong types (`"73"`, `true`, `1.5`) treated as null, parse still succeeds.
- Negative days treated as null.
- `temp_change_until` longer than 6 chars treated as null.
- `temp_change_until` with a bad shape (`6.2`, `06.02.2027`, `6-02`) treated as null.
- `temp_change_until="30.11"` accepted.

Hash:

- Two payloads that differ only in `generated_at` / `in_minutes` still hash equal when the three countdown fields match.
- Changing `perm_change_days` changes the hash.
- Changing `temp_change_days` changes the hash.
- Changing `temp_change_until` changes the hash.
- Absent fields and explicit JSON `null`s hash equal.
- Empty `departures` hash changes when a countdown field changes.
- Sleep tests stay unchanged: countdown fields do not affect `compute_sleep_seconds`.

`format_change_cell`:

- `has_days=false` → `-`, size 2, not red.
- `days=0` → `dzis`, size 2, red.
- `days=7` → `7d`, size 2, red.
- `days=8` → `8d`, size 2, not red.
- `days=73` → `73d`, size 2, not red.
- `days=343` → `343d`, size 2, not red.
- `until="6.02"` → `do 6.02`, size 1, red, even if `days=10` is also passed.
- `until="30.11"` → `do 30.11`, size 1, red.
- `strlen(text) <= 8` for every case above.

`change_col_text_x`:

- width 36 (`ZMIANA`, `73d`) → `168`
- width 30 (`TYMCZ`) → `171`
- width 48 (`dzis`, `343d`, `do 30.11`) → `162`
- width 42 (`do 6.02`) → `165`
- width 12 (`-`) → `180`
- width 24 (`7d`) → `174`
- for every width above, `x >= 161` and `x + width - 1 <= 210`

Then `pio run -e inkplate2` must build.

---

## 9. Files the implementation change touches

| Path | Change |
| --- | --- |
| `app/timetable.py` | Add the SELECT helper and `D.MM` formatter. No snapshot reads. No `ensure_tables` on this path. |
| `app/main.py` | After a successful departures payload, merge the three fields. Catch helper failure. |
| `tests/test_departures_change_fields.py` | Cases in §5. |
| `tests/test_api.py` | Only if an assertion needs the new keys. Train behaviour stays. |
| `firmware/include/config.h` | Constants in §6. |
| `firmware/src/api_client.h` / `.cpp` | Struct fields, optional parse, hash suffix, larger canonical buffer. |
| `firmware/src/display_ui.h` / `.cpp` | Formatter, centering helper, column draw, train #1 badge under the time, train #2 at `y=80` with the badge at `x=68`, empty-screen two-line text. |
| `firmware/test/test_parser/test_main.cpp` | Cases in §8. |
| `docs/api-plan.md` | Document the three fields on the departures contract. Note that departures may SELECT countdown fields and still must not serve snapshots or fail when the watch is stale. |
| `docs/firmware-plan.md` | Document the right-edge column, relocated badges, fixed train #2 `y`, hash suffix, and native tests. |
| `docs/timetable-changes-plan.md` | Replace the “firmware countdown out of scope” line with a pointer to this plan. The watch job and the two timetable endpoints stay unchanged. |
| `README.md` | One sentence: departures JSON includes the three countdown fields when the watch is fresh. |
| `AGENTS.md` | Already points at this plan after the planning change. Implementation keeps that pointer. |

No new Python dependency. No new firmware library. No schema change. No new env var. `Dockerfile` already copies `app/`.

---

## 10. Implementation order

1. Add `departures_change_fields` in `app/timetable.py` and call it from the departures handler.
2. Add `tests/test_departures_change_fields.py` and run `uv run pytest`.
3. Update `docs/api-plan.md` so the live contract matches the new `200` body.
4. Extend firmware parse, hash, formatter, and layout.
5. `pio test -e native`, then `pio run -e inkplate2`.
6. Update `docs/firmware-plan.md`, `docs/timetable-changes-plan.md`, and `README.md`.
7. Manual hardware checklist in §11 when a board and a fresh watch DB are available.

---

## 11. Manual verification

API, with a real `PLK_API_KEY` and a DB the watch job has completed:

- [ ] `uv run pytest` passes, including §5.
- [ ] `curl -sS "http://127.0.0.1:8000/api/v1/departures?limit=2"` returns `200` and the three new keys.
- [ ] With the watch timer healthy, the integers match `effective_date - today` for the rows shown by `GET /api/v1/timetable-changes`.
- [ ] Stop the watch / point at an empty DB: departures still `200`, three fields `null`, trains still live.
- [ ] `GET /api/v1/timetable-changes` still `503` when the watch is stale. Departures does not.
- [ ] Departures access logs still show only the existing schedules + operations upstream calls.

Firmware:

- [ ] `pio test -e native` passes §8.
- [ ] `pio run -e inkplate2` builds.
- [ ] Header title stays left and the clock stays top-right, above the column, with no overlap.
- [ ] Train #1 time is unchanged: size 4 at `(2, 22)`. Red `+Xm` or `ODWOLANY` sits under that time at `(2, 58)`, size 2, and stays left of the column.
- [ ] Train #1 on time leaves the badge row blank. Train #2 stays at `y=80`.
- [ ] Train #2 time is size 2 at `(2, 80)`. Its `+Xm` / `ODW` badge starts at `x=68`. A `+100m` badge ends before the column.
- [ ] Column is glued to the right edge: `ZMIANA` on top, `TYMCZ` below, black border and separator, values matching the API.
- [ ] `dzis` on the effective date. `do 6.02` (or the live `valid_to`) while a temporary change is active, size 1, red.
- [ ] Values `> 7` black; `0..7` red.
- [ ] Missing / null fields draw `-` / `-`.
- [ ] Empty train list shows `Brak` / `pociagow` in the left area and still draws the column.
- [ ] Error screen unchanged, no column.
- [ ] A wake whose trains and countdowns are unchanged skips `display.display()`.
- [ ] A wake whose countdown text or color changed redraws once.
- [ ] Sleep interval still follows the next non-cancelled `in_minutes`. No extra wake at midnight.

---

## 12. Out of scope

- Home Assistant push (timetable-watch Phase 2).
- OTA firmware update.
- The reverse direction Kraków Główny → Staniątki, or any other station pair.
- A dedicated firmware request to `/api/v1/timetable-changes` or `/next`.
- Drawing train lists, official correction names, or change details on the panel.
- Changing watch detection, significance, or the `/next` same-day `first_seen_at` rule.
- Caching departures, adding a `stale` field, or failing departures when the watch is stale.
- Extra daily wakeups, NTP, or partial refresh.
- Non-ASCII labels (`dziś`, `ZMIANA ROZKŁADU`).

---

## 13. Definition of done (implementation change)

- [ ] `GET /api/v1/departures` `200` bodies always include `perm_change_days`, `temp_change_days`, and `temp_change_until` with the types and invariants in §3.
- [ ] Selection matches §4, including day 0, active `valid_to`, latest `valid_to` when several temporary rows overlap, ignored minor/revision rows, and `next_annual_timetable_published` on the persistent cell.
- [ ] Missing, stale, or unreadable watch data yields three `null`s and HTTP `200`. Departures still performs the same live PLK calls and no timetable PLK calls.
- [ ] `uv run pytest` passes.
- [ ] Firmware parses optional fields, hashes them, and draws the §6 right-edge column and left-area train layout with ASCII-only text.
- [ ] `pio test -e native` and `pio run -e inkplate2` succeed.
- [ ] `docs/api-plan.md` and `docs/firmware-plan.md` match the implemented contract and layout.
- [ ] Sleep scheduling is unchanged.
