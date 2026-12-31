import json
import logging
import os
import sqlite3
from dataclasses import replace
from datetime import date, datetime

os.environ["PLK_API_KEY"] = "test-key"
os.environ.setdefault("PLK_API_BASE_URL", "https://pdp-api.plk-sa.pl")

import pytest
import respx

from app import main
from app.timetable_watch import run
from tests.timetable_support import (
    WARSAW,
    diagram_for,
    mock_schedule_calendar,
)

FROZEN = datetime(2026, 12, 30, 7, 30, tzinfo=WARSAW)
TODAY = FROZEN.date()


@pytest.fixture
def job_settings(plk_log_db: str):
    return replace(main.settings, plk_log_db_path=plk_log_db, plk_api_key="test-key")


@pytest.fixture(autouse=True)
def freeze_watch_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.timetable.now_warsaw", lambda: FROZEN)
    monkeypatch.setattr("app.timetable_watch.now_warsaw", lambda: FROZEN)


def _rows(db_path: str, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
    connection = sqlite3.connect(db_path)
    connection.row_factory = sqlite3.Row
    try:
        return connection.execute(sql, params).fetchall()
    finally:
        connection.close()


def _run(job_settings, calendar, *, fail_from=None):
    with respx.mock(assert_all_mocked=False) as router:
        calls = mock_schedule_calendar(router, calendar, fail_from=fail_from)
        code = run(job_settings)
        return code, calls, router


def test_no_change_stores_snapshots(job_settings, plk_log_db) -> None:
    code, calls, router = _run(job_settings, lambda day: diagram_for(day))
    assert code == 0
    assert calls
    assert all(call[0] <= "2028-01-11" for call in calls)
    persistent = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE kind = 'persistent' AND significant = 1",
    )
    assert persistent == []
    snapshots = _rows(plk_log_db, "SELECT service_date FROM timetable_snapshots")
    assert any(row["service_date"] == "2027-12-11" for row in snapshots)
    meta = _rows(plk_log_db, "SELECT last_success_at FROM timetable_watch_meta")[0]
    assert meta["last_success_at"] is not None
    assert "test-key" not in str(router.calls)
    for call in router.calls:
        assert call.request.headers["X-API-Key"] == "test-key"


def test_march_boundary_one_persistent_row(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, march=True)
    )
    assert code == 0
    rows = _rows(
        plk_log_db,
        """
        SELECT * FROM timetable_changes
        WHERE kind = 'persistent' AND significant = 1
        ORDER BY effective_date
        """,
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["effective_date"] == "2027-03-14"
    assert row["valid_to"] is None
    assert row["changed_count"] == 30
    assert row["matches_official_correction"] == 1
    assert row["official_correction_date"] == "2027-03-14"
    assert row["days_ahead_when_first_seen"] == 74
    assert row["compared_with_date"] == "2027-03-07"


def test_temporary_revert_drops_echo(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, temporary=True)
    )
    assert code == 0
    rows = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE kind = 'temporary'",
    )
    assert len(rows) == 1
    row = rows[0]
    assert row["effective_date"] == "2027-01-10"
    assert row["valid_to"] == "2027-01-16"
    echo = _rows(
        plk_log_db,
        """
        SELECT * FROM timetable_changes
        WHERE effective_date >= '2027-01-17' AND effective_date <= '2027-01-23'
        """,
    )
    assert echo == []


def test_holiday_in_window_is_not_a_boundary(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(job_settings, lambda day: diagram_for(day))
    assert code == 0
    rows = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE effective_date = '2027-01-01'",
    )
    assert rows == []
    jan8 = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE effective_date = '2027-01-08'",
    )
    assert jan8 == []


