"""scripts/release_version.py: the versions a merge to main releases, on a small repository."""

from __future__ import annotations

import importlib.util
import subprocess
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "release_version.py"
spec = importlib.util.spec_from_file_location("release_version", SCRIPT)
release = importlib.util.module_from_spec(spec)
spec.loader.exec_module(release)


@pytest.fixture
def repo(tmp_path):
    def git(*args):
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false", *args],
                       cwd=tmp_path, check=True, capture_output=True)

    def change(*files, text=None):
        for f in files:
            path = tmp_path / f
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text if text is not None else (path.read_text() if path.exists() else "") + "x\n")
        git("add", "-A")
        git("commit", "-qm", "change")

    def merge(*commits):
        """A pull request with one commit per entry, merged with a merge commit."""
        git("checkout", "-qb", "pr")
        for files in commits:
            change(*files)
        git("checkout", "-q", "main")
        git("merge", "-q", "--no-ff", "-m", "Merge pull request", "pr")
        git("branch", "-qD", "pr")

    git("init", "-q", "--initial-branch=main")
    change("backend/pyproject.toml", text='[project]\nversion = "0.1.7"\n')
    change("cli/pyproject.toml", text='[project]\nversion = "0.1.5"\n')
    change("backend/pyproject.toml", text='[project]\nversion = "0.1.8"\n')
    return tmp_path, change, merge


def versions(root):
    return release.release_version(root, "app"), release.release_version(root, "cli")


def test_each_merge_adds_one_to_what_it_touched(repo):
    root, change, merge = repo
    assert versions(root) == ("0.1.8", "0.1.5")
    merge(["backend/a.py"], ["backend/b.py"], ["frontend/c.ts"])  # three commits, one release
    assert versions(root) == ("0.1.9", "0.1.5")
    merge(["cli/a.py"])  # the image carries the CLI, so both change
    assert versions(root) == ("0.1.10", "0.1.6")
    merge(["README.md"])  # builds no image
    assert versions(root) == ("0.1.10", "0.1.6")
    change("backend/a.py")  # a squash merge is one commit on main
    assert versions(root) == ("0.1.11", "0.1.6")


def test_a_version_changed_by_hand_is_released_as_it_is(repo):
    root, change, merge = repo
    merge(["backend/a.py", "cli/a.py"])
    change("cli/pyproject.toml", text='[project]\nversion = "1.0.0"\n')
    assert release.release_version(root, "cli") == "1.0.0"
    merge(["cli/a.py"])
    assert release.release_version(root, "cli") == "1.0.1"


def test_a_shallow_clone_is_refused(repo, tmp_path_factory):
    root, _change, _merge = repo
    shallow = tmp_path_factory.mktemp("shallow") / "clone"
    subprocess.run(["git", "clone", "-q", "--depth=1", "file://" + str(root), str(shallow)], check=True)
    with pytest.raises(RuntimeError, match="fetch-depth"):
        release.release_version(shallow, "app")


def test_a_lower_or_reused_version_is_refused(repo):
    root, change, merge = repo

    def problem(part):
        return release.problem(root, part, release.release_version(root, part))

    def tag(name):
        subprocess.run(["git", "tag", name], cwd=root, check=True)

    merge(["backend/a.py"])
    assert problem("app") == ""  # nothing released yet
    tag("v0.1.9")
    tag("cli-v0.1.5")
    assert problem("app") == ""  # the same commit built again
    merge(["README.md"])
    assert problem("app") == ""  # 0.1.9 again, with nothing of the image changed
    merge(["backend/b.py"])
    assert problem("app") == "" and problem("cli") == ""  # 0.1.10; the CLI is still the released 0.1.5
    tag("v0.1.10")
    change("backend/pyproject.toml", text='[project]\nversion = "0.1.2"\n')
    assert "lower than the latest release, v0.1.10" in problem("app")  # as numbers: 10 is more than 9
    change("backend/pyproject.toml", text='[project]\nversion = "0.1.10"\n')
    assert "already released with other content" in problem("app")
    change("backend/pyproject.toml", text='[project]\nversion = "0.2.0"\n')
    assert problem("app") == ""


