"""trun updates itself when its server needs a newer one.

The server carries the trun built from its own commit and serves it at /api/cli/<wheel>. When a request is refused
with 426 (client.UpdateRequired), main() calls install(): download that wheel, pip-install it into the Python trun
runs on (a pipx venv or any other), and start the same command again on the new code.

The download in the 426 answer must be exactly /api/cli/trun-<version>-py3-none-any.whl, with that version equal to
the answer's version and higher than the running one. The file is refused above 20 MB, and a published upstream
release must match the wheel's SHA-256.

Updating is a choice per server (`auto_update` in config.toml: ask | on | off, default ask). The first time, trun
asks. TRUN_NO_AUTO_UPDATE means off.

It does not update itself:
- from a source checkout (an editable install: a pyproject.toml beside the package), where pip would replace the
  checkout. It says to pull instead;
- with TRUN_NO_AUTO_UPDATE=1, or auto_update = "off". It says the command to run instead;
- while a job of this trun is running, or from a command an agent runs inside a job.

Every attempt is appended to ~/.trun/updates.log (mode 0600).
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

import httpx

from . import __version__, config
from .client import MAX_DOWNLOAD_BYTES

NO_AUTO_UPDATE = "TRUN_NO_AUTO_UPDATE"
# Set on the restarted process to the version just installed: a refusal for that same version again is not
# retried in a loop. A later update to another version goes ahead.
JUST_UPDATED = "TRUN_JUST_UPDATED"
MAX_WHEEL_BYTES = MAX_DOWNLOAD_BYTES
WHEEL_PATH = re.compile(r"^/api/cli/trun-(\d+(?:\.\d+)*)-py3-none-any\.whl$")
UPSTREAM_REPO = "Tech-fa/multi-agent-ticket-runner"


def upstream_repo() -> str:
    """The GitHub repository whose cli-v* releases publish the wheel checksums.

    A self-hosted fork sets UPSTREAM_REPO (or TRUN_UPSTREAM_REPO) to its own owner/name.
    """
    return (os.environ.get("TRUN_UPSTREAM_REPO") or os.environ.get("UPSTREAM_REPO") or UPSTREAM_REPO).strip()


ASK_WARNING = "This server can replace trun on this machine. Only allow it for a server you trust."
DEFERRED = "trun is updating after this job"


class UpdateFailed(Exception):
    pass


def updates_log_path() -> Path:
    return config.home() / "updates.log"


def log_update(*, server: str, to_version: str, sha256: str = "", verified: str = "",
               result: str = "", say: Callable[[str], None] | None = None) -> str:
    """Append one attempt to updates.log (mode 0600) and return the line."""
    config.ensure_home()
    stamp = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    line = (f"{stamp} server={server} from={__version__} to={to_version or '-'} "
            f"sha256={sha256 or '-'} verified={verified or '-'} result={result or '-'}")
    path = updates_log_path()
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    try:
        os.write(fd, (line + "\n").encode("utf-8"))
    finally:
        os.close(fd)
    os.chmod(path, 0o600)
    if say is not None:
        say(line)
    return line


def last_update_line() -> str:
    path = updates_log_path()
    if not path.is_file():
        return ""
    try:
        lines = [ln.strip() for ln in path.read_text(encoding="utf-8").splitlines() if ln.strip()]
    except OSError:
        return ""
    return lines[-1] if lines else ""


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


def job_is_open() -> bool:
    """True when this process is inside a job, or a job of this trun is still running on the machine."""
    if os.environ.get("TRUN_RUN_ID") or os.environ.get("TRUN_WORKSPACE"):
        return True
    try:
        from .workspace import Workspace

        if Workspace.containing(Path.cwd()) is not None:
            return True
    except OSError:
        pass
    try:
        runs = config.runs()
    except OSError:
        return False
    for entry in runs.values():
        if str(entry.get("mode") or "") == "interactive":
            return True
        if _pid_alive(int(entry.get("pid") or 0)):
            return True
    return False


def source_checkout() -> bool:
    return (Path(__file__).resolve().parents[1] / "pyproject.toml").is_file()


def manual_command(server: str, download: str) -> str:
    return f"pipx install --force {server.rstrip('/')}{download}"


def parse_version(text: str) -> tuple[int, ...] | None:
    match = re.fullmatch(r"\d+(?:\.\d+)*", (text or "").strip())
    return tuple(int(p) for p in match.group(0).split(".")) if match else None


def check_download(version: str, download: str, *, newer: bool = True) -> str:
    """The wheel file name when the 426 download is the expected path and a newer version, else UpdateFailed."""
    match = WHEEL_PATH.fullmatch(download or "")
    if not match:
        raise UpdateFailed(f"The server's download {download!r} is not /api/cli/trun-<version>-py3-none-any.whl. "
                           "Refusing to install it.")
    file_version = match.group(1)
    if file_version != version:
        raise UpdateFailed(f"The server asked for trun {version} but the download is for {file_version}. "
                           "Refusing to install it.")
    if newer:
        want, have = parse_version(version), parse_version(__version__)
        if want is None or have is None or want <= have:
            raise UpdateFailed(f"The server asked for trun {version}, which is not a higher version than this "
                               f"{__version__}. Refusing to install it.")
    return f"trun-{version}-py3-none-any.whl"


def auto_update_mode() -> str:
    if os.environ.get(NO_AUTO_UPDATE):
        return "off"
    value = str(config.load().get("auto_update") or "ask").strip().lower()
    return value if value in ("ask", "on", "off") else "ask"


def has_terminal() -> bool:
    return sys.stdin.isatty()


def confirm_update(prompt: str) -> bool:
    import typer

    try:
        return bool(typer.confirm(prompt, default=False))
    except Exception:  # noqa: BLE001 - no answer means no
        return False


def _github_host_ok(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "github.com" or host.endswith(".githubusercontent.com")


def published_wheel_sha256(version: str) -> str | None:
    """The SHA-256 of the wheel on the upstream GitHub release, or None when that version is not a release."""
    url = f"https://github.com/{upstream_repo()}/releases/download/cli-v{version}/SHA256SUMS"
    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as http:
            response = http.get(url, headers={"User-Agent": "trun/" + __version__})
    except httpx.HTTPError as e:
        raise UpdateFailed(f"Could not check the published release of trun {version}: {e}") from None
    if not _github_host_ok(str(response.url)):
        raise UpdateFailed("The published checksum was not served by GitHub. Refusing to install.")
    if response.status_code == 404:
        return None
    if response.status_code >= 400:
        raise UpdateFailed(f"Could not check the published release of trun {version} "
                           f"({response.status_code}).")
    wheel = f"trun-{version}-py3-none-any.whl"
    for line in response.text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].endswith(wheel) and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
        if len(parts) == 1 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise UpdateFailed(f"The published release of trun {version} has no SHA-256 for {wheel}. Refusing to install.")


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
    digest = ""
    verified = ""
    server = str(getattr(api, "server", "") or "")

    def done(result: str) -> None:
        log_update(server=server, to_version=version, sha256=digest, verified=verified, result=result, say=say)

    try:
        if job_is_open():
            raise UpdateFailed(DEFERRED)
        if not download:
            raise UpdateFailed(f"The server needs trun {version} but did not say where to get it.")
        just_updated = os.environ.get(JUST_UPDATED) == version
        # After a restart the running version is already `version`, so skip the "must be higher" check.
        name = check_download(version, download, newer=not just_updated)
        verified = "path-and-version"
        by_hand = manual_command(api.server, download)
        if just_updated:
            raise UpdateFailed(f"trun updated itself but the server still refuses it. Update by hand: {by_hand}")
        if source_checkout():
            raise UpdateFailed(f"The server needs trun {version}; this is {__version__} from a source checkout. "
                               "Pull the repository (and reinstall with `pip install -e ./cli`).")
        mode = auto_update_mode()
        if mode == "off":
            raise UpdateFailed(f"The server needs trun {version}; this is {__version__}. Update with: {by_hand}")
        if mode == "ask" and not has_terminal():
            raise UpdateFailed(f"The server needs trun {version}; this is {__version__}. {ASK_WARNING} "
                               f"Update by hand: {by_hand}")
        say(f"The server needs trun {version} (this is {__version__}). Updating …")
        with tempfile.TemporaryDirectory(prefix="trun-update-") as tmp:
            wheel = Path(tmp) / name
            try:
                data = api.download_cli(download)
            except Exception as e:  # noqa: BLE001 - any download failure has the same answer
                raise UpdateFailed(f"Could not download trun {version}: {e}. Update by hand: {by_hand}") from None
            digest = hashlib.sha256(data).hexdigest()
            say(f"SHA-256: {digest}")
            published = published_wheel_sha256(version)
            if published is None:
                verified = "own-build"
                say("this server runs its own build")
            elif published != digest:
                verified = "published-mismatch"
                raise UpdateFailed(
                    f"The download does not match the published release of trun {version}. "
                    f"Downloaded SHA-256: {digest}. Published SHA-256: {published}. "
                    "Refusing to install it. "
                    f"Update by hand: {by_hand}. "
                    "If this server is a self-hosted fork, set UPSTREAM_REPO to the GitHub repository "
                    f"that publishes cli-v{version}, or use a version number that "
                    f"{UPSTREAM_REPO} does not release."
                )
            else:
                verified = "published-release"
                say("matches the published release")
            if mode == "ask":
                say(ASK_WARNING)
                say(f"The server wants to install trun {version}.")
                if not confirm_update("Allow this server to replace trun on this machine?"):
                    raise UpdateFailed(f"Not updated. Update by hand: {by_hand}")
                config.update(auto_update="on")
            wheel.write_bytes(data)
            try:
                installer(wheel)
            except UpdateFailed as e:
                raise UpdateFailed(f"Could not install trun {version}: {e}. Update by hand: {by_hand}") from None
        done("success")
        say(f"Updated to trun {version}. Starting again …")
        restarter(version)
    except UpdateFailed as e:
        text = str(e).lower()
        if "could not install" in text or "could not download" in text or "could not check" in text:
            done("failed")
        elif DEFERRED.lower() in text:
            done("deferred")
        elif "refus" in text or "not updated" in text or "update with:" in text or "update by hand" in text \
                or "source checkout" in text or "not a higher version" in text or "not /api/cli/" in text \
                or "did not say where" in text or "still refuses" in text:
            done("refused")
        else:
            done("failed")
        raise
