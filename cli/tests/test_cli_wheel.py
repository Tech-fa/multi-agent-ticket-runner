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
    ignore = ["dist", "build", "*.egg-info", "__pycache__", ".pytest_cache", ".venv", "published"]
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


def test_the_image_serves_the_staged_release_wheel_when_it_is_present(tmp_path):
    """Official images copy cli/published from the GitHub release instead of building a second wheel."""
    release_src = _copy_cli(tmp_path / "release-cli", image_style=False)
    release_wheel = _wheel(release_src, tmp_path / "release-dist")
    published = tmp_path / "published"
    published.mkdir()
    staged = published / release_wheel.name
    staged.write_bytes(release_wheel.read_bytes())
    (published / "SHA256SUMS").write_text(f"{_sha256(release_wheel)}  {release_wheel.name}\n", encoding="utf-8")
    image_cli = tmp_path / "image-cli"
    _copy_cli(image_cli, image_style=True)
    image_published = image_cli / "published"
    image_published.mkdir()
    (image_published / release_wheel.name).write_bytes(staged.read_bytes())
    (image_published / "SHA256SUMS").write_text((published / "SHA256SUMS").read_text(encoding="utf-8"), encoding="utf-8")
    image_dist = tmp_path / "image-dist"
    subprocess.run(
        [sys.executable, str(REPO / "scripts" / "install_cli_wheel.py"), str(image_cli), str(image_dist)],
        check=True, capture_output=True, text=True,
    )
    image_wheel = image_dist / staged.name
    assert _sha256(image_wheel) == _sha256(release_wheel)
    checked = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "check_cli_wheel.py"), str(image_wheel), str(published / "SHA256SUMS")],
        check=True, capture_output=True, text=True,
    )
    assert "matches the published release" in checked.stdout


def test_official_image_refuses_to_build_a_second_wheel_when_none_is_staged(tmp_path):
    image_cli = tmp_path / "image-cli"
    _copy_cli(image_cli, image_style=True)
    published = image_cli / "published"
    published.mkdir()
    (published / ".required").write_text("1\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "install_cli_wheel.py"), str(image_cli), str(tmp_path / "dist")],
        capture_output=True, text=True,
    )
    assert done.returncode != 0
    assert "does not build a second one" in (done.stderr + done.stdout)
    dist = tmp_path / "dist"
    assert not dist.exists() or not list(dist.glob("*.whl"))


def test_check_cli_wheel_fails_when_the_bytes_differ(tmp_path):
    wheel = tmp_path / "trun-0.1.21-py3-none-any.whl"
    wheel.write_bytes(b"server-wheel")
    sums = tmp_path / "SHA256SUMS"
    sums.write_text(f"{'a' * 64}  {wheel.name}\n", encoding="utf-8")
    done = subprocess.run(
        [sys.executable, str(REPO / "scripts" / "check_cli_wheel.py"), str(wheel), str(sums)],
        capture_output=True, text=True,
    )
    assert done.returncode != 0
    assert "does not match the published release" in (done.stderr + done.stdout)


def test_release_version_write_stamps_the_commit_time_for_the_wheel(tmp_path):
    commit = subprocess.run(
        ["git", "log", "-1", "--format=%ct"], cwd=REPO, check=True, capture_output=True, text=True,
    ).stdout.strip()
    shallow = subprocess.run(
        ["git", "rev-parse", "--is-shallow-repository"], cwd=REPO, check=True, capture_output=True, text=True,
    ).stdout.strip()
    # pr.yml checks out with fetch-depth 1; --write needs the whole history, as the Image workflow has.
    if shallow == "true":
        import importlib.util
        spec = importlib.util.spec_from_file_location("release_version", REPO / "scripts" / "release_version.py")
        release = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(release)
        assert release.source_date_epoch(REPO) == commit
        return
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
            cwd=REPO, check=False, capture_output=True, text=True,
        )
        assert stamped.returncode == 0, stamped.stderr
        assert "cli=" in stamped.stdout
        assert epoch_file.is_file()
        epoch = epoch_file.read_text(encoding="utf-8").strip()
        assert epoch == commit
    finally:
        for path, text in saved.items():
            if text is None:
                if path.exists():
                    path.unlink()
            else:
                path.write_text(text, encoding="utf-8")
