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
    from_station_id: int
    to_station_id: int
    from_station_name: str
    to_station_name: str
    rate_limit_db_path: str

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
        from_station_id=int(_env("FROM_STATION_ID", "79632")),
        to_station_id=int(_env("TO_STATION_ID", "80416")),
        from_station_name=_env("FROM_STATION_NAME", "Staniątki"),
        to_station_name=_env("TO_STATION_NAME", "Kraków Główny"),
        rate_limit_db_path=_env(
            "RATE_LIMIT_DB_PATH", "/var/lib/pkp-api/plk_rate_limits.db"
        ),
    )


settings = load_settings()
