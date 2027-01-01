"""Running one job on this machine: the workspace, the project config, the agent, the watchdog, the cleanup.

`trun work` runs JobRunner.run() in a worker thread per job. `trun next` uses prepare() only and hands the
workspace to the person's own agent session.

While the agent runs:
- a heartbeat every HEARTBEAT_SECONDS with the usage so far (404/409: the job is no longer ours -> stop);
- the chat lines are uploaded in batches every LOG_SECONDS;
- the watchdog: no output for quiet_seconds -> stop and release ("went quiet"); longer than max_minutes ->
  stop and report need-help with the last log lines;
- `trun report …` run by the agent reaches this process through the workspace's relay folder, so the report
  carries the measured usage and the loop knows the job was reported.
- after the agent exits, heartbeats stop and the final usage (including the last turn) is sent.
Cleanup always runs: the config's cleanup, then every process left under the workspace. `trun work` then keeps the
workspace, with its installed packages and services, for its next job (warm.py) and runs services.down and
removes it when trun stops. Otherwise (--keep, `trun next`) services.down runs after the job.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from . import adapters, approve, config, gh, identity, limits, procs, projconf, sandbox
from .client import Api, ApiError, UpdateRequired
from .log_scrub import scrub_host_paths, secrets_from_env
from .warm import MARKER, Pool
from .workspace import GitError, Workspace, safe_filename, temp_env

HEARTBEAT_SECONDS = 60.0
LOG_SECONDS = 5.0
TOKEN_RENEW_SECONDS = 15 * 60  # ask for a new App token when the current one has less than this left
_FALLBACK_WARNED: set[int] = set()
LOG_BATCH_BYTES = 200 * 1024
COMMAND_TIMEOUT = 30 * 60
CLEANUP_TIMEOUT = 120
REPORT_GRACE_SECONDS = 120.0
TAIL_LINES = 30
CONFIG_CHANGE_NOTE = ("This pull request changes ticket-runner.yml. Its commands were not run. "
                      "Read the change.")

# Relayed calls: what `trun report|release|heartbeat|propose` inside a job may ask the running trun to send.
RELAY_JOB_OPS = {"report_done", "report_need_help", "report_review", "report_draft", "release", "heartbeat"}
RELAY_OTHER_OPS = {"ticket", "ticket_form", "projects", "create_ticket", "edit_ticket", "add_requirement", "edit_requirement"}
ENDING_OPS = {"report_done", "report_need_help", "report_review", "report_draft", "release"}


@dataclass
class Settings:
    machine: str
    agent: str = "claude"
    agent_bin: str = ""
    agent_flags: list[str] | None = None
    agent_args: list[str] = field(default_factory=list)
    agent_model: str = ""
    agent_review_model: str = ""
    quiet_seconds: float = 300.0
    max_minutes: float = 60.0
    keep: bool = False
    heartbeat_seconds: float = HEARTBEAT_SECONDS
    log_seconds: float = LOG_SECONDS
    can: list[str] = field(default_factory=list)  # hands-on review tests this agent can do (config `can`)
    sandbox: dict = field(default_factory=dict)  # config.toml snapshot for the file sandbox (mode, deny, write)
    identity: identity.Identity | None = None  # who the commits are by (identity.py). Merge jobs need none


def job_key(job: dict) -> str:
    if job.get("ticket"):
        return str(job["ticket"]["key"])
    if job.get("draft"):
        return "draft-" + str(job["draft"]["id"])
    return str(job.get("kind") or "job")


def _chat_is_work(line: str) -> bool:
    try:
        event = json.loads(line)
    except ValueError:
        return False
    return isinstance(event, dict) and event.get("type") in ("assistant", "tool_call")


def tail(path: Path, lines: int = TAIL_LINES) -> str:
    try:
        with open(path, "rb") as fh:
            fh.seek(0, os.SEEK_END)
            size = fh.tell()
            fh.seek(max(0, size - 64 * 1024))
            data = fh.read().decode("utf-8", "replace")
    except OSError:
        return ""
    return "\n".join(data.splitlines()[-lines:])


def write_json(path: Path, value: Any) -> None:
    tmp = path.with_name("." + path.name + "." + uuid.uuid4().hex[:6])
    tmp.write_text(json.dumps(value), encoding="utf-8")
    os.replace(tmp, path)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


def run_shell(command: str, cwd: Path, env: dict, log: Path, timeout: float = COMMAND_TIMEOUT,
              pgids: list[int] | None = None, label: str = "",
              box: sandbox.Session | None = None) -> tuple[int, str]:
    """A ticket-runner.yml command, in its own process group, output appended to agent.log."""
    argv = ["/bin/sh", "-c", command]
    if box is not None:
        argv = box.wrap(argv, cwd=cwd)
    with open(log, "ab") as out:
        out.write(f"\n$ {command}{'  # ' + label if label else ''}\n".encode())
        out.flush()
        proc = subprocess.Popen(argv, cwd=str(cwd), env=env, stdout=out, stderr=subprocess.STDOUT,
                                stdin=subprocess.DEVNULL, start_new_session=True)
        if pgids is not None:
            pgids.append(proc.pid)
        try:
            code = proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            procs.kill_group(proc.pid)
            proc.wait()
            code = 124
    return code, tail(log, 15)


# --- skipping projects whose prerequisites this machine lacks -------------------------------------------------

SKIP_SECONDS = 3600


def skip_project(project_id: int, reason: str, seconds: float = SKIP_SECONDS) -> None:
    data = read_json(config.skips_path()) or {}
    data[str(int(project_id))] = {"until": time.time() + seconds, "reason": reason}
    config.ensure_home()
    write_json(config.skips_path(), data)


def skipped_projects(now: float | None = None) -> dict[int, dict]:
    now = time.time() if now is None else now
    data = read_json(config.skips_path()) or {}
    return {int(k): v for k, v in data.items() if isinstance(v, dict) and float(v.get("until") or 0) > now}


def unskip_project(project_id: int) -> None:
    data = read_json(config.skips_path()) or {}
    if data.pop(str(int(project_id)), None) is not None:
        config.ensure_home()
        write_json(config.skips_path(), data)


# --- preparing the workspace (shared by `trun work` and `trun next`) --------------------------------------------

class Released(Exception):
    """The job could not start here; it was given back with this reason."""


class Prepared:
    def __init__(self, ws: Workspace, cfg: dict, env: dict, notes: list[str], pgids: list[int],
                 box: sandbox.Session | None = None) -> None:
        self.ws = ws
        self.cfg = cfg
        self.env = env
        self.notes = notes
        self.pgids = pgids
        self.box = box
        self.start_commit = ""  # HEAD before the job made any commit


def job_env(ws: Workspace | None, job: dict, gh_token: str = "", gh_config_dir: str = "") -> dict:
    env = gh.job_env(gh_token=gh_token, gh_config_dir=gh_config_dir)
    env["TRUN_RUN_ID"] = str(job["run_id"])
    if ws is not None:
        env.update(temp_env(ws.tmp))
        env["TRUN_WORKSPACE"] = str(ws.root)
    env["TRUN_HOME"] = str(config.home())
    return env


def arm_job_scrubbing(api: Api, env: dict | None = None) -> None:
    """Register the trun token, secret-looking job environment values and the commit email for request scrubbing."""
    api.add_secret(api.token)
    for name in identity.EMAIL_VARS:
        api.add_secret((env or {}).get(name, ""))
    for value in secrets_from_env(env):
        api.add_secret(value)


def _parse_expires(value: str) -> float:
    from datetime import datetime, timezone

    value = (value or "").strip()
    if value == "":
        return time.time() + 3600
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return time.time() + 3600
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp()


class JobToken:
    """The GitHub token of one job: an App token in GH_CONFIG_DIR, or the person's `gh` token as GH_TOKEN."""

    def __init__(self, who: identity.Identity | None = None) -> None:
        self.who = who
        self.token = ""
        self.expires = 0.0
        self.app = False
        self.gh_dir: Path | None = None

    def start(self, api: Api, job: dict, ws: Workspace | None, say: Callable[[str], None]) -> None:
        kind = str(job.get("kind") or "")
        if kind not in ("implement", "review", "merge"):
            self.token = gh.token()
            api.add_secret(self.token)
            return
        try:
            issued = api.github_token(str(job["run_id"]))
        except ApiError as e:
            reason = e.data.get("reason") if isinstance(e.data, dict) else ""
            if e.status == 409 and reason == "app_read_only":
                self._fallback(api, job, say)
                return
            raise
        self._install(api, issued, ws)

    def _fallback(self, api: Api, job: dict, say: Callable[[str], None]) -> None:
        project = job.get("project") or {}
        pid = int(project.get("id") or 0)
        name = str(project.get("name") or "this project")
        repo = str(project.get("github_repo") or "the repository")
        if pid not in _FALLBACK_WARNED:
            say("Jobs on " + name + " get your own GitHub token, because the server's GitHub App may only read "
                + repo + ". Ask the project's owner to allow it to write.")
            _FALLBACK_WARNED.add(pid)
        self.token = gh.token()
        api.add_secret(self.token)
        self.app = False

    def _install(self, api: Api, issued: dict, ws: Workspace | None) -> None:
        token = str(issued.get("token") or "")
        if token == "":
            raise ApiError(502, "The server did not return a GitHub token.")
        if ws is None:
            raise ApiError(500, "A job token needs a workspace folder.")
        self.gh_dir = ws.gh
        gh.write_hosts(self.gh_dir, token)
        api.add_secret(token)
        self.token = token
        self.expires = _parse_expires(str(issued.get("expires_at") or ""))
        self.app = True

    def env(self, ws: Workspace | None, job: dict) -> dict:
        if self.app and self.gh_dir is not None:
            env = job_env(ws, job, gh_config_dir=str(self.gh_dir))
        else:
            env = job_env(ws, job, gh_token=self.token)
        if self.who is not None:
            env.update(self.who.env())
        return env

    def renew_if_needed(self, api: Api, run_id: str) -> None:
        if not self.app or self.gh_dir is None:
            return
        if self.expires - time.time() >= TOKEN_RENEW_SECONDS:
            return
        try:
            issued = api.github_token(run_id)
        except ApiError as e:
            if e.status == 429:
                return
            raise
        self._install(api, issued, Workspace(self.gh_dir.parent))

    def brief_note(self, ws: Workspace) -> str:
        if not self.app or self.gh_dir is None:
            return ""
        folder = str(self.gh_dir)
        return ("\n\n## GitHub token\n\nThis job uses a short-lived token for this repository only, in `"
                + folder + "/hosts.yml`. Set `GH_CONFIG_DIR` to `" + folder + "` (`export GH_CONFIG_DIR="
                + folder + "`) and do not set `GH_TOKEN`. `gh` and `git push` read the file, and trun "
                "rewrites it when the token is close to ending.\n")


