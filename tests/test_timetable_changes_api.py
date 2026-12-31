import asyncio
import json
import os
from dataclasses import replace
from datetime import datetime, timedelta

os.environ["PLK_API_KEY"] = "test-key"
os.environ.setdefault("PLK_API_BASE_URL", "https://pdp-api.plk-sa.pl")

import pytest
import respx
from httpx import ASGITransport, AsyncClient

from app import main
from app.timetable import connect, ensure_tables, epoch_to_warsaw_iso
from app.timetable_watch import run
from tests.timetable_support import WARSAW, diagram_for, mock_schedule_calendar

FROZEN = datetime(2026, 12, 30, 7, 30, tzinfo=WARSAW)


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture
async def client():
    transport = ASGITransport(app=main.app)
    async with AsyncClient(transport=transport, base_url="http://testserver") as async_client:
        yield async_client


@pytest.fixture(autouse=True)
def freeze_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("app.timetable.now_warsaw", lambda: FROZEN)
    monkeypatch.setattr("app.timetable_watch.now_warsaw", lambda: FROZEN)


def _job_settings(plk_log_db: str, **overrides):
    values = {"plk_log_db_path": plk_log_db, "plk_api_key": "test-key"}
    values.update(overrides)
    return replace(main.settings, **values)


async def _run_job(plk_log_db: str, calendar, **overrides) -> None:
    def _sync() -> int:
        with respx.mock(assert_all_mocked=False) as router:
            mock_schedule_calendar(router, calendar)
            return run(_job_settings(plk_log_db, **overrides))

    code = await asyncio.to_thread(_sync)
    assert code == 0


@pytest.mark.anyio
async def test_march_endpoints_read_sqlite_without_plk(
    client: AsyncClient, plk_log_db: str
) -> None:
    await _run_job(plk_log_db, lambda day: diagram_for(day, march=True))
    with respx.mock(assert_all_mocked=False, assert_all_called=False) as router:
        schedules = router.get("https://pdp-api.plk-sa.pl/api/v1/schedules")
        listing = await client.get("/api/v1/timetable-changes")
        nxt = await client.get("/api/v1/timetable-changes/next")
        assert schedules.call_count == 0

    assert listing.status_code == 200
    body = listing.json()
    assert body["from"] == "Staniątki"
    assert body["to"] == "Kraków Główny"
    assert body["last_checked_at"].endswith("+01:00")
    march = [item for item in body["changes"] if item["effective_date"] == "2027-03-14"]
    assert len(march) == 1
    change = march[0]
    assert change["kind"] == "persistent"
    assert change["valid_to"] is None
    assert change["changed"] == 30
    assert change["days_until"] == 74
    assert change["matches_official_correction"] is True
    numbers = {train["train_number"] for train in change["trains"]}
    assert "33488" in numbers
    assert "33282" in numbers
    train_33488 = next(t for t in change["trains"] if t["train_number"] == "33488")
    assert train_33488["before"]["departure"] == "22:36"
    assert train_33488["after"]["departure"] == "23:06"
    train_33282 = next(t for t in change["trains"] if t["train_number"] == "33282")
    assert train_33282["dep_delta_min"] == -17
    for item in body["changes"]:
        assert "kind" in item

    assert nxt.status_code == 200
    next_body = nxt.json()
    assert next_body["kind"] == "persistent"
    assert next_body["effective_date"] == "2027-03-14"
    assert next_body["changed"] == 30
    assert next_body["days_until"] == 74
    assert next_body["last_checked_at"].endswith("+01:00")


