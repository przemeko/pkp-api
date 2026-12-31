"""Timetable-watch fingerprints, diffs, detection, and SQLite rows.

The daily job is the only writer of snapshots and ready-to-serve change rows.
HTTP handlers may SELECT timetable_changes / timetable_watch_meta and serialize.
They must not read timetable_snapshots or recompute diffs.
GET /api/v1/departures may SELECT countdown fields from those same tables.
A missing, stale, or unreadable watch must not fail the live departures payload.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from app.config import Settings
from app.departures import parse_departure_clock
from app.holidays import is_polish_holiday, is_special_day

logger = logging.getLogger("timetable_watch")

WARSAW = ZoneInfo("Europe/Warsaw")
CORRECTIONS_PATH = Path(__file__).resolve().parent / "data" / "plk_corrections.json"

_CREATE_SNAPSHOTS = """
CREATE TABLE IF NOT EXISTS timetable_snapshots (
    service_date TEXT PRIMARY KEY,
    fetched_at INTEGER NOT NULL,
    fingerprint_json TEXT NOT NULL,
    fingerprint_hash TEXT NOT NULL,
    prev_fetched_at INTEGER,
    prev_fingerprint_json TEXT,
    prev_fingerprint_hash TEXT
)
"""

_CREATE_CHANGES = """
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
)
"""

_CREATE_CHANGES_INDEX = """
CREATE INDEX IF NOT EXISTS idx_timetable_changes_kind_effective
ON timetable_changes (kind, effective_date)
"""

_CREATE_META = """
CREATE TABLE IF NOT EXISTS timetable_watch_meta (
    id INTEGER PRIMARY KEY CHECK (id = 1),
    last_success_at INTEGER,
    last_attempt_at INTEGER,
    last_nonempty_date TEXT,
    official_status_json TEXT
)
"""


def now_warsaw() -> datetime:
    return datetime.now(WARSAW)


def load_corrections() -> dict:
    with CORRECTIONS_PATH.open(encoding="utf-8") as handle:
        payload = json.load(handle)
    if not isinstance(payload, dict):
        raise ValueError("plk_corrections.json must be an object")
    return payload


def connect(db_path: str) -> sqlite3.Connection:
    parent = os.path.dirname(db_path)
    if parent:
        os.makedirs(parent, exist_ok=True)
    connection = sqlite3.connect(db_path, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA busy_timeout=5000")
    return connection


def ensure_tables(connection: sqlite3.Connection) -> None:
    connection.execute(_CREATE_SNAPSHOTS)
    connection.execute(_CREATE_CHANGES)
    connection.execute(_CREATE_CHANGES_INDEX)
    connection.execute(_CREATE_META)
    connection.execute(
        "INSERT OR IGNORE INTO timetable_watch_meta (id) VALUES (1)"
    )


def _as_int(value: object) -> int | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str) and value.strip().lstrip("-").isdigit():
        return int(value)
    return None


def _blank_to_none(value: object) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    if text == "":
        return None
    return text


def _clock_hhmm(value: object) -> str:
    clock = parse_departure_clock(value)
    if clock is None:
        return ""
    return clock.strftime("%H:%M")


def _day_offset(value: object) -> int:
    parsed = _as_int(value)
    if parsed is None:
        return 0
    return parsed


def _find_station(stations: object, station_id: int) -> dict | None:
    if not isinstance(stations, list):
        return None
    for stop in stations:
        if isinstance(stop, dict) and _as_int(stop.get("stationId")) == station_id:
            return stop
    return None


def _platform_and_track(from_stop: dict, operating_date: str) -> tuple[str, str]:
    variants = from_stop.get("platformVariants")
    if isinstance(variants, list):
        for variant in variants:
            if not isinstance(variant, dict):
                continue
            dates = variant.get("operatingDates")
            if isinstance(dates, list) and operating_date in dates:
                return (
                    _blank_to_none(variant.get("departurePlatform")) or "",
                    _blank_to_none(variant.get("departureTrack")) or "",
                )
    return (
        _blank_to_none(from_stop.get("departurePlatform")) or "",
        _blank_to_none(from_stop.get("departureTrack")) or "",
    )


def _train_number(from_stop: dict, route: dict) -> str | None:
    departure_number = _blank_to_none(from_stop.get("departureTrainNumber"))
    if departure_number is not None:
        return departure_number
    return _blank_to_none(route.get("nationalNumber"))


def _category(from_stop: dict, route: dict) -> str:
    category = _blank_to_none(from_stop.get("departureCommercialCategory"))
    if category is not None:
        return category
    return _blank_to_none(route.get("commercialCategorySymbol")) or ""


def canonical_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), sort_keys=True)


def fingerprint_hash(trains: list[dict]) -> str:
    return hashlib.sha256(canonical_json(trains).encode("utf-8")).hexdigest()


def sort_trains(trains: list[dict]) -> list[dict]:
    return sorted(
        trains,
        key=lambda item: (
            item["dep_day"],
            item["dep"],
            item["train_number"],
            item["carrier"],
        ),
    )


def dates_inclusive(start: date, end: date) -> list[date]:
    days: list[date] = []
    cursor = start
    while cursor <= end:
        days.append(cursor)
        cursor += timedelta(days=1)
    return days


def build_fingerprints(
    routes: list,
    window_dates: set[str],
    settings: Settings,
) -> dict[str, list[dict]]:
    by_date: dict[str, list[dict]] = {day: [] for day in window_dates}

    for route in routes:
        if not isinstance(route, dict):
            continue
        stations = route.get("stations")
        from_stop = _find_station(stations, settings.from_station_id)
        to_stop = _find_station(stations, settings.to_station_id)
        if from_stop is None or to_stop is None:
            continue
        if parse_departure_clock(from_stop.get("departureTime")) is None:
            continue
        from_order = _as_int(from_stop.get("orderNumber"))
        to_order = _as_int(to_stop.get("orderNumber"))
        if from_order is None or to_order is None or from_order >= to_order:
            continue

        operating_dates = route.get("operatingDates")
        if not isinstance(operating_dates, list):
            continue

        train_number = _train_number(from_stop, route)
        if train_number is None:
            logger.warning("dropping route with no train number")
            continue

        for operating_date in operating_dates:
            if not isinstance(operating_date, str) or operating_date not in window_dates:
                continue
            platform, track = _platform_and_track(from_stop, operating_date)
            by_date[operating_date].append(
                {
                    "train_number": train_number,
                    "carrier": _blank_to_none(route.get("carrierCode")) or "",
                    "category": _category(from_stop, route),
                    "dep": _clock_hhmm(from_stop.get("departureTime")),
                    "dep_day": _day_offset(from_stop.get("departureDay")),
                    "arr": _clock_hhmm(to_stop.get("arrivalTime")),
                    "arr_day": _day_offset(to_stop.get("arrivalDay")),
                    "platform": platform,
                    "track": track,
                }
            )

    for day, trains in by_date.items():
        numbers = [item["train_number"] for item in trains]
        if len(numbers) != len(set(numbers)):
            logger.warning("duplicate train numbers on %s", day)
        by_date[day] = sort_trains(trains)
    return by_date


def _clock_minutes(clock: str, day_offset: int) -> int | None:
    if clock == "" or len(clock) < 4:
        return None
    try:
        hours = int(clock[0:2])
        minutes = int(clock[3:5])
    except ValueError:
        return None
    return day_offset * 1440 + hours * 60 + minutes


def _delta_min(before: dict, after: dict, clock_key: str, day_key: str) -> int | None:
    before_min = _clock_minutes(before[clock_key], before[day_key])
    after_min = _clock_minutes(after[clock_key], after[day_key])
    if before_min is None or after_min is None:
        return None
    return after_min - before_min


def _pair_key(train: dict) -> tuple:
    return (train["train_number"], train["carrier"], train["dep"], train["dep_day"])


def _index_by_number(trains: list[dict]) -> dict[str, list[dict]]:
    grouped: dict[str, list[dict]] = {}
    for train in trains:
        grouped.setdefault(train["train_number"], []).append(train)
    return grouped


def _match_trains(
    before: list[dict], after: list[dict]
) -> tuple[list[tuple[dict, dict]], list[dict], list[dict]]:
    before_groups = _index_by_number(before)
    after_groups = _index_by_number(after)
    numbers = set(before_groups) | set(after_groups)
    matched: list[tuple[dict, dict]] = []
    added: list[dict] = []
    removed: list[dict] = []

    for number in numbers:
        left = list(before_groups.get(number, []))
        right = list(after_groups.get(number, []))
        if len(left) == 1 and len(right) == 1:
            matched.append((left[0], right[0]))
            continue
        if len(left) > 1 or len(right) > 1:
            logger.warning("pairing duplicate train number %s by carrier/dep", number)
        unused_right = list(right)
        for train in left:
            pair_index = None
            for index, candidate in enumerate(unused_right):
                if _pair_key(candidate) == _pair_key(train):
                    pair_index = index
                    break
            if pair_index is None and unused_right:
                pair_index = 0
            if pair_index is None:
                removed.append(train)
            else:
                matched.append((train, unused_right.pop(pair_index)))
        added.extend(unused_right)
    return matched, added, removed


def _primary_changed(before: dict, after: dict) -> bool:
    return (
        before["carrier"] != after["carrier"]
        or before["dep"] != after["dep"]
        or before["dep_day"] != after["dep_day"]
        or before["arr"] != after["arr"]
        or before["arr_day"] != after["arr_day"]
    )


def _minor_changed(before: dict, after: dict) -> bool:
    return (
        before["category"] != after["category"]
        or before["platform"] != after["platform"]
        or before["track"] != after["track"]
    )


def _changed_detail(before: dict, after: dict) -> dict:
    return {
        "train_number": before["train_number"],
        "before": {
            "departure": before["dep"],
            "arrival": before["arr"],
            "dep_day": before["dep_day"],
            "arr_day": before["arr_day"],
        },
        "after": {
            "departure": after["dep"],
            "arrival": after["arr"],
            "dep_day": after["dep_day"],
            "arr_day": after["arr_day"],
        },
        "dep_delta_min": _delta_min(before, after, "dep", "dep_day"),
        "arr_delta_min": _delta_min(before, after, "arr", "arr_day"),
    }


def _http_train(detail: dict) -> dict:
    before = detail.get("before")
    after = detail.get("after")
    http_before = None
    http_after = None
    if isinstance(before, dict):
        http_before = {
            "departure": before.get("departure", ""),
            "arrival": before.get("arrival", ""),
        }
    if isinstance(after, dict):
        http_after = {
            "departure": after.get("departure", ""),
            "arrival": after.get("arrival", ""),
        }
    return {
        "train_number": detail["train_number"],
        "before": http_before,
        "after": http_after,
        "dep_delta_min": detail.get("dep_delta_min"),
        "arr_delta_min": detail.get("arr_delta_min"),
    }


def diff_fingerprints(before: list[dict], after: list[dict]) -> dict:
    matched, added, removed = _match_trains(before, after)
    changed: list[dict] = []
    minor: list[dict] = []
    for left, right in matched:
        if _primary_changed(left, right):
            changed.append(_changed_detail(left, right))
        elif _minor_changed(left, right):
            minor.append(
                {
                    "train_number": left["train_number"],
                    "before": {
                        "category": left["category"],
                        "platform": left["platform"],
                        "track": left["track"],
                    },
                    "after": {
                        "category": right["category"],
                        "platform": right["platform"],
                        "track": right["track"],
                    },
                }
            )

    def _by_number(item: dict) -> str:
        return item["train_number"]

    added_details = [
        {
            "train_number": train["train_number"],
            "after": {
                "departure": train["dep"],
                "arrival": train["arr"],
                "dep_day": train["dep_day"],
                "arr_day": train["arr_day"],
            },
        }
        for train in added
    ]
    removed_details = [
        {
            "train_number": train["train_number"],
            "before": {
                "departure": train["dep"],
                "arrival": train["arr"],
                "dep_day": train["dep_day"],
                "arr_day": train["arr_day"],
            },
        }
        for train in removed
    ]
    changed.sort(key=_by_number)
    added_details.sort(key=_by_number)
    removed_details.sort(key=_by_number)
    minor.sort(key=_by_number)
    trains = [_http_train(item) for item in changed]
    for item in added_details:
        trains.append(
            {
                "train_number": item["train_number"],
                "before": None,
                "after": {
                    "departure": item["after"]["departure"],
                    "arrival": item["after"]["arrival"],
                },
                "dep_delta_min": None,
                "arr_delta_min": None,
            }
        )
    for item in removed_details:
        trains.append(
            {
                "train_number": item["train_number"],
                "before": {
                    "departure": item["before"]["departure"],
                    "arrival": item["before"]["arrival"],
                },
                "after": None,
                "dep_delta_min": None,
                "arr_delta_min": None,
            }
        )
    trains.sort(key=_by_number)
    signature_payload = {
        "changed": changed,
        "added": added_details,
        "removed": removed_details,
        "minor": minor,
    }
    return {
        "changed": changed,
        "added": added_details,
        "removed": removed_details,
        "minor": minor,
        "changed_count": len(changed),
        "added_count": len(added_details),
        "removed_count": len(removed_details),
        "minor_count": len(minor),
        "signature": hashlib.sha256(
            canonical_json(signature_payload).encode("utf-8")
        ).hexdigest(),
        "trains": trains,
        "primary_empty": len(changed) == 0
        and len(added_details) == 0
        and len(removed_details) == 0,
        "any_empty": len(changed) == 0
        and len(added_details) == 0
        and len(removed_details) == 0
        and len(minor) == 0,
    }


def is_significant(diff: dict, threshold: int = 0) -> bool:
    """Time changes and added/removed trains are significant. threshold is unused."""
    del threshold
    return (
        diff["added_count"] > 0
        or diff["removed_count"] > 0
        or diff["changed_count"] > 0
    )


def fingerprint_for(
    fingerprints: dict[str, list[dict]], day: date
) -> list[dict] | None:
    return fingerprints.get(day.isoformat())


def baseline_date(
    day: date,
    fingerprints: dict[str, list[dict]],
    scan_start: date | None = None,
) -> date | None:
    if is_special_day(day):
        return None
    trains = fingerprint_for(fingerprints, day)
    if not trains:
        return None
    for weeks in (7, 14, 21, 28):
        candidate = day - timedelta(days=weeks)
        if scan_start is not None and candidate < scan_start:
            continue
        if is_special_day(candidate):
            continue
        baseline = fingerprint_for(fingerprints, candidate)
        if not baseline:
            continue
        return candidate
    return None


def _parse_iso(value: str) -> date:
    return date.fromisoformat(value)


def _skipped_for_grouping(
    day: date,
    fingerprints: dict[str, list[dict]],
    published_until: date,
) -> bool:
    if is_polish_holiday(day):
        return True
    trains = fingerprint_for(fingerprints, day)
    if trains is None:
        return True
    if not trains:
        return True
    if baseline_date(day, fingerprints) is None:
        return True
    if day > published_until and not trains:
        return True
    return False


def group_streaks(
    candidates: list[date],
    fingerprints: dict[str, list[dict]],
    published_until: date,
) -> list[list[date]]:
    if not candidates:
        return []
    ordered = sorted(candidates)
    streaks: list[list[date]] = []
    current = [ordered[0]]
    for day in ordered[1:]:
        previous = current[-1]
        cursor = previous + timedelta(days=1)
        broken = False
        while cursor < day:
            if cursor not in candidates and not _skipped_for_grouping(
                cursor, fingerprints, published_until
            ):
                broken = True
                break
            cursor += timedelta(days=1)
        if broken:
            streaks.append(current)
            current = [day]
        else:
            current.append(day)
    streaks.append(current)
    return streaks


def persistence_probe(
    start: date, fingerprints: dict[str, list[dict]]
) -> date | None:
    probe = start + timedelta(days=7)
    for _ in range(12):
        trains = fingerprint_for(fingerprints, probe)
        if trains is None or not trains:
            return None
        if is_polish_holiday(probe):
            probe += timedelta(days=7)
            continue
        return probe
    return None


def pre_change_baseline(
    day: date,
    streak_start: date,
    fingerprints: dict[str, list[dict]],
) -> date | None:
    candidate = day - timedelta(days=7)
    for _ in range(12):
        if (
            candidate < streak_start
            and not is_polish_holiday(candidate)
            and fingerprint_for(fingerprints, candidate)
        ):
            return candidate
        candidate -= timedelta(days=7)
    return None


def temporary_valid_to(
    streak_start: date,
    probe: date,
    fingerprints: dict[str, list[dict]],
    *,
    minor_only: bool = False,
) -> date:
    cursor = probe - timedelta(days=1)
    while cursor >= streak_start:
        trains = fingerprint_for(fingerprints, cursor)
        baseline = pre_change_baseline(cursor, streak_start, fingerprints)
        if trains and baseline is not None:
            diff = diff_fingerprints(
                fingerprint_for(fingerprints, baseline) or [], trains
            )
            still_changed = (
                not diff["any_empty"] if minor_only else not diff["primary_empty"]
            )
            if still_changed:
                return cursor
        cursor -= timedelta(days=1)
    return streak_start


def representative_date(
    effective: date, fingerprints: dict[str, list[dict]]
) -> date:
    for offset in range(7):
        day = effective + timedelta(days=offset)
        if day.weekday() >= 5:
            continue
        if is_polish_holiday(day):
            continue
        trains = fingerprint_for(fingerprints, day)
        if trains:
            return day
    return effective


def official_match(effective: date, corrections: dict) -> tuple[bool, str | None]:
    dates = corrections.get("correction_dates") or []
    iso = effective.isoformat()
    if iso in dates:
        return True, iso
    return False, None


def load_stored_snapshots(connection: sqlite3.Connection) -> dict[str, sqlite3.Row]:
    rows = connection.execute("SELECT * FROM timetable_snapshots").fetchall()
    return {row["service_date"]: row for row in rows}


def write_snapshots(
    connection: sqlite3.Connection,
    fingerprints: dict[str, list[dict]],
    fetched_at: int,
    stored: dict[str, sqlite3.Row],
) -> None:
    for service_date, trains in fingerprints.items():
        payload = canonical_json(trains)
        digest = fingerprint_hash(trains)
        existing = stored.get(service_date)
        if existing is None:
            connection.execute(
                """
                INSERT INTO timetable_snapshots (
                    service_date, fetched_at, fingerprint_json, fingerprint_hash
                ) VALUES (?, ?, ?, ?)
                """,
                (service_date, fetched_at, payload, digest),
            )
            continue
        if existing["fingerprint_hash"] == digest:
            connection.execute(
                """
                UPDATE timetable_snapshots
                SET fetched_at = ?
                WHERE service_date = ?
                """,
                (fetched_at, service_date),
            )
            continue
        connection.execute(
            """
            UPDATE timetable_snapshots
            SET prev_fetched_at = fetched_at,
                prev_fingerprint_json = fingerprint_json,
                prev_fingerprint_hash = fingerprint_hash,
                fetched_at = ?,
                fingerprint_json = ?,
                fingerprint_hash = ?
            WHERE service_date = ?
            """,
            (fetched_at, payload, digest, service_date),
        )


def prune_snapshots(connection: sqlite3.Connection, today: date) -> None:
    cutoff = (today - timedelta(days=21)).isoformat()
    connection.execute(
        "DELETE FROM timetable_snapshots WHERE service_date < ?",
        (cutoff,),
    )


def insert_change(
    connection: sqlite3.Connection,
    *,
    kind: str,
    effective_date: str,
    valid_to: str | None,
    compared_with_date: str | None,
    significant: int,
    diff: dict,
    matches_official: bool,
    official_correction_date: str | None,
    first_seen_at: int,
    days_ahead: int,
) -> None:
    details = {"trains": diff.get("trains", [])}
    connection.execute(
        """
        INSERT OR IGNORE INTO timetable_changes (
            kind, effective_date, valid_to, compared_with_date, significant,
            changed_count, added_count, removed_count, minor_count,
            details_json, signature, matches_official_correction,
            official_correction_date, first_seen_at, days_ahead_when_first_seen
        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
        """,
        (
            kind,
            effective_date,
            valid_to,
            compared_with_date,
            significant,
            diff.get("changed_count", 0),
            diff.get("added_count", 0),
            diff.get("removed_count", 0),
            diff.get("minor_count", 0),
            canonical_json(details),
            diff.get("signature", ""),
            1 if matches_official else 0,
            official_correction_date,
            first_seen_at,
            days_ahead,
        ),
    )
    connection.execute(
        """
        UPDATE timetable_changes
        SET valid_to = ?
        WHERE kind = ? AND effective_date = ? AND signature = ?
        """,
        (valid_to, kind, effective_date, diff.get("signature", "")),
    )


def recompute_persistent_valid_to(connection: sqlite3.Connection) -> None:
    rows = connection.execute(
        """
        SELECT id, effective_date, significant
        FROM timetable_changes
        WHERE kind = 'persistent'
        ORDER BY significant DESC, effective_date ASC, id ASC
        """
    ).fetchall()
    by_flag: dict[int, list[sqlite3.Row]] = {}
    for row in rows:
        by_flag.setdefault(row["significant"], []).append(row)
    for group in by_flag.values():
        for index, row in enumerate(group):
            valid_to = None
            if index + 1 < len(group):
                nxt = _parse_iso(group[index + 1]["effective_date"])
                valid_to = (nxt - timedelta(days=1)).isoformat()
            connection.execute(
                "UPDATE timetable_changes SET valid_to = ? WHERE id = ?",
                (valid_to, row["id"]),
            )


def detect_revisions(
    fingerprints: dict[str, list[dict]],
    stored: dict[str, sqlite3.Row],
) -> list[dict]:
    revision_days: list[tuple[date, dict]] = []
    for service_date, trains in fingerprints.items():
        existing = stored.get(service_date)
        if existing is None:
            continue
        digest = fingerprint_hash(trains)
        if existing["fingerprint_hash"] == digest:
            continue
        previous = json.loads(existing["fingerprint_json"])
        if not isinstance(previous, list):
            previous = []
        diff = diff_fingerprints(previous, trains)
        if diff["any_empty"]:
            continue
        revision_days.append((_parse_iso(service_date), diff))

    revision_days.sort(key=lambda item: item[0])
    groups: list[dict] = []
    for day, diff in revision_days:
        if (
            groups
            and groups[-1]["signature"] == diff["signature"]
            and groups[-1]["valid_to"] == (day - timedelta(days=1)).isoformat()
        ):
            groups[-1]["valid_to"] = day.isoformat()
            continue
        groups.append(
            {
                "effective_date": day.isoformat(),
                "valid_to": day.isoformat(),
                "diff": diff,
                "signature": diff["signature"],
            }
        )
    return groups


def _candidate_dates(
    fingerprints: dict[str, list[dict]],
    today: date,
    *,
    minor_only: bool,
) -> list[date]:
    candidates: list[date] = []
    for service_date, trains in fingerprints.items():
        day = _parse_iso(service_date)
        if day < today:
            continue
        if is_polish_holiday(day):
            continue
        if not trains:
            continue
        baseline = baseline_date(day, fingerprints)
        if baseline is None:
            continue
        diff = diff_fingerprints(fingerprints[baseline.isoformat()], trains)
        if minor_only:
            if diff["primary_empty"] and not diff["any_empty"]:
                candidates.append(day)
        elif not diff["primary_empty"]:
            candidates.append(day)
    return candidates


def classify_streaks(
    fingerprints: dict[str, list[dict]],
    today: date,
    published_until: date,
    corrections: dict,
    significant_changed: int,
    *,
    minor_only: bool,
) -> list[dict]:
    candidates = _candidate_dates(fingerprints, today, minor_only=minor_only)
    streaks = group_streaks(candidates, fingerprints, published_until)
    ignored: set[date] = set()
    rows: list[dict] = []

    for streak in streaks:
        start = streak[0]
        if start in ignored:
            continue
        baseline = baseline_date(start, fingerprints)
        if baseline is None:
            continue
        probe = persistence_probe(start, fingerprints)
        if probe is None:
            kind = "persistent"
            valid_to = None
        else:
            probe_diff = diff_fingerprints(
                fingerprints[baseline.isoformat()],
                fingerprints[probe.isoformat()],
            )
            reverted = (
                probe_diff["any_empty"] if minor_only else probe_diff["primary_empty"]
            )
            if reverted:
                kind = "temporary"
                valid_to = temporary_valid_to(
                    start, probe, fingerprints, minor_only=minor_only
                ).isoformat()
                echo_end = _parse_iso(valid_to) + timedelta(days=7)
                cursor = _parse_iso(valid_to) + timedelta(days=1)
                while cursor <= echo_end:
                    ignored.add(cursor)
                    cursor += timedelta(days=1)
            else:
                kind = "persistent"
                valid_to = None

        representative = representative_date(start, fingerprints)
        representative_baseline = baseline_date(representative, fingerprints)
        if representative_baseline is None:
            representative = start
            representative_baseline = baseline
        diff = diff_fingerprints(
            fingerprints[representative_baseline.isoformat()],
            fingerprints[representative.isoformat()],
        )
        # Weekend-only or holiday-adjacent streaks can have an unchanged weekday
        # inside [effective_date, effective_date+6]. Fall back to the start date.
        representative_empty = diff["any_empty"] if minor_only else diff["primary_empty"]
        if representative_empty:
            representative = start
            representative_baseline = baseline
            diff = diff_fingerprints(
                fingerprints[representative_baseline.isoformat()],
                fingerprints[representative.isoformat()],
            )
        significant = 0 if minor_only else (1 if is_significant(diff, significant_changed) else 0)
        matches, official_date = official_match(start, corrections)
        rows.append(
            {
                "kind": kind,
                "effective_date": start.isoformat(),
                "valid_to": valid_to,
                "compared_with_date": representative_baseline.isoformat(),
                "significant": significant,
                "diff": diff,
                "matches_official_correction": matches,
                "official_correction_date": official_date,
            }
        )
    return rows


def official_status(
    corrections: dict,
    last_nonempty: date | None,
    change_rows: list[dict],
) -> list[dict]:
    detected = {
        row["effective_date"]
        for row in change_rows
        if row["kind"] in {"persistent", "temporary"}
    }
    statuses: list[dict] = []
    for raw in corrections.get("correction_dates") or []:
        if last_nonempty is None or raw > last_nonempty.isoformat():
            status = "outside_horizon"
        elif raw in detected:
            status = "change_detected"
        else:
            status = "no_change_on_official_date"
        statuses.append({"date": raw, "status": status})
    return statuses


def _primary_key(train: dict | None) -> tuple | None:
    if train is None:
        return None
    return (
        train["carrier"],
        train["dep"],
        train["dep_day"],
        train["arr"],
        train["arr_day"],
    )


def _minor_key(train: dict | None) -> tuple | None:
    if train is None:
        return None
    return (train["category"], train["platform"], train["track"])


def _train_on(fingerprints: dict[str, list[dict]], day: date, number: str) -> dict | None:
    for train in fingerprint_for(fingerprints, day) or []:
        if train["train_number"] == number:
            return train
    return None


def _all_train_numbers(fingerprints: dict[str, list[dict]]) -> list[str]:
    numbers: set[str] = set()
    for trains in fingerprints.values():
        for train in trains:
            numbers.add(train["train_number"])
    return sorted(numbers)


def _scan_start(fingerprints: dict[str, list[dict]]) -> date | None:
    if not fingerprints:
        return None
    return min(date.fromisoformat(day) for day in fingerprints)


def _eligible_dates(
    fingerprints: dict[str, list[dict]], today: date
) -> list[date]:
    days = []
    for raw in fingerprints:
        day = date.fromisoformat(raw)
        if day <= today:
            continue
        if is_special_day(day):
            continue
        if not fingerprints[raw]:
            continue
        days.append(day)
    return sorted(days)


def _boundary_dates(
    fingerprints: dict[str, list[dict]],
    today: date,
    scan_start: date | None,
) -> set[date]:
    boundaries: set[date] = set()
    for day in _eligible_dates(fingerprints, today):
        baseline = baseline_date(day, fingerprints, scan_start)
        if baseline is None:
            continue
        before = {train["train_number"]: train for train in fingerprints[baseline.isoformat()]}
        after = {train["train_number"]: train for train in fingerprints[day.isoformat()]}
        numbers = set(before) | set(after)
        for number in numbers:
            if _primary_key(before.get(number)) != _primary_key(after.get(number)):
                boundaries.add(day)
                break
    return boundaries


def _period_start(
    observed: date,
    train_number: str,
    old_key: tuple | None,
    fingerprints: dict[str, list[dict]],
    boundaries: set[date],
    today: date,
) -> date:
    effective = observed
    for back in range(1, 7):
        candidate = observed - timedelta(days=back)
        if candidate <= today:
            break
        if candidate not in boundaries:
            continue
        ran_old = False
        cursor = candidate
        while cursor < observed:
            train = _train_on(fingerprints, cursor, train_number)
            if (
                old_key is not None
                and train is not None
                and _primary_key(train) == old_key
            ):
                ran_old = True
                break
            cursor += timedelta(days=1)
        if not ran_old:
            effective = candidate
    return effective


def _classify_train_change(
    *,
    train_number: str,
    observed: date,
    pre_key: tuple | None,
    new_key: tuple | None,
    fingerprints: dict[str, list[dict]],
    published_until: date,
    key_fn,
) -> tuple[str, str | None]:
    revert_on = None
    next_change = None
    cursor = observed + timedelta(days=1)
    last = max(date.fromisoformat(day) for day in fingerprints)
    end = min(last, published_until) if published_until else last
    while cursor <= end:
        if is_special_day(cursor) or not fingerprint_for(fingerprints, cursor):
            cursor += timedelta(days=1)
            continue
        current_train = _train_on(fingerprints, cursor, train_number)
        current = key_fn(current_train)
        if current_train is None:
            baseline = baseline_date(cursor, fingerprints, _scan_start(fingerprints))
            baseline_train = (
                None
                if baseline is None
                else _train_on(fingerprints, baseline, train_number)
            )
            # A missing train on a day it does not normally run is not a revert.
            if baseline_train is None:
                cursor += timedelta(days=1)
                continue
        if current == pre_key:
            revert_on = cursor
            break
        if current != new_key:
            next_change = cursor
            break
        cursor += timedelta(days=1)
    if revert_on is not None:
        return "temporary", (revert_on - timedelta(days=1)).isoformat()
    del next_change
    return "persistent", None


def _http_from_states(
    train_number: str, before: dict | None, after: dict | None
) -> dict:
    detail = {
        "train_number": train_number,
        "before": None
        if before is None
        else {
            "departure": before["dep"],
            "arrival": before["arr"],
            "dep_day": before["dep_day"],
            "arr_day": before["arr_day"],
        },
        "after": None
        if after is None
        else {
            "departure": after["dep"],
            "arrival": after["arr"],
            "dep_day": after["dep_day"],
            "arr_day": after["arr_day"],
        },
        "dep_delta_min": None
        if before is None or after is None
        else _delta_min(before, after, "dep", "dep_day"),
        "arr_delta_min": None
        if before is None or after is None
        else _delta_min(before, after, "arr", "arr_day"),
    }
    return _http_train(detail)


def detect_train_changes(
    fingerprints: dict[str, list[dict]],
    today: date,
    published_until: date,
    corrections: dict,
) -> list[dict]:
    scan_start = _scan_start(fingerprints)
    boundaries = _boundary_dates(fingerprints, today, scan_start)
    raw: list[dict] = []

    for number in _all_train_numbers(fingerprints):
        active_primary: tuple | None = None
        active_minor_key: tuple | None = None
        primary_echo_until: date | None = None
        primary_echo_key: tuple | None = None
        minor_echo_until: date | None = None
        minor_echo_key: tuple | None = None
        for day in _eligible_dates(fingerprints, today):
            current_train = _train_on(fingerprints, day, number)
            current_primary = _primary_key(current_train)
            current_minor = _minor_key(current_train)
            if active_primary is not None and current_primary == active_primary:
                primary_active = True
            else:
                primary_active = False
                active_primary = None
            if active_minor_key is not None and current_minor == active_minor_key:
                minor_active = True
            else:
                minor_active = False
                active_minor_key = None
            baseline = baseline_date(day, fingerprints, scan_start)
            if baseline is None:
                continue
            before = _train_on(fingerprints, baseline, number)
            after = _train_on(fingerprints, day, number)
            pre_primary = _primary_key(before)
            new_primary = _primary_key(after)
            candidates: list[bool] = []
            if pre_primary != new_primary:
                if not (
                    primary_active
                    or (
                        primary_echo_until is not None
                        and day <= primary_echo_until
                        and current_primary == primary_echo_key
                    )
                ):
                    candidates.append(False)
            elif (
                before is not None
                and after is not None
                and _minor_key(before) != _minor_key(after)
            ):
                if not (
                    minor_active
                    or (
                        minor_echo_until is not None
                        and day <= minor_echo_until
                        and current_minor == minor_echo_key
                    )
                ):
                    candidates.append(True)
            for minor_only in candidates:
                effective = _period_start(
                    day, number, pre_primary, fingerprints, boundaries, today
                )
                if effective <= today:
                    continue
                kind, valid_to = _classify_train_change(
                    train_number=number,
                    observed=day,
                    pre_key=_minor_key(before) if minor_only else pre_primary,
                    new_key=_minor_key(after) if minor_only else new_primary,
                    fingerprints=fingerprints,
                    published_until=published_until,
                    key_fn=_minor_key if minor_only else _primary_key,
                )
                compared = baseline_date(effective, fingerprints, scan_start) or baseline
                raw.append(
                    {
                        "train_number": number,
                        "effective_date": effective,
                        "valid_to": valid_to,
                        "kind": kind,
                        "minor_only": minor_only,
                        "before": before,
                        "after": after,
                        "compared_with_date": compared.isoformat(),
                        "observed": day,
                    }
                )
                if minor_only:
                    active_minor_key = _minor_key(after)
                    if kind == "temporary" and valid_to is not None:
                        minor_echo_until = date.fromisoformat(valid_to) + timedelta(days=7)
                        minor_echo_key = _minor_key(before)
                else:
                    active_primary = new_primary
                    if kind == "temporary" and valid_to is not None:
                        primary_echo_until = date.fromisoformat(valid_to) + timedelta(days=7)
                        primary_echo_key = pre_primary

    groups: dict[tuple, list[dict]] = {}
    for item in raw:
        key = (
            item["kind"],
            item["effective_date"].isoformat(),
            item["valid_to"],
            0 if item["minor_only"] else 1,
        )
        groups.setdefault(key, []).append(item)

    rows: list[dict] = []
    for (kind, effective, valid_to, significant), items in groups.items():
        changed = []
        added = []
        removed = []
        minor = []
        trains = []
        for item in sorted(items, key=lambda row: row["train_number"]):
            before = item["before"]
            after = item["after"]
            if item["minor_only"]:
                minor.append(item["train_number"])
                trains.append(_http_from_states(item["train_number"], before, after))
                continue
            trains.append(_http_from_states(item["train_number"], before, after))
            if before is None:
                added.append(item["train_number"])
            elif after is None:
                removed.append(item["train_number"])
            else:
                changed.append(item["train_number"])
        trains.sort(key=lambda row: row["train_number"])
        signature_payload = {
            "changed": changed,
            "added": added,
            "removed": removed,
            "minor": minor,
            "valid_to": valid_to,
        }
        diff = {
            "changed_count": len(changed),
            "added_count": len(added),
            "removed_count": len(removed),
            "minor_count": len(minor),
            "signature": hashlib.sha256(
                canonical_json(signature_payload).encode("utf-8")
            ).hexdigest(),
            "trains": trains,
        }
        start = date.fromisoformat(effective)
        matches, official_date = official_match(start, corrections)
        rows.append(
            {
                "kind": kind,
                "effective_date": effective,
                "valid_to": valid_to,
                "compared_with_date": items[0]["compared_with_date"],
                "significant": significant,
                "diff": diff,
                "matches_official_correction": matches,
                "official_correction_date": official_date,
            }
        )
    rows.sort(key=lambda row: (row["effective_date"], row["kind"], row["valid_to"] or ""))
    return rows


def persist_watch_result(
    connection: sqlite3.Connection,
    *,
    fingerprints: dict[str, list[dict]],
    stored: dict[str, sqlite3.Row],
    today: date,
    now_epoch: int,
    last_nonempty: date | None,
    corrections: dict,
    significant_changed: int,
) -> None:
    published_until = date.fromisoformat(corrections["published_until"])
    next_annual_start = date.fromisoformat(corrections["next_annual_start"])

    revisions = detect_revisions(fingerprints, stored)
    write_snapshots(connection, fingerprints, now_epoch, stored)

    change_rows = detect_train_changes(
        fingerprints, today, published_until, corrections
    )

    for row in change_rows:
        insert_change(
            connection,
            kind=row["kind"],
            effective_date=row["effective_date"],
            valid_to=row["valid_to"],
            compared_with_date=row["compared_with_date"],
            significant=row["significant"],
            diff=row["diff"],
            matches_official=row["matches_official_correction"],
            official_correction_date=row["official_correction_date"],
            first_seen_at=now_epoch,
            days_ahead=(
                date.fromisoformat(row["effective_date"]) - today
            ).days,
        )

    for revision in revisions:
        diff = revision["diff"]
        significant = 1 if is_significant(diff, significant_changed) else 0
        insert_change(
            connection,
            kind="revision",
            effective_date=revision["effective_date"],
            valid_to=revision["valid_to"],
            compared_with_date=None,
            significant=significant,
            diff=diff,
            matches_official=False,
            official_correction_date=None,
            first_seen_at=now_epoch,
            days_ahead=(
                date.fromisoformat(revision["effective_date"]) - today
            ).days,
        )

    annual_dates = [
        _parse_iso(service_date)
        for service_date, trains in fingerprints.items()
        if trains and _parse_iso(service_date) >= next_annual_start
    ]
    if annual_dates:
        effective = min(annual_dates)
        empty_diff = {
            "changed_count": 0,
            "added_count": 0,
            "removed_count": 0,
            "minor_count": 0,
            "signature": hashlib.sha256(
                f"next_annual:{effective.isoformat()}".encode("utf-8")
            ).hexdigest(),
            "trains": [],
        }
        insert_change(
            connection,
            kind="next_annual_timetable_published",
            effective_date=effective.isoformat(),
            valid_to=None,
            compared_with_date=None,
            significant=1,
            diff=empty_diff,
            matches_official=effective == next_annual_start,
            official_correction_date=(
                effective.isoformat() if effective == next_annual_start else None
            ),
            first_seen_at=now_epoch,
            days_ahead=(effective - today).days,
        )

    statuses = official_status(corrections, last_nonempty, change_rows)
    prune_snapshots(connection, today)
    connection.execute(
        """
        UPDATE timetable_watch_meta
        SET last_success_at = ?,
            last_attempt_at = ?,
            last_nonempty_date = ?,
            official_status_json = ?
        WHERE id = 1
        """,
        (
            now_epoch,
            now_epoch,
            last_nonempty.isoformat() if last_nonempty else None,
            canonical_json(statuses),
        ),
    )


def mark_attempt(connection: sqlite3.Connection, now_epoch: int) -> None:
    ensure_tables(connection)
    connection.execute(
        "UPDATE timetable_watch_meta SET last_attempt_at = ? WHERE id = 1",
        (now_epoch,),
    )
    connection.commit()


def quota_should_skip(connection: sqlite3.Connection, settings: Settings) -> bool:
    try:
        row = connection.execute(
            """
            SELECT daily_remaining, hourly_remaining
            FROM plk_logs
            WHERE daily_remaining IS NOT NULL
            ORDER BY id DESC
            LIMIT 1
            """
        ).fetchone()
    except sqlite3.Error:
        return False
    if row is None:
        return False
    daily_remaining = row["daily_remaining"]
    hourly_remaining = row["hourly_remaining"]
    if daily_remaining is not None and daily_remaining < settings.timetable_min_daily_remaining:
        return True
    if (
        hourly_remaining is not None
        and hourly_remaining < settings.timetable_min_hourly_remaining
    ):
        return True
    return False


def epoch_to_warsaw_iso(epoch: int) -> str:
    return datetime.fromtimestamp(epoch, tz=WARSAW).replace(microsecond=0).isoformat()


def read_meta(connection: sqlite3.Connection) -> sqlite3.Row | None:
    ensure_tables(connection)
    return connection.execute(
        "SELECT * FROM timetable_watch_meta WHERE id = 1"
    ).fetchone()


def is_stale(meta: sqlite3.Row | None, settings: Settings, now: datetime) -> bool:
    if meta is None or meta["last_success_at"] is None:
        return True
    age = now.timestamp() - int(meta["last_success_at"])
    return age > settings.timetable_stale_after_hours * 3600


def serialize_change(row: sqlite3.Row, today: date) -> dict:
    details = json.loads(row["details_json"])
    trains = []
    if isinstance(details, dict) and isinstance(details.get("trains"), list):
        trains = details["trains"]
    effective = date.fromisoformat(row["effective_date"])
    official_date = row["official_correction_date"]
    return {
        "effective_date": row["effective_date"],
        "valid_to": row["valid_to"],
        "days_until": (effective - today).days,
        "kind": row["kind"],
        "changed": row["changed_count"],
        "added": row["added_count"],
        "removed": row["removed_count"],
        "minor": row["minor_count"],
        "significant": bool(row["significant"]),
        "matches_official_correction": bool(row["matches_official_correction"]),
        "official_correction_date": official_date,
        "first_seen_at": epoch_to_warsaw_iso(int(row["first_seen_at"])),
        "days_ahead_when_first_seen": row["days_ahead_when_first_seen"],
        "compared_with_date": row["compared_with_date"],
        "trains": trains,
    }


NULL_CHANGE_FIELDS = {
    "perm_change_days": None,
    "temp_change_days": None,
    "temp_change_until": None,
}

_PERM_CHANGE_SQL = """
SELECT effective_date
FROM timetable_changes
WHERE significant = 1
  AND kind IN ('persistent', 'next_annual_timetable_published')
  AND effective_date >= :today
ORDER BY effective_date ASC, id ASC
LIMIT 1
"""

_ACTIVE_TEMP_SQL = """
SELECT valid_to
FROM timetable_changes
WHERE significant = 1
  AND kind = 'temporary'
  AND effective_date <= :today
  AND valid_to IS NOT NULL
  AND valid_to >= :today
ORDER BY valid_to DESC, effective_date DESC, id DESC
LIMIT 1
"""

_UPCOMING_TEMP_SQL = """
SELECT effective_date
FROM timetable_changes
WHERE significant = 1
  AND kind = 'temporary'
  AND effective_date >= :today
ORDER BY effective_date ASC, id ASC
LIMIT 1
"""


def format_d_mm(value: str) -> str:
    parsed = date.fromisoformat(value)
    return f"{parsed.day}.{parsed.month:02d}"


def departures_change_fields(
    db_path: str, settings: Settings, generated_at: datetime
) -> dict:
    """SELECT countdown fields for GET /api/v1/departures. Never CREATE tables."""
    today = generated_at.date()
    today_iso = today.isoformat()
    connection = None
    try:
        connection = sqlite3.connect(db_path, timeout=5)
        connection.row_factory = sqlite3.Row
        meta = connection.execute(
            "SELECT last_success_at FROM timetable_watch_meta WHERE id = 1"
        ).fetchone()
        if meta is None or meta["last_success_at"] is None:
            return dict(NULL_CHANGE_FIELDS)
        age = generated_at.timestamp() - int(meta["last_success_at"])
        if age > settings.timetable_stale_after_hours * 3600:
            return dict(NULL_CHANGE_FIELDS)

        perm = connection.execute(_PERM_CHANGE_SQL, {"today": today_iso}).fetchone()
        active = connection.execute(_ACTIVE_TEMP_SQL, {"today": today_iso}).fetchone()
        upcoming = None
        if active is None:
            upcoming = connection.execute(
                _UPCOMING_TEMP_SQL, {"today": today_iso}
            ).fetchone()

        perm_days = None
        if perm is not None:
            perm_days = (date.fromisoformat(perm["effective_date"]) - today).days

        temp_days = None
        temp_until = None
        if active is not None:
            temp_until = format_d_mm(active["valid_to"])
        elif upcoming is not None:
            temp_days = (
                date.fromisoformat(upcoming["effective_date"]) - today
            ).days

        return {
            "perm_change_days": perm_days,
            "temp_change_days": temp_days,
            "temp_change_until": temp_until,
        }
    except Exception:
        logger.warning("departures timetable countdown read failed")
        return dict(NULL_CHANGE_FIELDS)
    finally:
        if connection is not None:
            connection.close()


def select_changes(
    connection: sqlite3.Connection,
    *,
    today: date,
    include_temporary: bool,
    include_minor: bool,
    include_revisions: bool,
    limit_one: bool,
) -> list[sqlite3.Row]:
    kinds = ["persistent", "next_annual_timetable_published"]
    if include_temporary:
        kinds.append("temporary")
    if include_revisions:
        kinds.append("revision")
    placeholders = ",".join("?" for _ in kinds)
    today_start = int(
        datetime.combine(today, datetime.min.time(), tzinfo=WARSAW).timestamp()
    )
    sql = f"""
        SELECT * FROM timetable_changes
        WHERE kind IN ({placeholders})
          AND (
            effective_date > ?
            OR (effective_date = ? AND first_seen_at < ?)
          )
    """
    params: list[object] = [*kinds, today.isoformat(), today.isoformat(), today_start]
    if not include_minor:
        sql += " AND significant = 1"
    sql += " ORDER BY effective_date ASC, id ASC"
    if limit_one:
        sql += " LIMIT 1"
    return connection.execute(sql, params).fetchall()