def renew_interactive(api: Api, entry: dict) -> None:
    """Renew an interactive job's App token when it has less than 15 minutes left."""
    ws_root = Path(str(entry.get("workspace") or ""))
    if not ws_root.is_dir():
        return
    ws = Workspace(ws_root)
    if not (ws.gh / "hosts.yml").is_file():
        return
    expires = float(entry.get("github_token_expires") or 0)
    if not expires:
        info = read_json(ws.root / "trun.json")
        if isinstance(info, dict):
            expires = float(info.get("github_token_expires") or 0)
    if expires and expires - time.time() >= TOKEN_RENEW_SECONDS:
        return
    token = JobToken()
    token.app = True
    token.gh_dir = ws.gh
    token.expires = expires or 0
    try:
        token.renew_if_needed(api, str(entry.get("run_id") or ""))
    except (ApiError, UpdateRequired):
        return
    if token.expires:
        entry["github_token_expires"] = token.expires
        run_id = str(entry.get("run_id") or "")
        if run_id:
            config.put_run(run_id, {"github_token_expires": token.expires})
        info = read_json(ws.root / "trun.json")
        if isinstance(info, dict):
            info["github_token_expires"] = token.expires
            write_json(ws.root / "trun.json", info)


def write_brief(ws: Workspace, job: dict, downloaded: list[Path]) -> str:
    brief = str(job.get("brief") or "").replace("<clone>", str(ws.repo))
    if downloaded:
        brief += "\n\n## The ticket's files on this machine\n\n" + "\n".join(f"- `{p}`" for p in downloaded) + "\n"
    ws.brief.write_text(brief, encoding="utf-8")
    return brief


def download_files(api: Api, ws: Workspace, job: dict) -> list[Path]:
    out = []
    for f in (job.get("ticket") or {}).get("files") or []:
        try:
            data = api.file_bytes(str(f.get("url") or ""))
        except UpdateRequired:
            raise
        except ApiError:
            continue
        path = ws.files / (str(int(f.get("id") or 0)) + "-" + safe_filename(str(f.get("filename") or "file")))
        path.write_bytes(data)
        out.append(path)
    return out


