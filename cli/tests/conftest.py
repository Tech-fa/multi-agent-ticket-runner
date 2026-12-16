"""Every test gets its own TRUN_HOME, no keychain, and none of a job's environment variables."""

from __future__ import annotations

import pytest


@pytest.fixture(autouse=True)
def trun_home(tmp_path_factory, monkeypatch):
    home = tmp_path_factory.mktemp("trun-home")
    monkeypatch.setenv("TRUN_HOME", str(home))
    monkeypatch.setenv("TRUN_NO_KEYRING", "1")
    for name in ("TRUN_TOKEN", "TRUN_RUN_ID", "TRUN_WORKSPACE", "TRUN_GIT_URL_TEMPLATE", "GH_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    from trun_cli import client

    monkeypatch.setattr(client, "HTTP_FACTORY", None)
    return home