def _serve_release(files):
    """A local stand-in for GitHub release downloads. files maps URL path to bytes, or None for 404."""
    from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
    import threading

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):
            body = files.get(self.path)
            if body is None:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):  # noqa: A003
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


def test_image_write_stages_the_published_cli_wheel(repo, monkeypatch, tmp_path):
    """The Image workflow already runs --write; that is when the published wheel is taken for the Docker build."""
    import hashlib
    import os

    root, change, merge = repo
    change(".github/workflows/cli-release.yml", text="name: CLI release\n")
    merge(["cli/a.py"])
    version = release.release_version(root, "cli")
    wheel = b"published-wheel-bytes"
    digest = hashlib.sha256(wheel).hexdigest()
    wheel_name = f"trun-{version}-py3-none-any.whl"
    files = {
        f"/cli-v{version}/SHA256SUMS": f"{digest}  {wheel_name}\n".encode(),
        f"/cli-v{version}/{wheel_name}": wheel,
    }
    server = _serve_release(files)
    try:
        monkeypatch.setenv("GITHUB_WORKFLOW", "Image")
        monkeypatch.setenv("CLI_RELEASE_DOWNLOAD_BASE", f"http://127.0.0.1:{server.server_address[1]}")
        monkeypatch.setenv("CLI_RELEASE_WAIT_SECONDS", "2")
        monkeypatch.setenv("CLI_RELEASE_POLL_SECONDS", "0.1")
        release.stage_published_cli_wheel(root, version)
        staged = root / "cli" / "published" / wheel_name
        assert staged.read_bytes() == wheel
        assert (root / "cli" / "published" / "SHA256SUMS").is_file()
        assert (root / "cli" / "published" / ".required").is_file()
        assert hashlib.sha256(staged.read_bytes()).hexdigest() == digest
    finally:
        server.shutdown()
        server.server_close()
        published = root / "cli" / "published"
        if published.exists():
            for path in published.iterdir():
                path.unlink()
            published.rmdir()
    # --write outside the Image workflow must not talk to GitHub or leave a staged wheel.
    # release_version.py finds the repo from its own path, so run a copy inside this temporary repo.
    monkeypatch.delenv("GITHUB_WORKFLOW", raising=False)
    env = os.environ.copy()
    env.pop("GITHUB_WORKFLOW", None)
    script = root / "scripts" / "release_version.py"
    script.parent.mkdir(parents=True, exist_ok=True)
    script.write_text(SCRIPT.read_text(encoding="utf-8"), encoding="utf-8")
    done = subprocess.run(
        ["python3", str(script), "--write"], cwd=root, check=True, capture_output=True, text=True, env=env,
    )
    assert "cli=" in done.stdout
    assert not (root / "cli" / "published").exists()


def test_image_write_refuses_a_wheel_that_does_not_match_sha256sums(repo, monkeypatch):
    root, change, merge = repo
    change(".github/workflows/cli-release.yml", text="name: CLI release\n")
    merge(["cli/a.py"])
    version = release.release_version(root, "cli")
    wheel_name = f"trun-{version}-py3-none-any.whl"
    files = {
        f"/cli-v{version}/SHA256SUMS": f"{'0' * 64}  {wheel_name}\n".encode(),
        f"/cli-v{version}/{wheel_name}": b"published-wheel-bytes",
    }
    server = _serve_release(files)
    try:
        monkeypatch.setenv("GITHUB_WORKFLOW", "Image")
        monkeypatch.setenv("CLI_RELEASE_DOWNLOAD_BASE", f"http://127.0.0.1:{server.server_address[1]}")
        monkeypatch.setenv("CLI_RELEASE_WAIT_SECONDS", "2")
        with pytest.raises(SystemExit, match="does not match"):
            release.stage_published_cli_wheel(root, version)
        assert not (root / "cli" / "published" / wheel_name).exists()
    finally:
        server.shutdown()
        server.server_close()