def _sandbox_for(ws: Workspace, agent: str, cfg: dict | None = None, repo: str = "") -> sandbox.Session:
    from .workspace import safe

    snap = cfg if cfg is not None else config.load()
    mirror = None
    if repo:
        mirror = config.mirrors_dir() / (safe(repo.replace("/", "__")) + ".git")
    return sandbox.Session.for_job(snap, ws.root, agent=agent, mirror=mirror)


def prepare(api: Api, job: dict, ws: Workspace, gh_token: str, log: Callable[[str], None],
            reused: bool = False, env: dict | None = None, agent: str = "",
            sandbox_cfg: dict | None = None, resume: bool = False) -> Prepared:
    """Clone, check out, read the config, check `requires`, require approval of the project's commands, download
    the files, write the brief, run setup and services.up. Raises Released (after releasing the job) when this
    machine cannot do it. resume: keep the clone as the usage-limit run left it."""
    kind = str(job["kind"])
    project = job.get("project") or {}
    repo = str(project.get("github_repo") or "")
    base = str(project.get("base_branch") or "main")
    env = env if env is not None else job_env(ws, job, gh_token)
    arm_job_scrubbing(api, env)
    notes: list[str] = []
    pgids: list[int] = []
    try:
        if resume and ws.repo.is_dir():
            log(f"Continuing the kept workspace of {repo} …")
        else:
            log(f"Updating the kept clone of {repo} …" if reused else f"Cloning {repo} …")
            ws.clone(repo, env)
            if kind == "implement":
                notes.append(ws.checkout_implement(str(job["ticket"]["key"]), base, env))
            elif kind == "review":
                urls = job["ticket"].get("pr_urls") or []
                number = int(str(urls[0]).rstrip("/").rsplit("/", 1)[-1]) if urls else 0
                notes.append(ws.checkout_pull_request(number, env))
            else:
                notes.append(ws.checkout_base(base, env))
    except (GitError, gh.GhError, OSError, subprocess.SubprocessError, ValueError) as e:
        raise _release(api, job, "Could not prepare the clone on this machine: " + str(e)) from None
    start_commit = identity.head_commit(ws.repo, env)
    cfg, note = projconf.read(ws.repo, job.get("config"), base)
    if note:
        notes.append(note)
    config_changed = projconf.changed_from_base(ws.repo, base)
    if config_changed:
        notes.append(CONFIG_CHANGE_NOTE)
    missing = projconf.missing_requirements(cfg["requires"])
    if missing:
        reason = "This machine lacks: " + ", ".join(missing) + "."
        skip_project(int(project.get("id") or 0), reason)
        raise _release(api, job, reason)
    try:
        approve.ensure(api.server, project, cfg, log)
    except approve.NotApproved as e:
        skip_project(int(project.get("id") or 0), str(e) + ". Run `" + approve.hint(project) + "`.")
        raise _release(api, job, str(e)) from None
    downloaded = download_files(api, ws, job)
    write_brief(ws, job, downloaded)
    if kind == "review" and config_changed:
        brief = ws.brief.read_text(encoding="utf-8")
        if not brief.endswith("\n"):
            brief += "\n"
        ws.brief.write_text(brief + "\n" + CONFIG_CHANGE_NOTE + "\n", encoding="utf-8")
    try:
        box = _sandbox_for(ws, agent or str((sandbox_cfg or {}).get("agent") or config.load().get("agent") or ""),
                           sandbox_cfg, repo)
    except sandbox.SandboxError as e:
        raise _release(api, job, str(e)) from None
    for command in cfg["setup"]:
        code, out = run_shell(command, ws.repo, env, ws.log, pgids=pgids, label="setup", box=box)
        if code != 0:
            _cleanup_commands(cfg, ws, env, pgids, box=box)
            raise _release(api, job, _command_failed("setup", command, code, out, box))
    services = cfg.get("services") or {}
    up = services.get("up")
    if up:
        code, out = run_shell(str(up), ws.repo, env, ws.log, pgids=pgids, label="services.up", box=box)
        if code != 0 and reused and services.get("down"):
            # Still up from the last job, and this `up` cannot run twice: restart them.
            run_shell(str(services["down"]), ws.repo, env, ws.log, timeout=CLEANUP_TIMEOUT, pgids=pgids,
                      label="services.down", box=box)
            code, out = run_shell(str(up), ws.repo, env, ws.log, pgids=pgids, label="services.up", box=box)
        if code != 0:
            _cleanup_commands(cfg, ws, env, pgids, box=box)
            raise _release(api, job, _command_failed("services.up", str(up), code, out, box))
    prepared = Prepared(ws, cfg, env, notes, pgids, box)
    prepared.start_commit = start_commit
    return prepared


def _command_failed(kind: str, command: str, code: int, out: str, box: sandbox.Session | None) -> str:
    hint = sandbox.explain_failure(box, out)
    head = f"The setup command `{command}` failed here (exit {code}):\n{out}" if kind == "setup" else \
        f"{kind} `{command}` failed here (exit {code}):\n{out}"
    return f"{hint}\n{head}" if hint else head


def _release(api: Api, job: dict, reason: str) -> Released:
    try:
        api.release(str(job["run_id"]), reason)
    except UpdateRequired:
        raise
    except ApiError:
        pass
    return Released(reason)


def _cleanup_commands(cfg: dict, ws: Workspace, env: dict, pgids: list[int], services_down: bool = True,
                      box: sandbox.Session | None = None) -> None:
    if not ws.repo.is_dir():
        return
    for command in cfg.get("cleanup") or []:
        run_shell(str(command), ws.repo, env, ws.log, timeout=CLEANUP_TIMEOUT, pgids=pgids, label="cleanup", box=box)
    down = (cfg.get("services") or {}).get("down")
    if down and services_down:
        run_shell(str(down), ws.repo, env, ws.log, timeout=CLEANUP_TIMEOUT, pgids=pgids, label="services.down",
                  box=box)


def _cleanup_step(say: Callable[[str], None] | None, name: str, fn: Callable[[], Any]) -> Any:
    """Run one cleanup step. A failure is one log line and does not skip the steps after it."""
    try:
        return fn()
    except Exception as e:  # noqa: BLE001 - cleanup must finish even when one step fails
        line = f"cleanup: {name} failed: {e}"
        if say is not None:
            say(line)
        else:
            print(line)
        return None


