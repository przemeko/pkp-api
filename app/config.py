import os
from dataclasses import dataclass


def _env(name: str, default: str) -> str:
    value = os.environ.get(name)
    if value is None or value.strip() == "":
        return default
    return value.strip()


def _strip_trailing_slash(url: str) -> str:
    return url.rstrip("/")


@dataclass(frozen=True)
class Settings:
    plk_api_key: str
    plk_api_base_url: str
    plk_timeout_seconds: float
    departures_deadline_seconds: float
    from_station_id: int
    to_station_id: int
    from_station_name: str
    to_station_name: str
    plk_log_db_path: str
    timetable_watch_timeout_seconds: float
    timetable_min_daily_remaining: int
    timetable_min_hourly_remaining: int
    timetable_significant_changed: int
    timetable_stale_after_hours: float
    timetable_baseline_lookback_days: int

    @property
    def has_api_key(self) -> bool:
        return self.plk_api_key.strip() != ""


def load_settings() -> Settings:
    raw_key = os.environ.get("PLK_API_KEY", "")
    return Settings(
        plk_api_key=raw_key.strip() if raw_key is not None else "",
        plk_api_base_url=_strip_trailing_slash(
            _env("PLK_API_BASE_URL", "https://pdp-api.plk-sa.pl")
        ),
        plk_timeout_seconds=float(_env("PLK_TIMEOUT_SECONDS", "8.0")),
        departures_deadline_seconds=float(_env("DEPARTURES_DEADLINE_SECONDS", "8.0")),
        from_station_id=int(_env("FROM_STATION_ID", "79632")),
        to_station_id=int(_env("TO_STATION_ID", "80416")),
        from_station_name=_env("FROM_STATION_NAME", "Staniątki"),
        to_station_name=_env("TO_STATION_NAME", "Kraków Główny"),
        plk_log_db_path=_env("PLK_LOG_DB_PATH", "/var/lib/pkp-api/plk_logs.db"),
        timetable_watch_timeout_seconds=float(
            _env("TIMETABLE_WATCH_TIMEOUT_SECONDS", "20.0")
        ),
        timetable_min_daily_remaining=int(_env("TIMETABLE_MIN_DAILY_REMAINING", "100")),
        timetable_min_hourly_remaining=int(
            _env("TIMETABLE_MIN_HOURLY_REMAINING", "15")
        ),
        timetable_significant_changed=int(_env("TIMETABLE_SIGNIFICANT_CHANGED", "3")),
        timetable_stale_after_hours=float(_env("TIMETABLE_STALE_AFTER_HOURS", "48")),
        timetable_baseline_lookback_days=int(
            _env("TIMETABLE_BASELINE_LOOKBACK_DAYS", "14")
        ),
    )


settings = load_settings()
