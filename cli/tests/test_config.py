"""config.toml, the token store (keychain or a 0600 file), runs.json, and the HTTP client's guards."""

from __future__ import annotations

import json
import sys
import types

import httpx
import pytest

from trun_cli import client, config


def test_config_toml_round_trip_and_defaults(trun_home):
    cfg = config.load()
    assert cfg["agent"] == "claude" and cfg["at_a_time"] == 1 and cfg["quiet_seconds"] == 300 and cfg["agents"] == {}
    config.update(server="https://t.example", at_a_time=3)
    config.set_agent_setting("cursor", bin="/opt/cursor-agent", args=["--model", "gpt-5"])
    cfg = config.load()
    assert cfg["server"] == "https://t.example" and cfg["at_a_time"] == 3
    assert config.agent_settings(cfg, "cursor") == {"bin": "/opt/cursor-agent", "args": ["--model", "gpt-5"]}
    text = (trun_home / "config.toml").read_text()
    assert 'server = "https://t.example"' in text and "[agents.cursor]" in text
    assert config.file_mode(trun_home / "config.toml") == 0o600
    config.set_agent_setting("cursor", bin=None)
    assert config.agent_settings(config.load(), "cursor") == {"args": ["--model", "gpt-5"]}


def test_bad_toml_is_reported(trun_home):
    (trun_home / "config.toml").write_text("server = \n")
    with pytest.raises(SystemExit, match="not valid TOML"):
        config.load()


def test_token_falls_back_to_a_0600_file(trun_home):
    where = config.store_token("https://t.example", "tr_secret1")
    path = trun_home / "credentials"
    assert where == str(path) and config.file_mode(path) == 0o600
    assert json.loads(path.read_text()) == {"https://t.example": "tr_secret1"}
    assert config.read_token("https://t.example") == "tr_secret1"
    assert "tr_secret1" not in (trun_home / "config.toml").read_text() if (trun_home / "config.toml").exists() else True
    assert config.delete_token("https://t.example") is True
    assert not path.exists() and config.read_token("https://t.example") == ""


class _MemoryKeyring:
    def __init__(self, broken: bool = False) -> None:
        self.store: dict = {}
        self.broken = broken

    def set_password(self, service, user, value):
        if self.broken:
            raise RuntimeError("locked")
        self.store[(service, user)] = value

    def get_password(self, service, user):
        return self.store.get((service, user))

    def delete_password(self, service, user):
        self.store.pop((service, user))


def _install_keyring(monkeypatch, kr):
    fail_mod = types.ModuleType("keyring.backends.fail")

    class FailKeyring:
        pass

    fail_mod.Keyring = FailKeyring
    backends = types.ModuleType("keyring.backends")
    backends.fail = fail_mod
    mod = types.ModuleType("keyring")
    mod.backends = backends
    mod.get_keyring = lambda: object()
    mod.set_password, mod.get_password, mod.delete_password = kr.set_password, kr.get_password, kr.delete_password
    monkeypatch.setitem(sys.modules, "keyring", mod)
    monkeypatch.setitem(sys.modules, "keyring.backends", backends)
    monkeypatch.setitem(sys.modules, "keyring.backends.fail", fail_mod)
    monkeypatch.delenv("TRUN_NO_KEYRING", raising=False)


def test_token_goes_to_the_keychain_when_there_is_one(trun_home, monkeypatch):
    kr = _MemoryKeyring()
    _install_keyring(monkeypatch, kr)
    assert config.store_token("https://t.example", "tr_k") == "keychain"
    assert kr.store == {("trun", "https://t.example"): "tr_k"} and not (trun_home / "credentials").exists()
    assert config.read_token("https://t.example") == "tr_k"
    assert config.delete_token("https://t.example") and kr.store == {}


def test_a_failing_keychain_falls_back_to_the_file(trun_home, monkeypatch):
    _install_keyring(monkeypatch, _MemoryKeyring(broken=True))
    assert config.store_token("https://t.example", "tr_f") == str(trun_home / "credentials")
    assert config.file_mode(trun_home / "credentials") == 0o600


def test_runs_json(trun_home):
    config.put_run("run_1", {"key": "S-1", "mode": "interactive"})
    config.put_run("run_1", {"lease_expires_at": "x"})
    assert config.runs() == {"run_1": {"key": "S-1", "mode": "interactive", "lease_expires_at": "x"}}
    assert config.file_mode(trun_home / "runs.json") == 0o600
    config.drop_run("run_1")
    assert config.runs() == {}


