import os
from dataclasses import replace

# Load the app only after the test API key is in the environment.
# pytest imports conftest before test modules, and Settings is read at import.
os.environ["PLK_API_KEY"] = "test-key"
os.environ.setdefault("PLK_API_BASE_URL", "https://pdp-api.plk-sa.pl")

import pytest

from app import main
from app.config import settings


@pytest.fixture(autouse=True)
def rate_limit_db(tmp_path, monkeypatch: pytest.MonkeyPatch) -> str:
    db_path = str(tmp_path / "plk_rate_limits.db")
    patched = replace(settings, rate_limit_db_path=db_path)
    monkeypatch.setattr(main, "settings", patched)
    monkeypatch.setattr("app.config.settings", patched)
    return db_path