def cleanup(ws: Workspace, cfg: dict | None, env: dict | None, pgids: list[int], keep: bool = False,
            by_cwd: bool = True, services_down: bool = True, box: sandbox.Session | None = None,
            say: Callable[[str], None] | None = None) -> list[int]:
    """The config's cleanup and services.down, every process left under the workspace, then the folder."""
    if cfg is not None and env is not None:
        _cleanup_step(say, "commands", lambda: _cleanup_commands(cfg, ws, env, pgids, services_down, box=box))
    stopped = _cleanup_step(say, "processes", lambda: procs.stop_leftovers(ws.root, pgids, by_cwd=by_cwd)) or []
    _cleanup_step(say, "containers", lambda: procs.remove_containers(ws.root))
    _cleanup_step(say, "github token", ws.drop_gh)
    if not keep:
        _cleanup_step(say, "folder", ws.remove)
    return stopped


def close_kept(ws: Workspace) -> None:
    """Stop a kept workspace's services (as the last job that used it configured them) and remove it."""
    cfg, env = ws.last or ({}, {})
    ws.tmp.mkdir(mode=0o700, exist_ok=True)
    box = None
    try:
        box = sandbox.Session.for_job(config.load(), ws.root, agent=str(config.load().get("agent") or ""))
    except sandbox.SandboxError:
        box = None
    cleanup(ws, {"services": cfg.get("services")}, env, [], box=box)


# --- one job under `trun work` ---------------------------------------------------------------------------------

