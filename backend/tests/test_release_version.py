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