@pytest.mark.anyio
async def test_temporary_row_visible_with_include_minor(
    client: AsyncClient, plk_log_db: str
) -> None:
    await _run_job(
        plk_log_db, lambda day: diagram_for(day, march=True, temporary=True)
    )
    hidden = await client.get("/api/v1/timetable-changes")
    assert hidden.status_code == 200
    kinds_dates = [
        (item["kind"], item["effective_date"]) for item in hidden.json()["changes"]
    ]
    assert ("temporary", "2027-01-10") not in kinds_dates

    visible = await client.get("/api/v1/timetable-changes?include_minor=true")
    assert visible.status_code == 200
    temporary = [
        item
        for item in visible.json()["changes"]
        if item["effective_date"] == "2027-01-10"
    ]
    assert len(temporary) == 1
    row = temporary[0]
    assert row["kind"] == "temporary"
    assert row["valid_to"] == "2027-01-16"
    train = next(t for t in row["trains"] if t["train_number"] == "30684")
    assert train["arr_delta_min"] == 2

    default_next = await client.get("/api/v1/timetable-changes/next")
    assert default_next.json()["effective_date"] == "2027-03-14"

    minor_next = await client.get("/api/v1/timetable-changes/next?include_minor=true")
    assert minor_next.json()["kind"] == "temporary"
    assert minor_next.json()["effective_date"] == "2027-01-10"

    no_temp = await client.get(
        "/api/v1/timetable-changes?include_temporary=false&include_minor=true"
    )
    assert all(item["kind"] != "temporary" for item in no_temp.json()["changes"])


@pytest.mark.anyio
async def test_significant_temporary_appears_by_default(
    client: AsyncClient, plk_log_db: str
) -> None:
    await _run_job(
        plk_log_db,
        lambda day: diagram_for(day, temporary=True),
        timetable_significant_changed=1,
    )
    listing = await client.get("/api/v1/timetable-changes")
    assert listing.status_code == 200
    temporary = [
        item
        for item in listing.json()["changes"]
        if item["effective_date"] == "2027-01-10"
    ]
    assert len(temporary) == 1
    assert temporary[0]["kind"] == "temporary"
    assert temporary[0]["significant"] is True


@pytest.mark.anyio
async def test_next_skips_already_started_change(
    client: AsyncClient, plk_log_db: str
) -> None:
    connection = connect(plk_log_db)
    ensure_tables(connection)
    now_epoch = int(FROZEN.timestamp())
    connection.execute(
        """
        UPDATE timetable_watch_meta
        SET last_success_at = ?, official_status_json = ?
        WHERE id = 1
        """,
        (now_epoch, "[]"),
    )
    details = json.dumps({"trains": []})
    connection.execute(
        """
        INSERT INTO timetable_changes (
            kind, effective_date, valid_to, compared_with_date, significant,
            changed_count, added_count, removed_count, minor_count,
            details_json, signature, matches_official_correction,
            official_correction_date, first_seen_at, days_ahead_when_first_seen
        ) VALUES
        ('persistent', '2026-12-29', NULL, '2026-12-22', 1, 4, 0, 0, 0, ?, 'old', 0, NULL, ?, 0),
        ('persistent', '2027-03-14', NULL, '2027-03-08', 1, 30, 0, 0, 0, ?, 'march', 1, '2027-03-14', ?, 74)
        """,
        (details, now_epoch, details, now_epoch),
    )
    connection.commit()
    connection.close()

    nxt = await client.get("/api/v1/timetable-changes/next")
    assert nxt.status_code == 200
    assert nxt.json()["effective_date"] == "2027-03-14"

    connection = connect(plk_log_db)
    connection.execute("DELETE FROM timetable_changes WHERE effective_date = '2027-03-14'")
    connection.commit()
    connection.close()
    empty = await client.get("/api/v1/timetable-changes/next")
    assert empty.status_code == 200
    assert empty.json()["effective_date"] is None
    assert "last_checked_at" in empty.json()


@pytest.mark.anyio
async def test_no_changes_empty_payload(client: AsyncClient, plk_log_db: str) -> None:
    await _run_job(plk_log_db, lambda day: diagram_for(day))
    listing = await client.get("/api/v1/timetable-changes")
    assert listing.status_code == 200
    assert listing.json()["changes"] == []
    nxt = await client.get("/api/v1/timetable-changes/next")
    assert nxt.status_code == 200
    assert nxt.json()["effective_date"] is None


