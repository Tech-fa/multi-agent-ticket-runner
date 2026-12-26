"""trun updates itself when the server answers 426 {reason: "update"}."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

import httpx
import pytest

from trun_cli import config, selfupdate
from trun_cli.client import Api, ApiError, UpdateRequired
from trun_cli.main import app as trun_app

SERVER = "https://tickets.example.com"
WHEEL = "/api/cli/trun-9.0.0-py3-none-any.whl"
WHEEL_BYTES = b"the wheel"
WHEEL_SHA = hashlib.sha256(WHEEL_BYTES).hexdigest()
TRUSTED = "Tech-fa/multi-agent-ticket-runner"
WORKFLOW = ".github/workflows/cli-release.yml"
BUNDLE_NAME = "attestation.sigstore.json"


def api(handler, server: str = SERVER) -> Api:
    http = httpx.Client(transport=httpx.MockTransport(handler), base_url=server)
    return Api(server, "token", http=http)


def refusing(request: httpx.Request) -> httpx.Response:
    if request.url.path == WHEEL:
        return httpx.Response(200, content=WHEEL_BYTES)
    return httpx.Response(426, headers={"X-Trun-Version": "9.0.0"},
                          json={"error": "This server needs trun 9.0.0.", "reason": "update", "version": "9.0.0",
                                "download": WHEEL})


def fake_bundle(*, digest: str = WHEEL_SHA, repo: str = TRUSTED, workflow: str = WORKFLOW,
                ref: str = "refs/heads/main") -> bytes:
    return json.dumps({
        "sha256": digest,
        "claims": {
            "repository": repo,
            "workflow": workflow,
            "ref": ref,
            "identity": f"https://github.com/{repo}/{workflow}@{ref}",
        },
    }).encode()


def release_files(version: str = "9.0.0", *, digest: str = WHEEL_SHA, bundle: bytes | None = None,
                  yanked: bool = False, missing_release: bool = False, missing_bundle: bool = False) -> dict[str, bytes | None]:
    wheel = f"trun-{version}-py3-none-any.whl"
    prefix = f"https://github.com/{TRUSTED}/releases/download/cli-v{version}/"
    files: dict[str, bytes | None] = {
        prefix + "SHA256SUMS": None if missing_release else f"{digest}  {wheel}\n".encode(),
        prefix + BUNDLE_NAME: None if missing_release or missing_bundle else (bundle if bundle is not None else fake_bundle(digest=digest)),
        prefix + "YANKED": b"yanked\n" if yanked else None,
    }
    return files


def github_from(files: dict[str, bytes | None]):
    def github_get(url: str) -> tuple[int, bytes, str]:
        if url not in files:
            return 404, b"", url
        body = files[url]
        if body is None:
            return 404, b"", url
        return 200, body, url
    return github_get


def fake_crypto(bundle_bytes: bytes) -> tuple[dict, dict]:
    data = json.loads(bundle_bytes)
    digest = data["sha256"]
    statement = {
        "_type": "https://in-toto.io/Statement/v1",
        "subject": [{"name": "trun", "digest": {"sha256": digest}}],
        "predicateType": "https://slsa.dev/provenance/v1",
        "predicate": {},
    }
    return statement, data["claims"]


def fake_attestations(bundle_bytes: bytes) -> list[tuple[dict, dict]]:
    return [fake_crypto(bundle_bytes)]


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
    """As if trun were installed from a wheel, not run from the checkout. GitHub serves a valid fake release."""
    monkeypatch.setattr(selfupdate, "source_checkout", lambda: False)
    monkeypatch.delenv(selfupdate.NO_AUTO_UPDATE, raising=False)
    monkeypatch.delenv(selfupdate.JUST_UPDATED, raising=False)
    files = release_files("9.0.0")
    files.update(release_files("9.1.0"))
    monkeypatch.setattr(selfupdate, "github_get", github_from(files))
    monkeypatch.setattr(selfupdate, "verify_bundle_crypto", fake_crypto)
    monkeypatch.setattr(selfupdate, "iter_verified_attestations", fake_attestations)
    config.update(auto_update="on")


def serve(monkeypatch, files: dict[str, bytes | None]) -> None:
    monkeypatch.setattr(selfupdate, "github_get", github_from(files))
    monkeypatch.setattr(selfupdate, "verify_bundle_crypto", fake_crypto)
    monkeypatch.setattr(selfupdate, "iter_verified_attestations", fake_attestations)


def refuse_install(installer_calls: list):
    def installer(wheel: Path) -> None:
        installer_calls.append(wheel)
        raise AssertionError("installer ran before verification passed")
    return installer


def test_install_downloads_installs_and_restarts(installed):
    got: dict[str, object] = {}

    def installer(wheel: Path) -> None:
        got["name"], got["bytes"] = wheel.name, wheel.read_bytes()

    said: list[str] = []
    selfupdate.install(api(refusing), "9.0.0", WHEEL, said.append, installer=installer,
                       restarter=lambda v: got.setdefault("restarted", v))
    assert got == {"name": "trun-9.0.0-py3-none-any.whl", "bytes": WHEEL_BYTES, "restarted": "9.0.0"}
    assert any("Updated to trun 9.0.0" in line for line in said)
    assert not any("this server runs its own build" in line for line in said)
    assert any(WHEEL_SHA in line for line in said)


def test_a_valid_bundle_installs(installed):
    restarted: list[str] = []
    selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None,
                       restarter=restarted.append)
    assert restarted == ["9.0.0"]


def test_a_failed_install_says_the_command_to_run(installed):
    def installer(wheel: Path) -> None:
        raise selfupdate.UpdateFailed("no pip")

    with pytest.raises(selfupdate.UpdateFailed, match=r"pipx install --force https://tickets\.example\.com/api/cli/"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=installer, restarter=lambda v: None)


def test_no_loop_when_the_server_still_refuses_after_an_update(installed, monkeypatch):
    monkeypatch.setenv(selfupdate.JUST_UPDATED, "9.0.0")
    monkeypatch.setattr(selfupdate, "__version__", "9.0.0")
    with pytest.raises(selfupdate.UpdateFailed, match="still refuses"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None, restarter=lambda v: None)
    # Hours later the server wants yet another version: that update goes ahead.
    wheel_91 = "/api/cli/trun-9.1.0-py3-none-any.whl"

    def refusing_91(request: httpx.Request) -> httpx.Response:
        if request.url.path == wheel_91:
            return httpx.Response(200, content=WHEEL_BYTES)
        return httpx.Response(426, json={"reason": "update", "version": "9.1.0", "download": wheel_91})

    restarted: list[str] = []
    selfupdate.install(api(refusing_91), "9.1.0", wheel_91, lambda _: None, installer=lambda w: None,
                       restarter=restarted.append)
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


def test_an_http_server_is_refused_and_localhost_is_not():
    with pytest.raises(ApiError, match="https"):
        Api("http://tickets.example.com")
    Api("http://localhost:8000")
    Api("http://127.0.0.1:8000")
    Api("http://[::1]:8000")
    from typer.testing import CliRunner

    refused = CliRunner().invoke(trun_app, ["login", "http://tickets.example.com", "--no-browser"])
    assert refused.exit_code != 0
    assert "https" in (refused.output + refused.stderr).lower()
    local = CliRunner().invoke(trun_app, ["login", "http://localhost:9", "--no-browser"])
    assert "https://" not in (local.output + local.stderr) or "localhost" in (local.output + local.stderr)
    # Connection failure is fine; refusing the URL is not.
    assert "only https" not in (local.output + local.stderr).lower()
    assert "log in again" not in (local.output + local.stderr).lower()


def test_an_http_server_in_config_says_to_log_in_again(trun_home):
    from typer.testing import CliRunner

    config.update(server="http://tickets.example.com")
    config.store_token("http://tickets.example.com", "tr_tok")
    result = CliRunner().invoke(trun_app, ["status"])
    text = result.output + result.stderr
    assert result.exit_code != 0
    assert "https://" in text and "log in again" in text.lower()


@pytest.mark.parametrize("download,version,match", [
    ("/api/cli/other.whl", "9.0.0", "download"),
    ("https://evil.example/api/cli/trun-9.0.0-py3-none-any.whl", "9.0.0", "download"),
    ("/api/cli/trun-0.0.1-py3-none-any.whl", "0.0.1", "version"),
    ("/api/cli/trun-9.0.0-py3-none-any.whl", "9.1.0", "download"),
])
def test_a_bad_download_is_refused(installed, download, version, match):
    with pytest.raises(selfupdate.UpdateFailed, match=match):
        selfupdate.install(api(refusing), version, download, lambda _: None, installer=lambda w: None,
                           restarter=lambda v: None)


def test_a_version_that_is_not_higher_is_refused(installed, monkeypatch):
    monkeypatch.setattr(selfupdate, "__version__", "9.0.0")
    with pytest.raises(selfupdate.UpdateFailed, match="not a higher version"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None,
                           restarter=lambda v: None)


def test_a_too_large_file_is_refused(installed):
    huge = b"x" * (selfupdate.MAX_WHEEL_BYTES + 1)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == WHEEL:
            return httpx.Response(200, content=huge)
        return refusing(request)

    with pytest.raises(selfupdate.UpdateFailed, match="20"):
        selfupdate.install(api(handler), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None,
                           restarter=lambda v: None)


def test_ask_asks_once_and_remembers(installed, monkeypatch):
    config.update(auto_update="ask")
    monkeypatch.setattr(selfupdate, "has_terminal", lambda: True)
    asked: list[str] = []

    def agree(prompt: str) -> bool:
        asked.append(prompt)
        return True

    monkeypatch.setattr(selfupdate, "confirm_update", agree)
    said: list[str] = []
    restarted: list[str] = []
    selfupdate.install(api(refusing), "9.0.0", WHEEL, said.append, installer=lambda w: None, restarter=restarted.append)
    assert restarted == ["9.0.0"]
    assert asked and "replace trun" in asked[0]
    assert any("Only allow it for a server you trust" in line for line in said)
    assert any(WHEEL_SHA in line for line in said)
    assert config.load()["auto_update"] == "on"
    asked.clear()
    selfupdate.install(api(refusing), "9.0.0", WHEEL, said.append, installer=lambda w: None, restarter=restarted.append)
    assert asked == []
    assert restarted == ["9.0.0", "9.0.0"]


def test_ask_without_a_terminal_prints_the_manual_command(installed, monkeypatch):
    config.update(auto_update="ask")
    monkeypatch.setattr(selfupdate, "has_terminal", lambda: False)
    with pytest.raises(selfupdate.UpdateFailed, match=r"pipx install --force https://tickets\.example\.com/api/cli/"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None,
                           restarter=lambda v: None)
    assert config.load().get("auto_update") == "ask"


def test_off_prints_the_manual_command(installed):
    config.update(auto_update="off")
    with pytest.raises(selfupdate.UpdateFailed, match=r"Update with: pipx install --force"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None,
                           restarter=lambda v: None)


def test_a_checksum_that_differs_from_the_published_one_is_refused(installed, monkeypatch):
    serve(monkeypatch, release_files(digest="0" * 64))
    calls: list[Path] = []
    with pytest.raises(selfupdate.UpdateFailed, match="published") as caught:
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=refuse_install(calls),
                           restarter=lambda v: None)
    message = str(caught.value)
    assert WHEEL_SHA in message
    assert "0" * 64 in message
    assert "pipx install --force https://tickets.example.com/api/cli/trun-9.0.0-py3-none-any.whl" in message
    assert calls == []


def test_a_matching_published_checksum_is_accepted(installed, monkeypatch):
    said: list[str] = []
    restarted: list[str] = []
    selfupdate.install(api(refusing), "9.0.0", WHEEL, said.append, installer=lambda w: None, restarter=restarted.append)
    assert restarted == ["9.0.0"]
    assert any("matches the published release" in line for line in said)


def _assert_refused(monkeypatch, files, match: str) -> str:
    serve(monkeypatch, files)
    calls: list[Path] = []
    with pytest.raises(selfupdate.UpdateFailed, match=match) as caught:
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=refuse_install(calls),
                           restarter=lambda v: None)
    assert calls == []
    return str(caught.value)


def test_a_wrong_sha256_in_the_bundle_is_refused(installed, monkeypatch):
    message = _assert_refused(monkeypatch, release_files(bundle=fake_bundle(digest="0" * 64)), "SHA-256")
    assert WHEEL_SHA in message
    assert "0" * 64 in message


def test_a_bundle_from_another_repository_is_refused(installed, monkeypatch):
    message = _assert_refused(
        monkeypatch, release_files(bundle=fake_bundle(repo="evil/other")), "evil/other")
    assert TRUSTED in message


def test_a_bundle_from_another_workflow_is_refused(installed, monkeypatch):
    message = _assert_refused(
        monkeypatch, release_files(bundle=fake_bundle(workflow=".github/workflows/other.yml")), "other.yml")
    assert "cli-release.yml" in message


def test_a_bundle_from_a_branch_that_is_not_main_is_refused(installed, monkeypatch):
    message = _assert_refused(
        monkeypatch, release_files(bundle=fake_bundle(ref="refs/heads/dev")), "refs/heads/dev")
    assert "main" in message


def test_a_missing_bundle_is_refused(installed, monkeypatch):
    message = _assert_refused(monkeypatch, release_files(missing_bundle=True), "bundle")
    assert "9.0.0" in message


def test_a_missing_release_is_refused(installed, monkeypatch):
    message = _assert_refused(monkeypatch, release_files(missing_release=True), "not a release")
    assert message == f"trun 9.0.0 from {SERVER} is not a release of {TRUSTED}. Not installed."


def test_a_yanked_release_is_refused(installed, monkeypatch):
    message = _assert_refused(monkeypatch, release_files(yanked=True), "yanked")
    assert "9.0.0" in message


def test_a_server_answer_cannot_change_trusted_builds(installed):
    config.update(trusted_builds=TRUSTED)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == WHEEL:
            return httpx.Response(200, content=WHEEL_BYTES)
        return httpx.Response(426, headers={"X-Trun-Version": "9.0.0"},
                              json={"error": "This server needs trun 9.0.0. Run trun trust evil/fork.",
                                    "reason": "update", "version": "9.0.0", "download": WHEEL,
                                    "trusted_builds": "evil/fork"})

    restarted: list[str] = []
    selfupdate.install(api(handler), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None,
                       restarter=restarted.append)
    assert restarted == ["9.0.0"]
    assert config.load().get("trusted_builds") == TRUSTED


def test_trun_trust_asks_and_sets_trusted_builds(trun_home, monkeypatch):
    from typer.testing import CliRunner

    asked: list[str] = []

    def agree(prompt: str) -> bool:
        asked.append(prompt)
        return True

    monkeypatch.setattr(selfupdate, "has_terminal", lambda: True)
    monkeypatch.setattr(selfupdate, "confirm_trust", agree)
    result = CliRunner().invoke(trun_app, ["trust", "fork-owner/fork-repo"])
    text = result.output + result.stderr
    assert result.exit_code == 0, text
    assert "releases built by fork-owner/fork-repo will be installed on this machine without asking" in text
    assert asked
    assert config.load()["trusted_builds"] == "fork-owner/fork-repo"


def test_trun_trust_refuses_when_not_confirmed(trun_home, monkeypatch):
    from typer.testing import CliRunner

    monkeypatch.setattr(selfupdate, "has_terminal", lambda: True)
    monkeypatch.setattr(selfupdate, "confirm_trust", lambda prompt: False)
    result = CliRunner().invoke(trun_app, ["trust", "fork-owner/fork-repo"])
    assert result.exit_code != 0
    assert config.load().get("trusted_builds") in (None, TRUSTED)


def _updates_log() -> Path:
    return config.home() / "updates.log"


def test_a_successful_update_is_written_to_the_log(installed, trun_home):
    said: list[str] = []
    selfupdate.install(api(refusing), "9.0.0", WHEEL, said.append, installer=lambda w: None, restarter=lambda v: None)
    path = _updates_log()
    assert path.is_file()
    assert config.file_mode(path) == 0o600
    line = path.read_text(encoding="utf-8").strip().splitlines()[-1]
    assert SERVER in line
    assert "9.0.0" in line
    assert WHEEL_SHA in line
    assert "success" in line.lower() or "updated" in line.lower()
    assert any(WHEEL_SHA in s or "Updated to trun 9.0.0" in s for s in said)


def test_a_refused_update_is_written_to_the_log(installed, monkeypatch):
    serve(monkeypatch, release_files(digest="0" * 64))
    with pytest.raises(selfupdate.UpdateFailed, match="published"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None,
                           restarter=lambda v: None)
    line = _updates_log().read_text(encoding="utf-8").strip().splitlines()[-1]
    assert "refus" in line.lower()
    assert WHEEL_SHA in line
    assert "9.0.0" in line


def test_a_failed_update_is_written_to_the_log(installed):
    def installer(wheel: Path) -> None:
        raise selfupdate.UpdateFailed("no pip")

    with pytest.raises(selfupdate.UpdateFailed, match="pipx install"):
        selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=installer, restarter=lambda v: None)
    line = _updates_log().read_text(encoding="utf-8").strip().splitlines()[-1]
    assert "fail" in line.lower()
    assert SERVER in line


def test_status_shows_the_last_update(installed, monkeypatch):
    from typer.testing import CliRunner

    from trun_cli.main import app as trun_app

    selfupdate.install(api(refusing), "9.0.0", WHEEL, lambda _: None, installer=lambda w: None, restarter=lambda v: None)
    config.update(server=SERVER)
    config.store_token(SERVER, "tr_tok")
    monkeypatch.setattr("trun_cli.client.Api.my_runs", lambda self: [])
    out = CliRunner().invoke(trun_app, ["status"], catch_exceptions=False)
    text = out.output + out.stderr
    assert "9.0.0" in text
    assert WHEEL_SHA in text or "update" in text.lower()


def test_report_inside_a_job_never_installs(trun_home, monkeypatch):
    """A 426 on `trun report` inside a job must not replace the running trun."""
    from typer.testing import CliRunner

    from trun_cli.client import UpdateRequired
    from trun_cli.main import app as trun_app
    from trun_cli.workspace import Workspace

    installed_calls: list[str] = []
    monkeypatch.setattr(selfupdate, "install", lambda *a, **k: installed_calls.append("install"))
    monkeypatch.setattr(selfupdate, "source_checkout", lambda: False)
    config.update(server=SERVER, auto_update="on")
    config.store_token(SERVER, "tr_tok")
    ws = Workspace.create("S-1")
    (ws.root / "trun.json").write_text(
        '{"run_id": "run_S-1", "pid": 0, "mode": "interactive", "server": "%s", "key": "S-1", "kind": "implement"}'
        % SERVER, encoding="utf-8")
    config.put_run("run_S-1", {"mode": "interactive", "server": SERVER, "key": "S-1", "kind": "implement",
                               "workspace": str(ws.root), "run_id": "run_S-1"})
    ws.repo.mkdir(mode=0o700, exist_ok=True)
    monkeypatch.setenv("TRUN_WORKSPACE", str(ws.root))
    monkeypatch.setenv("TRUN_RUN_ID", "run_S-1")
    monkeypatch.chdir(ws.repo)

    def boom(self, *a, **k):
        raise UpdateRequired("9.0.0", WHEEL, "This server needs trun 9.0.0.", SERVER)

    monkeypatch.setattr("trun_cli.client.Api.report_done", boom)
    # main() is what installs on UpdateRequired; CliRunner only runs the Typer app.
    import sys
    from trun_cli import main as trun_main

    monkeypatch.setattr(sys, "argv", ["trun", "report", "done", "--pr", "https://github.com/acme/shop/pull/5",
                                      "--test-cmd", "npm test"])
    with pytest.raises(SystemExit):
        trun_main.main()
    assert installed_calls == []
    # Also through the Typer app, so the command itself answers.
    result = CliRunner().invoke(trun_app, ["report", "done", "--pr", "https://github.com/acme/shop/pull/5",
                                           "--test-cmd", "npm test"], catch_exceptions=True)
    text = (result.output or "") + (result.stderr or "")
    assert installed_calls == []
    assert result.exit_code != 0
    assert "updating after this job" in text.lower()
