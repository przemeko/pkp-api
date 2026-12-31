"""Daily CLI job: scan the published timetable and persist change rows."""

from __future__ import annotations

import asyncio
import logging
import sqlite3
import sys
from datetime import date, timedelta

from app.config import Settings, load_settings
from app.plk_client import UpstreamError, fetch_schedules_only
from app.timetable import (
    build_fingerprints,
    connect,
    dates_inclusive,
    ensure_tables,
    load_corrections,
    load_stored_snapshots,
    mark_attempt,
    now_warsaw,
    persist_watch_result,
    quota_should_skip,
)

logger = logging.getLogger("timetable_watch")

USER_AGENT = "timetable-watch"
MAX_SCHEDULE_REQUESTS = 20


def _configure_logging() -> None:
    logger.setLevel(logging.INFO)
    if logger.handlers:
        return
    handler = logging.StreamHandler()
    handler.setLevel(logging.INFO)
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(message)s"))
    logger.addHandler(handler)


def _fetch_range(settings: Settings, date_from: date, date_to: date) -> list:
    return asyncio.run(
        fetch_schedules_only(
            settings,
            date_from.isoformat(),
            date_to.isoformat(),
            USER_AGENT,
            settings.timetable_watch_timeout_seconds,
        )
    )


def _latest_nonempty(
    fingerprints: dict[str, list], date_from: date, date_to: date
) -> date | None:
    latest = None
    for day in dates_inclusive(date_from, date_to):
        if fingerprints.get(day.isoformat()):
            latest = day
    return latest


def _range_fetched(fetched_ranges: list[tuple[date, date]], day: date) -> bool:
    for date_from, date_to in fetched_ranges:
        if date_from <= day <= date_to:
            return True
    return False


def scan_horizon(
    settings: Settings, today: date, corrections: dict
) -> tuple[dict[str, list], date | None, int]:
    lookback = settings.timetable_baseline_lookback_days
    scan_start = today - timedelta(days=lookback)
    published_until = date.fromisoformat(corrections["published_until"])
    next_annual_start = date.fromisoformat(corrections["next_annual_start"])

    cursor = scan_start
    last_nonempty: date | None = None
    fetched_ranges: list[tuple[date, date]] = []
    fingerprints: dict[str, list] = {}
    request_count = 0
    capped = False

    def ingest(date_from: date, date_to: date) -> bool:
        nonlocal request_count, last_nonempty, capped
        if request_count >= MAX_SCHEDULE_REQUESTS:
            logger.warning("schedule request cap of %s reached", MAX_SCHEDULE_REQUESTS)
            capped = True
            return False
        logger.info(
            "fetching schedules %s..%s", date_from.isoformat(), date_to.isoformat()
        )
        routes = _fetch_range(settings, date_from, date_to)
        request_count += 1
        fetched_ranges.append((date_from, date_to))
        window = {day.isoformat() for day in dates_inclusive(date_from, date_to)}
        built = build_fingerprints(routes, window, settings)
        fingerprints.update(built)
        latest = _latest_nonempty(built, date_from, date_to)
        if latest is not None and (last_nonempty is None or latest > last_nonempty):
            last_nonempty = latest
        return True

    while True:
        date_from = cursor
        date_to = cursor + timedelta(days=30)
        if not ingest(date_from, date_to):
            break
        if _latest_nonempty(fingerprints, date_from, date_to) is not None:
            cursor = date_to + timedelta(days=1)
            continue

        # Fully empty 31-day range.
        if last_nonempty is not None and date_from > last_nonempty:
            # A hole inside the published window is unexpected: keep scanning.
            if date_from <= published_until:
                logger.warning(
                    "empty schedules range %s..%s inside the published window; continuing",
                    date_from.isoformat(),
                    date_to.isoformat(),
                )
                cursor = date_to + timedelta(days=1)
                continue
            break
        if last_nonempty is None and date_from > today:
            break
        logger.warning(
            "empty schedules range %s..%s before published data ended; continuing",
            date_from.isoformat(),
            date_to.isoformat(),
        )
        cursor = date_to + timedelta(days=1)

    probe_from = next_annual_start
    probe_to = probe_from + timedelta(days=30)
    if not capped and not _range_fetched(fetched_ranges, probe_from):
        ingest(probe_from, probe_to)

    annual_found = any(
        trains and date.fromisoformat(day) >= next_annual_start
        for day, trains in fingerprints.items()
    )
    if annual_found and not capped:
        logger.info("next annual timetable dates are present; continuing the scan")
        if last_nonempty is not None:
            cursor = last_nonempty + timedelta(days=1)
        while True:
            date_from = cursor
            date_to = cursor + timedelta(days=30)
            if _range_fetched(fetched_ranges, date_from) and _range_fetched(
                fetched_ranges, date_to
            ):
                cursor = date_to + timedelta(days=1)
                continue
            if not ingest(date_from, date_to):
                break
            if _latest_nonempty(fingerprints, date_from, date_to) is not None:
                cursor = date_to + timedelta(days=1)
                continue
            if last_nonempty is not None and date_from > last_nonempty:
                break
            cursor = date_to + timedelta(days=1)

    return fingerprints, last_nonempty, request_count


def run(settings: Settings | None = None) -> int:
    _configure_logging()
    if settings is None:
        settings = load_settings()

    now = now_warsaw()
    today = now.date()
    now_epoch = int(now.timestamp())

    try:
        connection = connect(settings.plk_log_db_path)
    except (sqlite3.Error, OSError) as exc:
        logger.error("cannot open SQLite database: %s", exc)
        return 1

    try:
        try:
            ensure_tables(connection)
            connection.commit()
        except sqlite3.Error as exc:
            logger.error("cannot create timetable tables: %s", exc)
            return 1

        if not settings.has_api_key:
            logger.error("PLK_API_KEY is missing")
            return 1

        try:
            mark_attempt(connection, now_epoch)
        except sqlite3.Error as exc:
            logger.error("cannot record watch attempt: %s", exc)
            return 1

        if quota_should_skip(connection, settings):
            logger.warning("skipping timetable watch because PLK quota is low")
            return 0

        try:
            corrections = load_corrections()
        except (OSError, ValueError) as exc:
            logger.error("cannot read official correction calendar: %s", exc)
            return 1

        try:
            fingerprints, last_nonempty, request_count = scan_horizon(
                settings, today, corrections
            )
        except UpstreamError:
            logger.error("schedules fetch failed; keeping previous snapshots")
            return 1

        logger.info("fetched %s schedules windows", request_count)

        try:
            stored = load_stored_snapshots(connection)
            connection.execute("BEGIN IMMEDIATE")
            persist_watch_result(
                connection,
                fingerprints=fingerprints,
                stored=stored,
                today=today,
                now_epoch=now_epoch,
                last_nonempty=last_nonempty,
                corrections=corrections,
                significant_changed=settings.timetable_significant_changed,
            )
            connection.commit()
        except (sqlite3.Error, OSError, ValueError, TypeError) as exc:
            connection.rollback()
            logger.error("cannot persist timetable watch result: %s", exc)
            return 1

        logger.info(
            "timetable watch finished; last_nonempty_date=%s",
            last_nonempty.isoformat() if last_nonempty else None,
        )
        return 0
    finally:
        connection.close()


def main() -> int:
    return run()


if __name__ == "__main__":
    sys.exit(main())