@pytest.mark.anyio
async def test_stale_when_never_ran_or_too_old(
    client: AsyncClient, plk_log_db: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    listing = await client.get("/api/v1/timetable-changes")
    nxt = await client.get("/api/v1/timetable-changes/next")
    assert listing.status_code == 503
    assert listing.json() == {"error": "timetable_watch_stale"}
    assert nxt.status_code == 503
    assert nxt.json() == {"error": "timetable_watch_stale"}

    await _run_job(plk_log_db, lambda day: diagram_for(day))
    later = FROZEN + timedelta(hours=49)
    monkeypatch.setattr("app.timetable.now_warsaw", lambda: later)
    stale = await client.get("/api/v1/timetable-changes")
    assert stale.status_code == 503
    assert stale.json() == {"error": "timetable_watch_stale"}


@pytest.mark.anyio
async def test_invalid_include_minor_is_422(client: AsyncClient) -> None:
    response = await client.get("/api/v1/timetable-changes?include_minor=maybe")
    assert response.status_code == 422


@pytest.mark.anyio
async def test_endpoints_serve_precomputed_rows_with_empty_snapshots(
    client: AsyncClient, plk_log_db: str
) -> None:
    connection = connect(plk_log_db)
    ensure_tables(connection)
    connection.execute("DROP TABLE IF EXISTS timetable_snapshots")
    now_epoch = int(FROZEN.timestamp())
    march_trains = {
        "trains": [
            {
                "train_number": "33488",
                "before": {"departure": "22:36", "arrival": "23:04"},
                "after": {"departure": "23:06", "arrival": "23:34"},
                "dep_delta_min": 30,
                "arr_delta_min": 30,
            },
            {
                "train_number": "33282",
                "before": {"departure": "17:10", "arrival": "17:38"},
                "after": {"departure": "16:53", "arrival": "17:21"},
                "dep_delta_min": -17,
                "arr_delta_min": -17,
            },
        ]
    }
    temp_trains = {
        "trains": [
            {
                "train_number": "30684",
                "before": {"departure": "18:12", "arrival": "18:40"},
                "after": {"departure": "18:12", "arrival": "18:42"},
                "dep_delta_min": 0,
                "arr_delta_min": 2,
            }
        ]
    }
    connection.execute(
        """
        UPDATE timetable_watch_meta
        SET last_success_at = ?, official_status_json = ?
        WHERE id = 1
        """,
        (
            now_epoch,
            json.dumps(
                [
                    {"date": "2027-03-14", "status": "change_detected"},
                    {"date": "2027-06-13", "status": "no_change_on_official_date"},
                ]
            ),
        ),
    )
    connection.execute(
        """
        INSERT INTO timetable_changes (
            kind, effective_date, valid_to, compared_with_date, significant,
            changed_count, added_count, removed_count, minor_count,
            details_json, signature, matches_official_correction,
            official_correction_date, first_seen_at, days_ahead_when_first_seen
        ) VALUES
        ('temporary', '2027-01-10', '2027-01-16', '2027-01-03', 0, 1, 0, 0, 0, ?, 'temp', 0, NULL, ?, 11),
        ('persistent', '2027-03-14', NULL, '2027-03-08', 1, 30, 0, 0, 0, ?, 'march', 1, '2027-03-14', ?, 74)
        """,
        (
            json.dumps(temp_trains),
            now_epoch,
            json.dumps(march_trains),
            now_epoch,
        ),
    )
    connection.commit()
    connection.close()

    with respx.mock(assert_all_mocked=False, assert_all_called=False) as router:
        schedules = router.get("https://pdp-api.plk-sa.pl/api/v1/schedules")
        operations = router.get("https://pdp-api.plk-sa.pl/api/v1/operations")
        listing = await client.get("/api/v1/timetable-changes?include_minor=true")
        nxt = await client.get("/api/v1/timetable-changes/next")
        assert schedules.call_count == 0
        assert operations.call_count == 0

    assert listing.status_code == 200
    body = listing.json()
    assert [item["effective_date"] for item in body["changes"]] == [
        "2027-01-10",
        "2027-03-14",
    ]
    assert body["changes"][0]["kind"] == "temporary"
    assert body["changes"][0]["trains"][0]["arr_delta_min"] == 2
    assert body["changes"][1]["kind"] == "persistent"
    assert body["changes"][1]["days_until"] == 74
    assert body["official_dates"][0]["status"] == "change_detected"
    assert body["last_checked_at"] == epoch_to_warsaw_iso(now_epoch)

    assert nxt.status_code == 200
    assert nxt.json()["effective_date"] == "2027-03-14"
    assert nxt.json()["changed"] == 30
    assert nxt.json()["kind"] == "persistent"