class JobRunner:
    def __init__(self, api: Api, job: dict, settings: Settings, stop: threading.Event,
                 say: Callable[[str], None] = print, pool: Pool | None = None) -> None:
        self.pool = pool  # None: a workspace of its own, removed after the job
        self.repo_name = str((job.get("project") or {}).get("github_repo") or "")
        self.api = api
        self.job = job
        self.settings = settings
        self.stop = stop
        self.say = say
        self.run_id = str(job["run_id"])
        self.key = job_key(job)
        self.kind = str(job["kind"])
        self.adapter = adapters.adapter(settings.agent)
        self.early_failure = ""  # "machine" | "other" | ""
        self.did_work = False
        self.usage_limit: limits.UsageLimit | None = None
        self.kept_for_limit = False
        self.resumed_for_limit = False
        self.program_bin = ""
        self.reported = threading.Event()
        self.lost = threading.Event()
        self.done = threading.Event()
        self.pending: list[str] = []
        self.pending_lock = threading.Lock()
        self.last_output = time.time()
        self.ws: Workspace | None = None
        self.prepared: Prepared | None = None
        self.proc: subprocess.Popen | None = None
        self.outcome = ""
        self.github = JobToken(settings.identity)
        self.update_required: UpdateRequired | None = None

    def log(self, text: str) -> None:
        self.say(f"[{self.key}] {text}")

    def remember_update(self, err: UpdateRequired) -> None:
        if self.update_required is None:
            self.update_required = err

    # --- usage ----------------------------------------------------------------------------------------------

    def usage(self) -> dict | None:
        u = self.adapter.usage_so_far()
        return u if u.get("source") == "measured" else None

    def _save_usage(self) -> None:
        if self.ws is not None and self.ws.root.is_dir():
            try:
                write_json(self.ws.usage, self.adapter.usage_so_far())
            except OSError:
                pass

    # --- the run --------------------------------------------------------------------------------------------

    def run(self) -> str:
        try:
            return self._run()
        except UpdateRequired as e:
            # A job thread never lets "update first" escape: cleanup still runs, the update waits until later.
            self.remember_update(e)
            self._cleanup_if_needed()
            return self.outcome

    def _run(self) -> str:
        self.log(f"{self.kind} job ({self.run_id[:12]}…)")
        reused = False
        try:
            kept = None if self.kind == "merge" else limits.kept_workspace(self.key)
            if kept is not None:
                self.ws = Workspace(kept)
                self.ws.clear_job()
                reused = True
                self.resumed_for_limit = True
                if self.pool is not None:
                    (self.ws.root / MARKER).write_text(str(os.getpid()), encoding="utf-8")
            elif self.kind == "merge" or self.pool is None:
                self.ws = Workspace.create(self.key)
            else:
                self.ws, reused = self.pool.take(self.repo_name)
        except OSError as e:
            self._give_back(f"Could not create the workspace on this machine: {e}")
            return self.outcome
        try:
            self.github.start(self.api, self.job, self.ws, self.log)
            arm_job_scrubbing(self.api, self.github.env(self.ws, self.job))
        except UpdateRequired as e:
            self.remember_update(e)
            self.ws.drop_gh()
            if self.pool is None:
                self.ws.remove()
            self._give_back(str(e))
            return self.outcome
        except (gh.GhError, ApiError) as e:
            self.ws.drop_gh()
            if self.pool is None:
                self.ws.remove()
            self._give_back(str(e))
            return self.outcome
        threads = [threading.Thread(target=self._heartbeats, daemon=True, name=f"beat-{self.key}")]
        if self.kind == "merge":
            config.put_run(self.run_id, self._run_entry(self.ws))
            for t in threads:
                t.start()
            try:
                self._merge()
            except UpdateRequired as e:
                self.remember_update(e)
            finally:
                self.done.set()
                self._join_threads(threads)
                _cleanup_step(self.log, "github token", self.ws.drop_gh)
                _cleanup_step(self.log, "folder", self.ws.remove)
                _cleanup_step(self.log, "runs.json", lambda: config.drop_run(self.run_id))
            return self.outcome
        write_json(self.ws.root / "trun.json", {"run_id": self.run_id, "pid": os.getpid(), "mode": "work",
                                                "server": self.api.server, "key": self.key, "kind": self.kind})
        config.put_run(self.run_id, self._run_entry(self.ws))
        threads.append(threading.Thread(target=self._relay, daemon=True, name=f"relay-{self.key}"))
        for t in threads:
            t.start()
        healthy = False  # a workspace is kept for the next job only when this one got through its setup
        try:
            try:
                self.prepared = prepare(self.api, self.job, self.ws, self.github.token, self.log, reused,
                                        env=self.github.env(self.ws, self.job),
                                        agent=self.settings.agent, sandbox_cfg=self.settings.sandbox or None,
                                        resume=self.resumed_for_limit)
            except Released as e:
                self.outcome = "released: " + str(e).splitlines()[0]
                self.log(self.outcome)
                return self.outcome
            healthy = True
            note = self.github.brief_note(self.ws)
            if note:
                self.ws.brief.write_text(self.ws.brief.read_text(encoding="utf-8") + note, encoding="utf-8")
            for note in self.prepared.notes:
                self.log(note)
            if self.stop.is_set():
                self._give_back("Stopped by the user")
                return self.outcome
            self._run_agent()
            return self.outcome
        except UpdateRequired as e:
            self.remember_update(e)
            if not self.reported.is_set():
                self._give_back("The server needs a newer trun.")
            return self.outcome
        except Exception as e:  # noqa: BLE001 - a trun bug must give the job back, not strand it until the lease ends
            if not self.reported.is_set():
                self._give_back(f"trun failed on this machine: {type(e).__name__}: {self.api.scrub(str(e))[:500]}")
            return self.outcome
        finally:
            self._finish_job(threads, healthy)

    def _finish_job(self, threads: list[threading.Thread], healthy: bool) -> None:
        self.done.set()
        self._join_threads(threads)
        if self.reported.is_set():
            try:
                self.api.final_usage(self.run_id, self.usage())
            except UpdateRequired as e:
                self.remember_update(e)
            except ApiError:
                pass
        cfg = self.prepared.cfg if self.prepared else None
        env = self.prepared.env if self.prepared else None
        box = self.prepared.box if self.prepared else None
        pgids = (self.prepared.pgids if self.prepared else []) + ([self.proc.pid] if self.proc else [])
        stopped: list[int] = []
        keep_limit = False
        try:
            keep_limit = self.kept_for_limit or (
                self.resumed_for_limit and not self.reported.is_set() and self.ws is not None
                and workspace_has_unpushed_work(self.ws.root))
            if keep_limit and self.ws is not None:
                stopped = cleanup(self.ws, cfg, env, pgids, keep=True, services_down=False, box=box, say=self.log)
                limits.remember_kept(self.key, self.ws.root)
                self.log(f"workspace kept: {self.ws.root}")
            elif self.pool is not None and healthy and self._keep_in_pool():
                stopped = cleanup(self.ws, cfg, env, pgids, keep=True, services_down=False, box=box, say=self.log)
                self.ws.last = (cfg or {}, env or {})
                self.pool.give_back(self.repo_name, self.ws)
            elif self.pool is not None and healthy and self.kind == "review":
                self.log("Not keeping this workspace: it ran someone else's pull request.")
                stopped = cleanup(self.ws, cfg, env, pgids, keep=False, box=box, say=self.log)
            elif self.pool is not None:
                stopped = _cleanup_step(self.log, "processes",
                                        lambda: procs.stop_leftovers(self.ws.root, pgids)) or []
                close_kept(self.ws)
            else:
                stopped = cleanup(self.ws, cfg, env, pgids, keep=self.settings.keep, box=box, say=self.log)
        except UpdateRequired as e:
            self.remember_update(e)
            if self.ws is not None:
                stopped = cleanup(self.ws, cfg, env, pgids, keep=False, box=box, say=self.log)
        except Exception as e:  # noqa: BLE001 - one cleanup failure must not skip runs.json
            self.log(f"cleanup: job cleanup failed: {e}")
            if self.ws is not None and not self.settings.keep:
                _cleanup_step(self.log, "folder", self.ws.remove)
        if stopped:
            self.log(f"stopped {len(stopped)} leftover process(es)")
        if not keep_limit:
            limits.forget_kept(self.key)
        _cleanup_step(self.log, "runs.json", lambda: config.drop_run(self.run_id))
        if self.settings.keep and self.ws is not None:
            self.log(f"workspace kept: {self.ws.root}")

    def _cleanup_if_needed(self) -> None:
        """Safety net when UpdateRequired escaped before the job's own finally."""
        if self.run_id not in config.runs() and (self.ws is None or not self.ws.root.exists()):
            return
        self.done.set()
        if self.ws is not None:
            cfg = self.prepared.cfg if self.prepared else None
            env = self.prepared.env if self.prepared else None
            box = self.prepared.box if self.prepared else None
            pgids = (self.prepared.pgids if self.prepared else []) + ([self.proc.pid] if self.proc else [])
            cleanup(self.ws, cfg, env, pgids, keep=self.settings.keep, box=box, say=self.log)
        _cleanup_step(self.log, "runs.json", lambda: config.drop_run(self.run_id))

    def _keep_in_pool(self) -> bool:
        """Implement and draft jobs keep the workspace. A review keeps it only for one's own pull request."""
        if self.kind != "review":
            return True
        try:
            return _own_pull_request(self.job, self.prepared.env if self.prepared else None, self.api)
        except UpdateRequired as e:
            self.remember_update(e)
            return False

    def _join_threads(self, threads: list[threading.Thread]) -> None:
        for thread in threads:
            thread.join(timeout=30)

    def _run_entry(self, ws: Workspace | None) -> dict:
        return {"mode": "work", "pid": os.getpid(), "pid_started": procs.process_started(os.getpid()),
                "server": self.api.server, "key": self.key, "kind": self.kind,
                "workspace": str(ws.root) if ws else "", "project_id": int((self.job.get("project") or {}).get("id") or 0),
                "started_at": time.time(), "lease_expires_at": str(self.job.get("lease_expires_at") or ""),
                "keep": bool(self.settings.keep)}

    def _give_back(self, reason: str, usage_limit: bool = False) -> None:
        try:
            self.api.release(self.run_id, reason, self.usage(), usage_limit=usage_limit)
            self.outcome = "released: " + reason.splitlines()[0]
        except UpdateRequired as e:
            self.remember_update(e)
            self.outcome = "release failed: the server needs a newer trun"
        except ApiError as e:
            self.outcome = "release failed: " + e.message
        self.log(self.outcome)

    # --- the agent ------------------------------------------------------------------------------------------

    def _run_agent(self) -> None:
        assert self.ws is not None and self.prepared is not None
        binary = self.adapter.find_bin(self.settings.agent_bin)
        if binary is None:
            self.early_failure = "machine"
            self._give_back(f"The agent `{self.settings.agent}` is not installed on this machine.")
            return
        self.program_bin = binary
        self.adapter = adapters.runtime_adapter(self.settings.agent, binary)
        brief = self.ws.brief.read_text(encoding="utf-8")
        agent_cfg = {
            "args": self.settings.agent_args,
            "model": self.settings.agent_model,
            "review_model": self.settings.agent_review_model,
        }
        extra = config.agent_extra_args(agent_cfg, self.kind)
        argv = self.adapter.argv(binary, adapters.prompt_for(brief, str(self.ws.brief)), self.settings.agent_flags,
                                 extra)
        env = {**self.prepared.env, **self.adapter.env(), **self.adapter.temp_env(self.ws.tmp)}
        if self.settings.identity is not None:
            env.update(self.settings.identity.env())  # an agent's own pass_env cannot replace it
        arm_job_scrubbing(self.api, env)
        limit = self._max_seconds()
        model = config.model_for_job(agent_cfg, self.kind)
        model_bit = f", model {model}" if model else ""
        self.log(f"starting {self.settings.agent}{model_bit} (quiet limit {int(self.settings.quiet_seconds)} s, "
                 f"time limit {int(limit // 60)} min)")
        with open(self.ws.log, "ab") as fh:
            fh.write(b"\n$ " + " ".join(a if len(a) < 80 else a[:60] + "..." for a in argv).encode() + b"\n")
        wrapped = self.prepared.box.wrap(argv, cwd=self.ws.repo) if self.prepared.box else argv
        self.proc = subprocess.Popen(wrapped, cwd=str(self.ws.repo), env=env, stdin=subprocess.DEVNULL,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, start_new_session=True)
        readers = [threading.Thread(target=self._read, args=(self.proc.stdout, True), daemon=True),
                   threading.Thread(target=self._read, args=(self.proc.stderr, False), daemon=True)]
        for r in readers:
            r.start()
        started = time.time()
        self.last_output = started
        last_flush = started
        reported_at = 0.0
        why = ""
        while True:
            code = self.proc.poll()
            if code is not None:
                break
            now = time.time()
            if self.stop.is_set():
                why = "stopped"
            elif self.lost.is_set():
                why = "lost"
            elif self.reported.is_set():
                reported_at = reported_at or now
                if now - reported_at > REPORT_GRACE_SECONDS:
                    why = "reported"
            elif now - self.last_output > self.settings.quiet_seconds:
                why = "quiet"
            elif now - started > limit:
                why = "max"
            if why:
                self.log({"stopped": "stopping the agent (Ctrl-C)", "lost": "the job is no longer ours; stopping the agent",
                          "quiet": f"no output for {int(self.settings.quiet_seconds)} s; stopping the agent",
                          "max": f"over {int(limit // 60)} minutes; stopping the agent",
                          "reported": "reported, but the agent did not exit; stopping it"}[why])
                procs.kill_group(self.proc.pid)
                break
            if now - last_flush >= self.settings.log_seconds:
                self._flush_log()
                last_flush = now
            time.sleep(0.2)
        code = self.proc.wait()
        # The result totals arrive on the last stdout line. Wait for the readers to finish that line
        # before the job sends its final usage.
        for r in readers:
            r.join(timeout=30)
        self._flush_log()
        self._save_usage()
        self._decide(why, code)

    def _max_seconds(self) -> float:
        own = (self.job.get("ticket") or {}).get("max_minutes")
        minutes = float(own) if isinstance(own, (int, float)) and own > 0 else float(self.settings.max_minutes)
        return minutes * 60

    def _read(self, stream: Any, is_stdout: bool) -> None:
        assert self.ws is not None
        with open(self.ws.log, "ab") as log:
            for raw in iter(stream.readline, b""):
                self.last_output = time.time()
                log.write(raw)
                log.flush()
                line = raw.decode("utf-8", "replace").rstrip("\r\n")
                if is_stdout:
                    try:
                        chat = self.adapter.feed(line)
                    except Exception as e:  # noqa: BLE001 - a parser bug must not stop the job
                        chat = [f"(trun could not read a line of the agent's output: {e})"]
                    if any(_chat_is_work(item) for item in chat):
                        self.did_work = True
                    elif (chat and isinstance(self.adapter, adapters.CustomAdapter)
                          and self.adapter._inner is None):
                        self.did_work = True
                    if self.adapter.limit is not None:
                        self.usage_limit = self.adapter.limit
                        if self.proc is not None and self.proc.poll() is None:
                            procs.kill_group(self.proc.pid)
                    self._save_usage()
                else:
                    chat = [line] if line.strip() else []
                if chat:
                    with self.pending_lock:
                        self.pending.extend(chat)
        stream.close()

    def _flush_log(self) -> None:
        with self.pending_lock:
            lines, self.pending = self.pending, []
        batch: list[str] = []
        size = 0
        for line in lines:
            line = line[:64 * 1024]
            if batch and size + len(line) > LOG_BATCH_BYTES:
                self._send_log(batch)
                batch, size = [], 0
            batch.append(line)
            size += len(line.encode("utf-8")) + 1
        if batch:
            self._send_log(batch)

    def _send_log(self, lines: list[str]) -> None:
        try:
            self.api.log(self.run_id, [self.api.scrub(scrub_host_paths(line)) for line in lines])
        except UpdateRequired as e:
            self.remember_update(e)
        except ApiError as e:
            if e.status in (404, 409) and not self.reported.is_set():
                self.lost.set()

    def _decide(self, why: str, code: int) -> None:
        if self.reported.is_set() or self._reported_directly():
            self.reported.set()
            self.outcome = self.outcome or "reported"
            self.log(self.outcome)
            return
        if self.usage_limit is None and self.adapter.limit is not None:
            self.usage_limit = self.adapter.limit
        if self.usage_limit is not None and why not in ("stopped", "lost"):
            self._give_back_for_limit()
            return
        if why == "lost" or self.lost.is_set():
            self.outcome = "lost: the job is no longer ours"
        elif why == "stopped":
            self._give_back("Stopped by the user")
        elif why == "quiet":
            self._give_back(f"The agent went quiet: no output for {int(self.settings.quiet_seconds)} seconds. "
                            "Continue the existing branch and pull request.")
        elif why == "max":
            note = (f"The agent ran longer than {int(self._max_seconds() // 60)} minutes and was stopped. "
                    "The last lines of its log:\n"
                    + self.api.scrub(scrub_host_paths(tail(self.ws.log) if self.ws else "")))
            try:
                self.api.report_need_help(self.run_id, note[-3900:], self.usage())
                self.outcome = "need help: over the time limit"
            except UpdateRequired as e:
                self.remember_update(e)
                self.outcome = "need-help report failed: the server needs a newer trun"
            except ApiError as e:
                self.outcome = "need-help report failed: " + e.message
            self.log(self.outcome)
        elif code == 0:
            self._give_back("The agent ended without reporting. Continue the existing branch and pull request.")
        else:
            raw = tail(self.ws.log, 15) if self.ws else ""
            last = self.api.scrub(scrub_host_paths(raw))
            hint = sandbox.explain_failure(self.prepared.box if self.prepared else None, raw)
            unsigned = adapters.looks_not_signed_in(raw)
            if unsigned:
                hint_login = adapters.runtime_adapter(self.settings.agent, self.program_bin).sign_in_command()
                if self.settings.agent == "grok" or (self.program_bin and adapters.is_grok_program(self.program_bin)):
                    hint_login = "grok login"
                reason = ("The agent is not signed in. Run `" + hint_login + "`. "
                          "The last lines of its log:\n" + last)
                if not self.did_work:
                    self.early_failure = "machine"
            else:
                reason = f"The agent exited with code {code} without reporting. The last lines of its log:\n{last}"
                if not self.did_work:
                    self.early_failure = "other"
            self._give_back(f"{hint}\n{reason}" if hint else reason)

    def _give_back_for_limit(self) -> None:
        assert self.usage_limit is not None
        on_branch = self._save_work_for_limit()
        limits.record(self.settings.agent, self.usage_limit)
        reason = limits.release_reason(self.settings.agent, self.usage_limit, self.settings.machine, on_branch,
                                       kept=self.kept_for_limit)
        self._give_back(reason, usage_limit=True)

    def _save_work_for_limit(self) -> bool:
        """Commit unfinished implement work and push the ticket branch. Reviews of someone else's pull
        request are never pushed. A draft has no ticket branch: keep the workspace instead.
        Returns True when the work is on the branch (or there was nothing to save)."""
        if self.ws is None or not self.ws.repo.is_dir():
            return False
        if self.kind == "review":
            return False
        if self.kind != "implement":
            self.kept_for_limit = workspace_has_unpushed_work(self.ws.root)
            return not self.kept_for_limit
        from .workspace import git

        env = self.prepared.env if self.prepared else None
        repo = self.ws.repo
        try:
            status = git(["status", "--porcelain"], cwd=repo, env=env, check=False)
            if (status.stdout or "").strip():
                git(["add", "-A"], cwd=repo, env=env)
                git(["commit", "--quiet", "-m", self.key + ": unfinished (usage limit)"], cwd=repo, env=env)
            branch = git(["rev-parse", "--abbrev-ref", "HEAD"], cwd=repo, env=env).stdout.strip() or self.key
            git(["push", "--quiet", "-u", "origin", "HEAD:refs/heads/" + branch], cwd=repo, env=env)
            return True
        except (GitError, OSError, subprocess.SubprocessError):
            self.kept_for_limit = True
            self.log("Could not put the unfinished work on the branch; keeping the workspace.")
            return False

    def _reported_directly(self) -> bool:
        return self.ws is not None and (self.ws.root / "reported.json").is_file()

    # --- heartbeats and the relay ---------------------------------------------------------------------------

    def _heartbeats(self) -> None:
        while not self.done.wait(self.settings.heartbeat_seconds):
            if self.reported.is_set():
                return
            try:
                self.github.renew_if_needed(self.api, self.run_id)
                self.api.heartbeat(self.run_id, self.usage())
            except UpdateRequired as e:
                # The parent updates after this job; keep beating if the server still accepts it.
                self.remember_update(e)
                continue
            except ApiError as e:
                if e.status in (404, 409):
                    if not self.reported.is_set():
                        self.lost.set()
                    return

    def _relay(self) -> None:
        assert self.ws is not None
        while not self.done.is_set():
            try:
                requests = sorted(self.ws.relay.glob("req-*.json"))
            except OSError:
                requests = []
            for path in requests:
                request = read_json(path)
                try:
                    path.unlink()
                except OSError:
                    continue
                if isinstance(request, dict):
                    reply = self.handle(request)
                    write_json(self.ws.relay / ("resp-" + str(request.get("id") or "x") + ".json"), reply)
            self.done.wait(0.1)

    def handle(self, request: dict) -> dict:
        """One relayed call from `trun …` inside this job: checked, sent with this process's client, answered."""
        op = str(request.get("op") or "")
        args = list(request.get("args") or [])
        kwargs = dict(request.get("kwargs") or {})
        if op in RELAY_JOB_OPS:
            if not args or str(args[0]) != self.run_id:
                return {"ok": False, "status": 403, "message": "That is not this job's run."}
            if op == "heartbeat":
                return {"ok": True, "result": {"run_id": self.run_id, "notice": "trun keeps the lease of this job."}}
            measured = self.usage()
            if measured is not None:
                kwargs["usage"] = measured  # measured beats self-reported
        elif op not in RELAY_OTHER_OPS:
            return {"ok": False, "status": 400, "message": f"trun does not relay {op}."}
        try:
            result = getattr(self.api, op)(*args, **kwargs)
        except UpdateRequired as e:
            self.remember_update(e)
            return {"ok": False, "status": 426, "message": "trun is updating after this job"}
        except ApiError as e:
            if op in ENDING_OPS and e.status == 409:
                self.reported.set()
            return {"ok": False, "status": e.status, "message": e.message, "data": e.data}
        except (TypeError, ValueError) as e:
            return {"ok": False, "status": 400, "message": str(e)}
        if op == "report_done":
            self._warn_other_authors()
        if op in ENDING_OPS:
            self.reported.set()
            self.outcome = ("released by the agent" if op == "release" else
                            "reported " + op.replace("report_", "").replace("_", "-"))
        return {"ok": True, "result": result}

    def _warn_other_authors(self) -> None:
        if self.ws is None or self.prepared is None:
            return
        warning = identity.other_authors_warning(self.ws.repo, self.key, self.prepared.start_commit,
                                                 self.settings.identity)
        if warning:
            self.log(warning)

    # --- merge jobs: no agent -------------------------------------------------------------------------------

    def _merge(self) -> None:
        env = self.github.env(self.ws, self.job)
        method = str(self.job.get("merge_method") or "merge")
        pulls = self.job.get("pull_requests") or [{"pr_url": self.job.get("pr_url"), "head_sha": self.job.get("head_sha")}]
        for pull in pulls:
            url, sha = str(pull.get("pr_url") or ""), str(pull.get("head_sha") or "")
            self.log(f"gh pr merge {url} --{method} --match-head-commit {sha[:12]}")
            try:
                done = gh.run(["pr", "merge", url, "--" + method, "--match-head-commit", sha], env=env, timeout=300)
                code, output = done.returncode, (done.stderr or done.stdout).strip()
            except (gh.GhError, OSError, subprocess.SubprocessError) as e:
                code, output = 1, str(e)
            if code != 0:
                error = self.api.scrub(output)[-1500:] or f"gh pr merge exited with {code}"
                self._report_merge(False, error)
                return
        for attempt in range(3):
            try:
                result = self.api.report_merge(self.run_id, True)
                self.outcome = "merged" if result.get("status") == "done" else "merge reported"
                self.log(self.outcome)
                return
            except UpdateRequired as e:
                self.remember_update(e)
                self.outcome = "merge report failed: the server needs a newer trun"
                self.log(self.outcome)
                return
            except ApiError as e:
                if e.status != 400 or attempt == 2:
                    if e.status == 400:
                        self._report_merge(False, "gh merged it, but GitHub does not show it merged yet: " + e.message)
                    else:
                        self.outcome = "merge report failed: " + e.message
                        self.log(self.outcome)
                    return
                time.sleep(3)

    def _report_merge(self, merged: bool, error: str) -> None:
        try:
            result = self.api.report_merge(self.run_id, merged, error)
            self.outcome = "merge failed (" + str(result.get("status")) + "): " + error.splitlines()[0][:200]
        except UpdateRequired as e:
            self.remember_update(e)
            self.outcome = "merge report failed: the server needs a newer trun"
        except ApiError as e:
            self.outcome = "merge report failed: " + e.message
        self.log(self.outcome)


