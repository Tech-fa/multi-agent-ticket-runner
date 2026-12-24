"""The wheel the image serves and the wheel the GitHub release publishes must be the same bytes."""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

CLI = Path(__file__).resolve().parents[1]
REPO = CLI.parent


def _sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _copy_cli(dest: Path, *, image_style: bool) -> Path:
    ignore = ["dist", "build", "*.egg-info", "__pycache__", ".pytest_cache", ".venv"]
    if image_style:
        # deploy/Dockerfile copies cli/, and .dockerignore drops tests and README.md.
        ignore += ["tests", "README.md"]
    shutil.copytree(CLI, dest, ignore=shutil.ignore_patterns(*ignore))
    return dest


def _wheel(src: Path, dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    env = os.environ.copy()
    env.pop("SOURCE_DATE_EPOCH", None)
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-cache-dir", "--wheel-dir", str(dest), str(src)],
        check=True, capture_output=True, text=True, env=env,
    )
    wheels = list(dest.glob("trun-*-py3-none-any.whl"))
    assert len(wheels) == 1, wheels
    return wheels[0]


def test_image_and_release_wheel_builds_have_the_same_sha256(tmp_path):
    """Same command as deploy/Dockerfile and .github/workflows/cli-release.yml, two seconds apart."""
    release_src = _copy_cli(tmp_path / "release-cli", image_style=False)
    image_src = _copy_cli(tmp_path / "image-cli", image_style=True)
    release_wheel = _wheel(release_src, tmp_path / "release-dist")
    time.sleep(2)
    image_wheel = _wheel(image_src, tmp_path / "image-dist")
    assert _sha256(release_wheel) == _sha256(image_wheel)
    assert release_wheel.name == image_wheel.name


def test_release_version_write_stamps_the_commit_time_for_the_wheel(tmp_path):
    cli_pyproject = CLI / "pyproject.toml"
    backend_pyproject = REPO / "backend" / "pyproject.toml"
    epoch_file = CLI / "SOURCE_DATE_EPOCH"
    saved = {
        cli_pyproject: cli_pyproject.read_text(encoding="utf-8"),
        backend_pyproject: backend_pyproject.read_text(encoding="utf-8"),
        epoch_file: epoch_file.read_text(encoding="utf-8") if epoch_file.exists() else None,
    }
    try:
        stamped = subprocess.run(
            [sys.executable, str(REPO / "scripts" / "release_version.py"), "--write"],
            cwd=REPO, check=True, capture_output=True, text=True,
        )
        assert "cli=" in stamped.stdout
        assert epoch_file.is_file()
        epoch = epoch_file.read_text(encoding="utf-8").strip()
        commit = subprocess.run(
            ["git", "log", "-1", "--format=%ct"], cwd=REPO, check=True, capture_output=True, text=True,
        ).stdout.strip()
        assert epoch == commit
    finally:
        for path, text in saved.items():
            if text is None:
                if path.exists():
                    path.unlink()
            else:
                path.write_text(text, encoding="utf-8")