def test_empty_range_ends_scan(job_settings, plk_log_db) -> None:
    code, calls, _router = _run(job_settings, lambda day: diagram_for(day))
    assert code == 0
    starts = [date.fromisoformat(item[0]) for item in calls]
    # After the last published date, one empty range stops the forward scan.
    after_published = [start for start in starts if start > date(2027, 12, 11)]
    assert after_published
    # The next-annual probe may appear, but the scan must not keep walking forever.
    assert len(calls) <= 16
    last_forward = max(start for start in starts if start <= date(2027, 12, 23))
    assert last_forward >= date(2027, 12, 12)


def test_next_annual_appears_on_later_run(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(job_settings, lambda day: diagram_for(day))
    assert code == 0
    first = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE kind = 'next_annual_timetable_published'",
    )
    assert first == []

    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, annual=True)
    )
    assert code == 0
    rows = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE kind = 'next_annual_timetable_published'",
    )
    assert len(rows) == 1
    assert rows[0]["effective_date"] == "2027-12-12"
    assert rows[0]["significant"] == 1


def test_adhoc_change_does_not_match_official_calendar(job_settings, plk_log_db) -> None:
    adhoc = date(2027, 4, 12)
    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, adhoc=adhoc)
    )
    assert code == 0
    rows = _rows(
        plk_log_db,
        """
        SELECT * FROM timetable_changes
        WHERE kind = 'persistent' AND significant = 1
        """,
    )
    assert len(rows) == 1
    assert rows[0]["effective_date"] == "2027-04-12"
    assert rows[0]["matches_official_correction"] == 0
    assert rows[0]["official_correction_date"] is None


def test_official_date_without_route_change(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(job_settings, lambda day: diagram_for(day))
    assert code == 0
    meta = _rows(plk_log_db, "SELECT official_status_json FROM timetable_watch_meta")[0]
    assert "2027-06-13" in meta["official_status_json"]
    assert "no_change_on_official_date" in meta["official_status_json"]
    rows = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE effective_date = '2027-06-13'",
    )
    assert rows == []


def test_revision_on_second_run(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(job_settings, lambda day: diagram_for(day))
    assert code == 0
    revision_day = date(2027, 2, 10)
    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, revision_day=revision_day)
    )
    assert code == 0
    snap = _rows(
        plk_log_db,
        "SELECT prev_fingerprint_hash FROM timetable_snapshots WHERE service_date = ?",
        (revision_day.isoformat(),),
    )[0]
    assert snap["prev_fingerprint_hash"] is not None
    rows = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE kind = 'revision'",
    )
    assert len(rows) == 1
    assert rows[0]["effective_date"] == "2027-02-10"


def test_second_identical_run_preserves_first_seen(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, march=True)
    )
    assert code == 0
    first = _rows(
        plk_log_db,
        """
        SELECT id, first_seen_at, days_ahead_when_first_seen
        FROM timetable_changes
        WHERE kind = 'persistent' AND effective_date = '2027-03-14'
        """,
    )
    assert len(first) == 1
    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, march=True)
    )
    assert code == 0
    second = _rows(
        plk_log_db,
        """
        SELECT id, first_seen_at, days_ahead_when_first_seen
        FROM timetable_changes
        WHERE kind = 'persistent' AND effective_date = '2027-03-14'
        """,
    )
    assert len(second) == 1
    assert second[0]["id"] == first[0]["id"]
    assert second[0]["first_seen_at"] == first[0]["first_seen_at"]
    assert second[0]["days_ahead_when_first_seen"] == first[0]["days_ahead_when_first_seen"]


def test_quota_skip_makes_no_plk_call(job_settings, plk_log_db) -> None:
    connection = sqlite3.connect(plk_log_db)
    connection.execute(
        """
        CREATE TABLE IF NOT EXISTS plk_logs (
            id INTEGER PRIMARY KEY,
            requested_at INTEGER NOT NULL,
            endpoint TEXT NOT NULL,
            http_status INTEGER,
            hourly_limit INTEGER,
            hourly_remaining INTEGER,
            daily_limit INTEGER,
            daily_remaining INTEGER,
            user_agent TEXT
        )
        """
    )
    connection.execute(
        """
        INSERT INTO plk_logs (
            requested_at, endpoint, http_status,
            hourly_remaining, daily_remaining, user_agent
        ) VALUES (1, 'schedules', 200, 80, 50, 'Inkplate2/1.0')
        """
    )
    connection.commit()
    connection.close()

    with respx.mock(assert_all_mocked=False, assert_all_called=False) as router:
        route = router.get("https://pdp-api.plk-sa.pl/api/v1/schedules").mock(
            return_value=None
        )
        code = run(job_settings)
        assert code == 0
        assert route.call_count == 0