def _own_pull_request(job: dict, env: dict | None, api: Api) -> bool:
    """True when the signed-in GitHub login is the author of the pull request this review job checked out."""
    urls = (job.get("ticket") or {}).get("pr_urls") or []
    if not urls:
        return False
    # The job may run as a GitHub App token, which is not the person. The ticket-runner session is.
    me = _session_login(api).strip().lower()
    author = _pull_request_author(str(urls[0]), env).strip().lower()
    return bool(me) and bool(author) and me == author


def _session_login(api: Api) -> str:
    try:
        data = api.session()
    except (ApiError, OSError):
        return ""
    user = data.get("user") if isinstance(data, dict) else None
    return str(user.get("login") or "") if isinstance(user, dict) else ""


def _pull_request_author(url: str, env: dict | None) -> str:
    try:
        done = gh.run(["pr", "view", url, "--json", "author"], env=env, timeout=60)
    except (gh.GhError, OSError, subprocess.SubprocessError):
        return ""
    if done.returncode != 0:
        return ""
    try:
        data = json.loads(done.stdout or "{}")
    except ValueError:
        return ""
    author = data.get("author") if isinstance(data, dict) else None
    return str(author.get("login") or "") if isinstance(author, dict) else ""


def terminate(proc: subprocess.Popen | None) -> None:
    if proc is not None and proc.poll() is None:
        try:
            os.killpg(proc.pid, signal.SIGTERM)
        except (ProcessLookupError, PermissionError):
            pass


