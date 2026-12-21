"""trun updates itself when the server answers 426 {reason: "update"}."""

from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from trun_cli import selfupdate
from trun_cli.client import Api, ApiError, UpdateRequired

SERVER = "https://tickets.example.com"
WHEEL = "/api/cli/trun-9.0.0-py3-none-any.whl"


def api(handler) -> Api:
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url=SERVER)
    return Api(SERVER, "token", http=http)


def refusing(request: httpx.Request) -> httpx.Response:
    if request.url.path == WHEEL:
        return httpx.Response(200, content=b"the wheel")
    return httpx.Response(426, headers={"X-Trun-Version": "9.0.0"},
                          json={"error": "This server needs trun 9.0.0.", "reason": "update", "version": "9.0.0",
                                "download": WHEEL})


def test_a_426_is_an_update_not_an_api_error():
    client = api(refusing)
    with pytest.raises(UpdateRequired) as caught:
        client.next_job("box", "claude")
    assert not isinstance(caught.value, ApiError)  # the retry loops must not swallow it
    assert caught.value.version == "9.0.0" and caught.value.download == WHEEL and caught.value.server == SERVER


def test_the_expected_version_is_read_from_every_response():
    client = api(lambda r: httpx.Response(200, headers={"X-Trun-Version": "1.2.3"}, json={"job": None}))
    client.next_job("box", "claude")
    assert client.expected_version == "1.2.3"


@pytest.fixture
def installed(monkeypatch):
    """As if trun were installed from a wheel, not run from the checkout."""
    monkeypatch.setattr(selfupdate, "source_checkout", lambda: False)
    monkeypatch.delenv(selfupdate.NO_AUTO_UPDATE, raising=False)
    monkeypatch.delenv(selfupdate.JUST_UPDATED, raising=False)


def test_install_downloads_installs_and_restarts(installed):
    got: dict[str, object] = {}

    def installer(wheel: Path) -> None:
        got["name"], got["bytes"] = wheel.name, wheel.read_bytes()

    said: list[str] = []
    selfupdate.install(api(refusing), "9.0.0", WHEEL, said.append, installer=installer,
                       restarter=lambda v: got.setdefault("restarted", v))
    assert got == {"name": "trun-9.0.0-py3-none-any.whl", "bytes": b"the wheel", "restarted": "9.0.0"}
    assert any("Updated to trun 9.0.0" in line for line in said)


def test_a_failed_install_says_the_command_to_run(installed):
    def installer(wheel: Path) -> None:
        raise selfupdate.UpdateFailed("no pip")

    with pytest.raises(selfupdate.UpdateFailed, match=r"pipx install --force https://tickets\.example\.com/api/cli/"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=installer, restarter=lambda v: None)


def test_no_loop_when_the_server_still_refuses_after_an_update(installed, monkeypatch):
    monkeypatch.setenv(selfupdate.JUST_UPDATED, "9.0.0")
    with pytest.raises(selfupdate.UpdateFailed, match="still refuses"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None, restarter=lambda v: None)
    # Hours later the server wants yet another version: that update goes ahead.
    restarted: list[str] = []
    selfupdate.install(api(refusing), "9.1.0", WHEEL, lambda _: None, installer=lambda w: None, restarter=restarted.append)
    assert restarted == ["9.1.0"]


def test_turned_off_or_a_source_checkout_only_says_what_to_do(monkeypatch):
    monkeypatch.delenv(selfupdate.JUST_UPDATED, raising=False)
    monkeypatch.setattr(selfupdate, "source_checkout", lambda: True)
    with pytest.raises(selfupdate.UpdateFailed, match="source checkout"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None, restarter=lambda v: None)
    monkeypatch.setattr(selfupdate, "source_checkout", lambda: False)
    monkeypatch.setenv(selfupdate.NO_AUTO_UPDATE, "1")
    with pytest.raises(selfupdate.UpdateFailed, match="Update with: pipx install"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None, restarter=lambda v: None)
