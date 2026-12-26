"""The trun version the server expects: headers on every response, 426 for an older trun, the wheel download."""

from __future__ import annotations

import os
from pathlib import Path

from ticket_runner import cliversion

from _api_fixtures import client, env  # noqa: F401 (fixtures)

OLD = {"User-Agent": "trun/0.1.0"}
SAME = {"User-Agent": "trun/0.2.0"}
NEWER = {"User-Agent": "trun/0.10.0"}


def wheels(*versions: str) -> Path:
    folder = Path(os.environ["TICKET_RUNNER_ROOT"]) / "cli-dist"
    folder.mkdir(parents=True, exist_ok=True)
    for v in versions:
        (folder / f"trun-{v}-py3-none-any.whl").write_bytes(b"wheel " + v.encode())
    return folder


def test_versions_compare_as_numbers():
    assert cliversion.too_old("0.1.9", "0.1.10")
    assert not cliversion.too_old("0.2.0", "0.1.10")
    assert not cliversion.too_old("0.2.0", "0.2.0")
    assert not cliversion.too_old("dev", "0.2.0")  # unreadable: let through
    assert cliversion.trun_version_of("trun/0.1.0") == "0.1.0"
    assert cliversion.trun_version_of("Mozilla/5.0") == ""


def test_every_response_says_the_versions(client):
    wheels("0.1.9", "0.2.0")  # the newest wheel wins
    response = client.get("/api/health")
    assert response.headers["x-trun-version"] == "0.2.0"
    assert response.headers["x-ticket-runner-version"]


def test_an_older_trun_is_told_to_update(client):
    wheels("0.2.0")
    response = client.post("/api/jobs/next", json={}, headers=OLD)
    assert response.status_code == 426
    body = response.json()
    assert body["reason"] == "update" and body["version"] == "0.2.0"
    assert body["download"] == "/api/cli/trun-0.2.0-py3-none-any.whl"
    assert response.headers["x-trun-version"] == "0.2.0"


def test_a_running_job_can_still_finish_on_the_old_version(client):
    wheels("0.2.0")
    for call in ("heartbeat", "log", "usage", "release", "report", "github-token"):
        response = client.post(f"/api/jobs/run_abc/{call}", json={}, headers=OLD)
        assert response.status_code != 426, call
    download = client.get("/api/files/1", headers=OLD)
    assert download.status_code != 426


def test_browsers_the_same_and_newer_trun_pass(client):
    wheels("0.2.0")
    for headers in ({}, SAME, NEWER):
        assert client.post("/api/jobs/next", json={}, headers=headers).status_code != 426, headers


def test_nothing_is_refused_without_a_wheel(client):
    response = client.post("/api/jobs/next", json={}, headers=OLD)
    assert response.status_code != 426
    assert "x-trun-version" not in response.headers
    assert client.get("/api/cli").status_code == 404


def test_an_old_trun_can_download_the_new_one(client):
    wheels("0.2.0")
    info = client.get("/api/cli", headers=OLD)
    assert info.status_code == 200 and info.json()["version"] == "0.2.0"
    download = client.get(info.json()["download"], headers=OLD)
    assert download.status_code == 200 and download.content == b"wheel 0.2.0"
    assert client.get("/api/cli/trun-0.1.0-py3-none-any.whl").status_code == 404
    assert client.get("/api/cli/..%2Fsecret").status_code == 404