def lease_ended(entry: dict, now: float | None = None) -> bool:
    """True when the stored lease time is in the past. Unreadable or missing: False (leave it)."""
    from datetime import datetime, timezone

    stamp = str(entry.get("lease_expires_at") or "").strip()
    if not stamp:
        return False
    try:
        parsed = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    except ValueError:
        return False
    if parsed.tzinfo is None:
        parsed = parsed.replace(tzinfo=timezone.utc)
    return parsed.timestamp() <= (time.time() if now is None else now)


def run_process_gone(entry: dict) -> bool | None:
    """True when this run's process is gone, False when it is still that process, None when unsure."""
    if str(entry.get("mode") or "") == "interactive":
        return True if lease_ended(entry) else False
    pid = int(entry.get("pid") or 0)
    same = procs.same_process(pid, str(entry.get("pid_started") or ""))
    if same is True:
        return False
    if same is False:
        return True
    return None


def _inside_work_dir(path: Path) -> bool:
    try:
        resolved = path.resolve()
        base = config.work_dir().resolve()
        resolved.relative_to(base)
    except (OSError, ValueError):
        return False
    return resolved != base


def workspace_has_unpushed_work(root: Path) -> bool:
    """True when the clone has uncommitted changes or commits that are not on a remote."""
    from .workspace import git

    repo = root / "repo"
    if not repo.is_dir():
        return False
    status = git(["status", "--porcelain"], cwd=repo, check=False)
    if status.returncode != 0:
        return True  # unsure: keep it
    if (status.stdout or "").strip():
        return True
    upstream = git(["rev-parse", "--abbrev-ref", "@{upstream}"], cwd=repo, check=False)
    if upstream.returncode == 0:
        ahead = git(["rev-list", "--count", "@{upstream}..HEAD"], cwd=repo, check=False)
        if ahead.returncode != 0:
            return True
        return (ahead.stdout or "").strip() not in ("", "0")
    ahead = git(["rev-list", "--count", "HEAD", "--not", "--remotes"], cwd=repo, check=False)
    if ahead.returncode != 0:
        return True
    return (ahead.stdout or "").strip() not in ("", "0")