def test_fetch_failure_keeps_previous_snapshots(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(job_settings, lambda day: diagram_for(day))
    assert code == 0
    before = _rows(
        plk_log_db,
        "SELECT service_date, fingerprint_hash FROM timetable_snapshots ORDER BY service_date",
    )
    meta_before = _rows(plk_log_db, "SELECT last_success_at FROM timetable_watch_meta")[0]

    code, _calls, _router = _run(
        job_settings,
        lambda day: diagram_for(day, march=True),
        fail_from=date(2027, 3, 1),
    )
    assert code == 1
    after = _rows(
        plk_log_db,
        "SELECT service_date, fingerprint_hash FROM timetable_snapshots ORDER BY service_date",
    )
    meta_after = _rows(plk_log_db, "SELECT last_success_at FROM timetable_watch_meta")[0]
    assert [(row["service_date"], row["fingerprint_hash"]) for row in after] == [
        (row["service_date"], row["fingerprint_hash"]) for row in before
    ]
    assert meta_after["last_success_at"] == meta_before["last_success_at"]
    changes = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE effective_date = '2027-03-14'",
    )
    assert changes == []


def test_single_train_time_change_is_significant(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, temporary=True)
    )
    assert code == 0
    rows = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE effective_date = '2027-01-10'",
    )
    assert len(rows) == 1
    assert rows[0]["significant"] == 1
    assert rows[0]["changed_count"] == 1


def test_overlapping_trains_split_by_valid_to(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(
        job_settings,
        lambda day: diagram_for(day, temporary=True, long_temporary=True),
    )
    assert code == 0
    rows = _rows(
        plk_log_db,
        """
        SELECT * FROM timetable_changes
        WHERE kind = 'temporary' AND effective_date = '2027-01-10'
        ORDER BY valid_to
        """,
    )
    assert len(rows) == 2
    assert rows[0]["valid_to"] == "2027-01-16"
    assert rows[1]["valid_to"] == "2027-02-06"
    first = json.loads(rows[0]["details_json"])["trains"]
    second = json.loads(rows[1]["details_json"])["trains"]
    assert [train["train_number"] for train in first] == ["30684"]
    assert [train["train_number"] for train in second] == ["33488"]


def test_special_days_do_not_create_changes(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, special_days=True)
    )
    assert code == 0
    rows = _rows(
        plk_log_db,
        """
        SELECT * FROM timetable_changes
        WHERE effective_date IN ('2026-12-31', '2027-01-03', '2027-01-05')
        """,
    )
    assert rows == []


def test_category_only_change_is_minor(job_settings, plk_log_db) -> None:
    code, _calls, _router = _run(
        job_settings, lambda day: diagram_for(day, minor_category=True)
    )
    assert code == 0
    rows = _rows(
        plk_log_db,
        "SELECT * FROM timetable_changes WHERE kind IN ('persistent', 'temporary')",
    )
    assert rows
    assert all(row["significant"] == 0 for row in rows)
    assert all(row["minor_count"] >= 1 for row in rows)


def test_missing_api_key_exits_1(job_settings) -> None:
    code = run(replace(job_settings, plk_api_key=""))
    assert code == 1


def test_job_logs_never_include_api_key(job_settings, caplog) -> None:
    caplog.set_level(logging.INFO)
    code, _calls, _router = _run(job_settings, lambda day: diagram_for(day))
    assert code == 0
    combined = " ".join(record.getMessage() for record in caplog.records)
    assert "test-key" not in combined
