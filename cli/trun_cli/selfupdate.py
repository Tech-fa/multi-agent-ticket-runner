"""trun updates itself when its server needs a newer one.

The server carries the trun built from its own commit and serves it at /api/cli/<wheel>. When a request is refused
with 426 (client.UpdateRequired), main() calls install(): download that wheel, pip-install it into the Python trun
runs on (a pipx venv or any other), and start the same command again on the new code.

It does not update itself:
- from a source checkout (an editable install: a pyproject.toml beside the package), where pip would replace the
  checkout. It says to pull instead;
- with TRUN_NO_AUTO_UPDATE=1. It says the command to run instead.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any, Callable

from . import __version__

NO_AUTO_UPDATE = "TRUN_NO_AUTO_UPDATE"
# Set on the restarted process to the version just installed: a refusal for that same version again is not
# retried in a loop. A later update to another version goes ahead.
JUST_UPDATED = "TRUN_JUST_UPDATED"


class UpdateFailed(Exception):
    pass


def source_checkout() -> bool:
    return (Path(__file__).resolve().parents[1] / "pyproject.toml").is_file()


def manual_command(server: str, download: str) -> str:
    return f"pipx install --force {server.rstrip('/')}{download}"


def pip_install(wheel: Path) -> None:
    """Into the interpreter trun runs on. A pipx venv has no pip of its own but sees pipx's shared one."""
    done = subprocess.run([sys.executable, "-m", "pip", "install", "--quiet", "--disable-pip-version-check",
                           str(wheel)], capture_output=True, text=True)
    if done.returncode != 0 and "No module named pip" in (done.stderr or "") and shutil.which("pipx"):
        # A venv with no pip at all: let pipx put the wheel in place of the current install.
        done = subprocess.run(["pipx", "install", "--force", str(wheel)], capture_output=True, text=True)
    if done.returncode != 0:
        raise UpdateFailed((done.stderr or done.stdout or "pip failed").strip().splitlines()[-1][:300])


def restart(version: str) -> None:
    """The same command, on the code just installed."""
    env = dict(os.environ, **{JUST_UPDATED: version})
    os.execve(sys.executable, [sys.executable, "-m", "trun_cli", *sys.argv[1:]], env)


def install(api: Any, version: str, download: str, say: Callable[[str], None],
            installer: Callable[[Path], None] = pip_install, restarter: Callable[[str], None] = restart) -> None:
    """Install trun version from the server and start again. Raises UpdateFailed (with what to do) when it cannot."""
    if not download:
        raise UpdateFailed(f"The server needs trun {version} but did not say where to get it.")
    by_hand = manual_command(api.server, download)
    if os.environ.get(JUST_UPDATED) == version:
        raise UpdateFailed(f"trun updated itself but the server still refuses it. Update by hand: {by_hand}")
    if source_checkout():
        raise UpdateFailed(f"The server needs trun {version}; this is {__version__} from a source checkout. "
                           "Pull the repository (and reinstall with `pip install -e ./cli`).")
    if os.environ.get(NO_AUTO_UPDATE):
        raise UpdateFailed(f"The server needs trun {version}; this is {__version__}. Update with: {by_hand}")
    say(f"The server needs trun {version} (this is {__version__}). Updating …")
    name = download.rsplit("/", 1)[-1]
    with tempfile.TemporaryDirectory(prefix="trun-update-") as tmp:
        wheel = Path(tmp) / name
        try:
            wheel.write_bytes(api.download_cli(download))
        except Exception as e:  # noqa: BLE001 - any download failure has the same answer
            raise UpdateFailed(f"Could not download trun {version}: {e}. Update by hand: {by_hand}") from None
        try:
            installer(wheel)
        except UpdateFailed as e:
            raise UpdateFailed(f"Could not install trun {version}: {e}. Update by hand: {by_hand}") from None
    say(f"Updated to trun {version}. Starting again …")
    restarter(version)