def clear_dead_runs(say: Callable[[str], None] = print) -> list[str]:
    """Remove leftovers of runs whose process is gone and whose lease has ended. Returns the keys removed."""
    removed: list[str] = []
    kept: list[str] = []
    try:
        runs = config.runs()
    except OSError:
        return []
    for run_id, entry in list(runs.items()):
        if entry.get("keep"):
            continue
        gone = run_process_gone(entry)
        if gone is not True:
            continue
        if not lease_ended(entry):
            continue
        key = str(entry.get("key") or run_id)
        raw = str(entry.get("workspace") or "")
        root = Path(raw) if raw else None
        if root is not None and raw and not _inside_work_dir(root):
            say(f"Left leftover workspace outside trun's work folder: {root}")
            continue
        if root is not None and root.is_dir() and workspace_has_unpushed_work(root):
            kept.append(str(root))
            continue
        if root is not None and root.is_dir():
            ws = Workspace(root)
            _cleanup_step(say, "processes", lambda ws=ws: procs.stop_leftovers(ws.root))
            _cleanup_step(say, "containers", lambda ws=ws: procs.remove_containers(ws.root))
            _cleanup_step(say, "folder", ws.remove)
        _cleanup_step(say, "runs.json", lambda run_id=run_id: config.drop_run(run_id))
        removed.append(key)
    if removed:
        say("Removed leftover runs: " + ", ".join(removed) + ".")
    for path in kept:
        say(f"Kept leftover workspace with unpushed work: {path}")
    return removed
