import sys
from pathlib import Path

import pytest


def pytest_configure(config):
    # pytest.ini sets --basetemp=build/pytest-tmp; pytest only creates the last
    # path component, so a fresh checkout without build/ fails every tmp_path test.
    basetemp = config.option.basetemp
    if basetemp:
        Path(basetemp).resolve().parent.mkdir(parents=True, exist_ok=True)


@pytest.fixture(autouse=True)
def _no_server_route_race(monkeypatch):
    """Tests that set SUBTITLE_SERVER_URL must not probe real servers at startup."""
    config = sys.modules.get("realtime_subtitle.core.config")
    if config is not None and hasattr(config, "server_router"):
        monkeypatch.setattr(config, "server_router", lambda: None)
    yield
