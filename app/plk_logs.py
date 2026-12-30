import logging
import os
import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

logger = logging.getLogger("pkp_api")
WARSAW = ZoneInfo("Europe/Warsaw")

_CREATE_TABLE = """
CREATE TABLE IF NOT EXISTS plk_logs (
    id INTEGER PRIMARY KEY,
    requested_at TEXT NOT NULL,
    endpoint TEXT NOT NULL,
    http_status INTEGER,
    hourly_limit INTEGER,
    hourly_remaining INTEGER,
    daily_limit INTEGER,
    daily_remaining INTEGER,
    user_agent TEXT
)
"""

_CREATE_INDEX = """
CREATE INDEX IF NOT EXISTS idx_plk_logs_requested_at
ON plk_logs (requested_at)
"""


def _header_int(headers: object, name: str) -> int | None:
    if headers is None:
        return None
    getter = getattr(headers, "get", None)
    if getter is None:
        return None
    raw = getter(name)
    if raw is None:
        return None
    text = str(raw).strip()
    if text == "":
        return None
    try:
        return int(text)
    except ValueError:
        return None


def record_plk_log(
    db_path: str,
    endpoint: str,
    http_status: int | None,
    headers: object,
    user_agent: str | None,
) -> None:
    """Insert one upstream-call log row. Never raises to the caller."""
    try:
        parent = os.path.dirname(db_path)
        if parent:
            os.makedirs(parent, exist_ok=True)

        requested_at = datetime.now(WARSAW).replace(microsecond=0).isoformat()
        row = (
            requested_at,
            endpoint,
            http_status,
            _header_int(headers, "X-RateLimit-Hourly-Limit"),
            _header_int(headers, "X-RateLimit-Hourly-Remaining"),
            _header_int(headers, "X-RateLimit-Daily-Limit"),
            _header_int(headers, "X-RateLimit-Daily-Remaining"),
            user_agent,
        )

        connection = sqlite3.connect(db_path)
        try:
            connection.execute(_CREATE_TABLE)
            connection.execute(_CREATE_INDEX)
            connection.execute(
                """
                INSERT INTO plk_logs (
                    requested_at,
                    endpoint,
                    http_status,
                    hourly_limit,
                    hourly_remaining,
                    daily_limit,
                    daily_remaining,
                    user_agent
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                row,
            )
            connection.commit()
        finally:
            connection.close()
    except (sqlite3.Error, OSError) as exc:
        logger.warning("failed to record PLK log: %s", exc)
