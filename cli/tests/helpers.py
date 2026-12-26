"""Test pieces: a bare git repository as "GitHub", a fake `gh`, fake agents, and a `trun` shim on PATH."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
import textwrap
from pathlib import Path

import yaml

CLI_DIR = Path(__file__).resolve().parents[1]
GH_TOKEN = "gho_SENTINELtoken0123456789abcdefSECRET"
APP_TOKEN = "ghs_APPTOKENsentinel0123456789abcdefSECRET"
YML = """version: 1
requires: [git]
setup: ["echo setup-ran > ../setup.txt"]
test: npm test
cleanup: ["echo cleanup-ran > ../cleanup.txt"]
review:
  merge_method: squash
"""


def approve_yml(server: str, project_id: int, yml: str = YML, name: str = "Shop") -> None:
    """Record approval of this ticket-runner.yml's commands, as `trun approve --yes` would."""
    from trun_cli import approve, projconf

    approve.record(server, project_id, projconf.normalise(yaml.safe_load(yml) or {}), name)


def git(*args: str, cwd: Path | None = None) -> str:
    env = {**os.environ, "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@example.com",
           "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@example.com"}
    done = subprocess.run(["git", *args], cwd=str(cwd) if cwd else None, capture_output=True, text=True, env=env)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def bare_repo(root: Path, repo: str = "acme/shop", yml: str = YML) -> Path:
    """root/<owner>/<name>.git with a main branch holding ticket-runner.yml and AGENTS.md."""
    owner, name = repo.split("/")
    bare = root / owner / (name + ".git")
    bare.parent.mkdir(parents=True, exist_ok=True)
    git("init", "--quiet", "--bare", "--initial-branch=main", str(bare))
    seed = root / ("seed-" + name)
    git("init", "--quiet", "--initial-branch=main", str(seed))
    (seed / "ticket-runner.yml").write_text(yml)
    (seed / "AGENTS.md").write_text("# Shop\n")
    (seed / "cart.txt").write_text("cart\n")
    git("add", "-A", cwd=seed)
    git("commit", "--quiet", "-m", "seed", cwd=seed)
    git("push", "--quiet", str(bare), "main", cwd=seed)
    return bare


def executable(path: Path, text: str) -> Path:
    path.write_text(text)
    path.chmod(path.stat().st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return path


def fake_gh(bin_dir: Path, log: Path, pr_url: str = "https://github.com/acme/shop/pull/5") -> Path:
    """A `gh` that records its calls (argv, cwd, whether GH_TOKEN was set) and fakes what trun and agents use."""
    return executable(bin_dir / "gh", textwrap.dedent(f"""\
        #!{sys.executable}
        import json, os, subprocess, sys
        args = sys.argv[1:]
        cfg = os.environ.get("GH_CONFIG_DIR") or ""
        hosts = ""
        if cfg:
            try:
                hosts = open(os.path.join(cfg, "hosts.yml"), encoding="utf-8").read()
            except OSError:
                hosts = ""
        line = json.dumps({{"args": args, "cwd": os.getcwd(), "gh_token": os.environ.get("GH_TOKEN") == {GH_TOKEN!r},
                            "gh_config_dir": cfg, "hosts": hosts}}) + "\\n"
        written = False
        for candidate in ({str(log)!r}, os.path.join(os.environ.get("TRUN_WORKSPACE") or "", "gh.log")):
            if not candidate:
                continue
            try:
                with open(candidate, "a") as fh:
                    fh.write(line)
                written = True
                break
            except OSError:
                continue
        if not written:
            pass
        if args[:2] == ["auth", "token"]:
            print({GH_TOKEN!r}); sys.exit(0)
        if args[:2] in (["auth", "status"], ["auth", "setup-git"]):
            print("Logged in to github.com account tester"); sys.exit(0)
        if args[:2] == ["api", "user"]:
            print("tester"); sys.exit(0)
        if args[:2] == ["pr", "list"]:
            sys.exit(0)
        if args[:2] == ["pr", "view"]:
            author = os.environ.get("FAKE_GH_PR_AUTHOR", "someone")
            print(json.dumps({{"author": {{"login": author}}}})); sys.exit(0)
        if args[:2] == ["pr", "create"]:
            # GitHub keeps the head of pull request 5 at refs/pull/5/head.
            subprocess.run(["git", "push", "--quiet", "origin", "HEAD:refs/pull/5/head"], check=True)
            print({pr_url!r}); sys.exit(0)
        if args[:2] in (["pr", "review"], ["pr", "edit"], ["pr", "merge"]):
            sys.exit(int(os.environ.get("FAKE_GH_MERGE_EXIT", "0")) if args[1] == "merge" else 0)
        print("fake gh: unsupported " + " ".join(args), file=sys.stderr); sys.exit(1)
        """))


def trun_shim(bin_dir: Path) -> Path:
    return executable(bin_dir / "trun", textwrap.dedent(f"""\
        #!{sys.executable}
        import sys
        sys.path.insert(0, {str(CLI_DIR)!r})
        from trun_cli.main import main
        main()
        """))


def stream(*events: dict) -> str:
    return "\n".join(json.dumps(e) for e in events)


def fake_agent(bin_dir: Path, name: str, body: str) -> Path:
    """A fake agent CLI: a Python script with `prompt` (claude's -p value, else the last argument) and `emit(event)`."""
    return executable(bin_dir / name, f"#!{sys.executable}\n" + textwrap.dedent("""\
        import json, os, subprocess, sys, time
        args = sys.argv[1:]
        if args == ["--version"]:
            print("fake-agent 0")
            sys.exit(0)
        if args[:2] == ["auth", "status"] or args[:1] == ["status"] or args[:2] == ["login", "status"]:
            print("Logged in")
            sys.exit(0)
        if args[:2] == ["mcp", "list"] or args[:3] == ["mcp", "list", "--json"]:
            print("[]" if "--json" in args else "No MCP servers configured.")
            sys.exit(0)
        if args[:2] == ["mcp", "list-tools"]:
            print("Failed to list tools", file=sys.stderr)
            sys.exit(1)
        prompt = sys.argv[sys.argv.index("-p") + 1] if "-p" in sys.argv[1:-1] else sys.argv[-1]
        def emit(event):
            print(json.dumps(event) if not isinstance(event, str) else event, flush=True)
        def usage(i, o, mid):
            return {"type": "assistant", "message": {"id": mid, "model": "claude-test", "content": [{"type": "text", "text": "step " + mid}],
                    "usage": {"input_tokens": i, "output_tokens": o, "cache_read_input_tokens": 0, "cache_creation_input_tokens": 0}}}
        def sh(*args):
            done = subprocess.run(list(args), capture_output=True, text=True)
            if done.returncode != 0:
                print("FAILED " + " ".join(args) + ": " + done.stdout + done.stderr, file=sys.stderr, flush=True)
                sys.exit(3)
            return done.stdout.strip()
        """) + textwrap.dedent(body))