def test_client_scrubs_secrets_and_sends_fixed_bodies():
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json={"run_id": "r", "notice": "ok"})

    api = client.Api("https://t.example", "tr_tok", http=httpx.Client(transport=httpx.MockTransport(handler)))
    api.add_secret("ghp_supersecretvalue")
    api.log("run_x", ["token is ghp_supersecretvalue!", "fine"])
    api.report_done("run_x", ["https://github.com/a/b/pull/1"], "npm test", "out ghp_supersecretvalue",
                    {"input_tokens": 5, "output_tokens": 1, "source": "measured", "extra": "dropped"})
    api.release("run_x", "because", {"input_tokens": 1, "source": "unavailable"})
    bodies = [json.loads(r.content) for r in seen]
    assert bodies[0] == {"lines": ["token is [redacted]!", "fine"]}
    assert bodies[1]["test_output"] == "out [redacted]" and bodies[1]["usage"] == {
        "input_tokens": 5, "output_tokens": 1, "cache_read_tokens": 0, "cache_write_tokens": 0, "source": "measured"}
    assert bodies[2] == {"reason": "because"}  # unavailable usage is not sent
    assert all(r.headers["authorization"] == "Bearer tr_tok" for r in seen)
    assert not any(b"ghp_supersecretvalue" in r.content for r in seen)


def test_client_errors_carry_the_server_message():
    api = client.Api("https://t.example", "tr_tok", http=httpx.Client(transport=httpx.MockTransport(
        lambda r: httpx.Response(409, json={"error": "This job has ended."}))))
    with pytest.raises(client.ApiError) as e:
        api.heartbeat("run_x")
    assert e.value.status == 409 and e.value.message == "This job has ended."
    nobody = client.Api("https://t.example")
    with pytest.raises(client.ApiError, match="trun login"):
        nobody.heartbeat("run_x")


def test_ticket_body_keeps_only_form_fields():
    body = client._ticket_body({"summary": "S", "phase": None, "depends_on": "A-1, A-2", "criteria": [{"id": "AC-1", "x": 1}],
                                "token": "nope"}, "why", "S-3")
    assert body == {"summary": "S", "phase": "", "depends_on": ["A-1", "A-2"], "criteria": [{"id": "AC-1", "x": "1"}],
                    "reason": "why", "from_ticket": "S-3"}


def test_trun_can_sets_shows_and_clears_the_abilities(trun_home, tmp_path, monkeypatch):
    import os
    import stat

    from typer.testing import CliRunner

    from trun_cli.main import app as trun_app

    bindir = tmp_path / "bin"
    bindir.mkdir()
    fake = bindir / "claude"
    fake.write_text("#!/bin/sh\necho 'No MCP servers configured. Use claude mcp add to add a server.'\n")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bindir) + os.pathsep + os.environ.get("PATH", ""))

    def run(*args):
        return CliRunner().invoke(trun_app, ["can", *args])

    assert "none of browser, desktop, mobile" in run().output
    assert "found by itself" in run().output
    assert run("mobile,browser").exit_code == 0
    assert config.load()["can"] == ["browser", "mobile"] and config.abilities(config.load()) == ["browser", "mobile"]
    assert "This agent can: browser, mobile (set by you)." in run().output
    bad = run("teleport")
    assert bad.exit_code != 0 and "Unknown: teleport" in bad.output
    assert config.load()["can"] == ["browser", "mobile"]
    assert run("--none").exit_code == 0 and config.load()["can"] == []
    assert run("--auto").exit_code == 0 and "can" not in config.load()


def test_next_job_sends_can_only_when_set(trun_home, monkeypatch):
    api = client.Api("https://t.example", "tok")
    bodies = []
    monkeypatch.setattr(client.Api, "_request", lambda self, method, path, body=None: bodies.append(body) or None)
    api.next_job("laptop", "claude")
    api.next_job("laptop", "claude", can=["browser"])
    assert "can" not in bodies[0] and bodies[1]["can"] == ["browser"]


def test_next_job_sends_models_only_when_set(trun_home, monkeypatch):
    api = client.Api("https://t.example", "tok")
    bodies = []
    monkeypatch.setattr(client.Api, "_request", lambda self, method, path, body=None: bodies.append(body) or None)
    api.next_job("laptop", "claude")
    api.next_job("laptop", "claude", model="opus", review_model="haiku")
    assert "model" not in bodies[0] and "review_model" not in bodies[0]
    assert bodies[1]["model"] == "opus" and bodies[1]["review_model"] == "haiku"