def test_image_write_waits_until_the_cli_release_exists(repo, monkeypatch):
    import hashlib
    import threading
    import time

    root, change, merge = repo
    change(".github/workflows/cli-release.yml", text="name: CLI release\n")
    merge(["cli/a.py"])
    version = release.release_version(root, "cli")
    wheel = b"later-wheel"
    digest = hashlib.sha256(wheel).hexdigest()
    wheel_name = f"trun-{version}-py3-none-any.whl"
    files: dict[str, bytes | None] = {
        f"/cli-v{version}/SHA256SUMS": None,
        f"/cli-v{version}/{wheel_name}": None,
    }
    server = _serve_release(files)

    def publish():
        time.sleep(0.4)
        files[f"/cli-v{version}/SHA256SUMS"] = f"{digest}  {wheel_name}\n".encode()
        files[f"/cli-v{version}/{wheel_name}"] = wheel

    threading.Thread(target=publish, daemon=True).start()
    try:
        monkeypatch.setenv("GITHUB_WORKFLOW", "Image")
        monkeypatch.setenv("CLI_RELEASE_DOWNLOAD_BASE", f"http://127.0.0.1:{server.server_address[1]}")
        monkeypatch.setenv("CLI_RELEASE_WAIT_SECONDS", "5")
        monkeypatch.setenv("CLI_RELEASE_POLL_SECONDS", "0.1")
        release.stage_published_cli_wheel(root, version)
        assert (root / "cli" / "published" / wheel_name).read_bytes() == wheel
    finally:
        server.shutdown()
        server.server_close()


def test_image_write_times_out_when_the_cli_release_never_appears(repo, monkeypatch):
    root, change, merge = repo
    change(".github/workflows/cli-release.yml", text="name: CLI release\n")
    merge(["cli/a.py"])
    version = release.release_version(root, "cli")
    files: dict[str, bytes | None] = {}
    server = _serve_release(files)
    try:
        monkeypatch.setenv("GITHUB_WORKFLOW", "Image")
        monkeypatch.setenv("CLI_RELEASE_DOWNLOAD_BASE", f"http://127.0.0.1:{server.server_address[1]}")
        monkeypatch.setenv("CLI_RELEASE_WAIT_SECONDS", "0.4")
        monkeypatch.setenv("CLI_RELEASE_POLL_SECONDS", "0.1")
        with pytest.raises(SystemExit, match="cli-v"):
            release.stage_published_cli_wheel(root, version)
    finally:
        server.shutdown()
        server.server_close()


def test_stage_flag_downloads_the_published_wheel_without_the_workflow_name(repo, monkeypatch):
    import hashlib

    root, change, merge = repo
    change(".github/workflows/cli-release.yml", text="name: CLI release\n")
    merge(["cli/a.py"])
    version = release.release_version(root, "cli")
    wheel = b"flag-wheel"
    digest = hashlib.sha256(wheel).hexdigest()
    wheel_name = f"trun-{version}-py3-none-any.whl"
    files = {
        f"/cli-v{version}/SHA256SUMS": f"{digest}  {wheel_name}\n".encode(),
        f"/cli-v{version}/{wheel_name}": wheel,
    }
    server = _serve_release(files)
    try:
        monkeypatch.delenv("GITHUB_WORKFLOW", raising=False)
        monkeypatch.setenv("STAGE_PUBLISHED_CLI_WHEEL", "1")
        monkeypatch.setenv("CLI_RELEASE_DOWNLOAD_BASE", f"http://127.0.0.1:{server.server_address[1]}")
        monkeypatch.setenv("CLI_RELEASE_WAIT_SECONDS", "2")
        release.stage_published_cli_wheel(root, version)
        assert (root / "cli" / "published" / wheel_name).read_bytes() == wheel
    finally:
        server.shutdown()
        server.server_close()


def test_a_fork_without_cli_release_workflow_does_not_wait_for_github(repo, monkeypatch):
    root, _change, merge = repo
    merge(["cli/a.py"])
    version = release.release_version(root, "cli")
    monkeypatch.setenv("GITHUB_WORKFLOW", "Image")
    monkeypatch.setenv("CLI_RELEASE_DOWNLOAD_BASE", "http://127.0.0.1:1")
    monkeypatch.setenv("CLI_RELEASE_WAIT_SECONDS", "0.2")
    release.stage_published_cli_wheel(root, version)
    assert not (root / "cli" / "published").exists()
