"""A file sandbox around everything a job starts: setup, services, the agent, cleanup.

Linux uses bubblewrap (`bwrap`). macOS uses `sandbox-exec` with a profile written for the job.
Read is allowed everywhere except a deny list (SSH keys, cloud credentials, trun's token, other
jobs' workspaces, browser profiles, password stores, shell history). Write is allowed only in
the job workspace, its TMPDIR, the repository mirror, the agent's state folders, and package
caches. Network stays open.

`sandbox = "auto" | "required" | "off"` in config.toml. auto (default) uses the tool when it
is there; `trun work` refuses to start without a working sandbox unless sandbox = "off" is set
by hand; required refuses to work without it; off is unsandboxed.
"""

from __future__ import annotations

import os
import platform
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterable

from . import adapters, config

MODES = ("auto", "required", "off")

# Built-in read deny list. `sandbox_deny` in config.toml adds to this.
_HOME_DIRS = (
    ".ssh", ".aws", ".azure", ".config/gcloud", ".kube", ".gnupg",
)
_HOME_FILES = (
    ".netrc", ".npmrc", ".pypirc", ".docker/config.json",
)
_FILE_NAMES = {
    ".netrc", ".npmrc", ".pypirc", "config.json", "credentials", "config.toml",
    ".bash_history", ".zsh_history", ".zhistory", ".python_history", ".node_repl_history",
    ".lesshst", ".histfile", "fish_history", "fish_read_history", "ConsoleHost_history.txt",
}
_HISTORY = (
    ".bash_history", ".zsh_history", ".zhistory", ".python_history", ".node_repl_history",
    ".lesshst", ".histfile", ".local/share/fish/fish_history", ".local/share/fish/fish_read_history",
    ".local/share/powershell/PSReadLine/ConsoleHost_history.txt",
)
_BROWSER = (
    # Chrome / Chromium
    "Library/Application Support/Google/Chrome",
    "Library/Application Support/Google/Chrome Beta",
    "Library/Application Support/Chromium",
    ".config/google-chrome",
    ".config/google-chrome-beta",
    ".config/chromium",
    ".config/chromium-browser",
    # Firefox
    "Library/Application Support/Firefox",
    ".mozilla/firefox",
    ".mozilla",
    # Safari
    "Library/Safari",
    "Library/Cookies",
    "Library/Containers/com.apple.Safari",
    # Edge
    "Library/Application Support/Microsoft Edge",
    ".config/microsoft-edge",
    ".config/microsoft-edge-beta",
    # Brave
    "Library/Application Support/BraveSoftware",
    ".config/BraveSoftware",
)
_PASSWORDS = (
    "Library/Application Support/1Password",
    "Library/Group Containers/2BUA8C4S2C.com.1password",
    "Library/Application Support/Bitwarden",
    "Library/Application Support/LastPass",
    "Library/Application Support/KeePassXC",
    "Library/Application Support/dashlane",
    ".config/1Password",
    ".config/Bitwarden",
    ".config/KeePassXC",
    ".config/keepassxc",
    ".password-store",
    ".local/share/password-store",
    ".local/share/keyrings",
)
_KEYCHAINS = (
    "Library/Keychains",
)
_CACHES = (
    ".npm",
    ".cache",
    "Library/Caches",
)
_DOCKER_SOCKS = (
    "/var/run/docker.sock",
    "/run/docker.sock",
    ".docker/run/docker.sock",
    ".docker/desktop/docker.sock",
)
_SHELL_START = (".zshrc", ".bashrc", ".profile", ".zprofile")

_PATH_IN_ERROR = re.compile(
    r"(?:Operation not permitted|Permission denied|Read-only file system)"
    r"[:\s]+['\"]?(/[^'\"\n]+)|"
    r"['\"](/[^'\"]+)['\"].{0,40}(?:Operation not permitted|Permission denied|Read-only file system)|"
    r"(?:cannot (?:open|create|access|stat)|failed to open)[:\s]+['\"]?(/[^'\"\n]+).{0,40}"
    r"(?:Operation not permitted|Permission denied|Read-only file system)",
    re.I,
)
_COMMAND_LINE = re.compile(r"^\$ .+$", re.M)
_REAL_PERMISSION = re.compile(
    r"operation not permitted|permission denied|read-only file system",
    re.I,
)


class SandboxError(RuntimeError):
    """The sandbox cannot be used (required and missing, or a bad config value)."""


def mode_of(cfg: dict[str, Any] | None = None) -> str:
    cfg = config.load() if cfg is None else cfg
    raw = str(cfg.get("sandbox") or "auto").strip().lower()
    if raw not in MODES:
        raise SandboxError(f'config.toml sandbox must be "auto", "required" or "off", not {raw!r}.')
    return raw


def pipx_folders() -> list[Path]:
    home = _home()
    found = [home / ".local" / "pipx", home / ".local" / "share" / "pipx", home / "pipx",
             home / ".local" / "bin"]
    for key in ("PIPX_HOME", "PIPX_BIN_DIR", "PIPX_LOCAL_VENVS"):
        value = os.environ.get(key, "").strip()
        if value:
            found.append(Path(value).expanduser())
    return found


def protected_paths() -> list[Path]:
    """Paths a job must not write: the install, trun's config and update log, pipx, shell start files."""
    home = _home()
    found: list[Path] = []

    def add(path: Path) -> None:
        if path not in found:
            found.append(path)

    add(Path(sys.prefix))
    add(Path(sys.executable).resolve().parent)
    for root in {home / ".trun", config.home()}:
        add(root / "config.toml")
        add(root / "updates.log")
    for folder in pipx_folders():
        add(folder)
    for name in _SHELL_START:
        add(home / name)
    return found


def _under(path: str, root: str) -> bool:
    root = root.rstrip("/")
    return path == root or path.startswith(root + "/")


def path_is_protected(path: Path | str) -> bool:
    resolved = real(path)
    for item in protected_paths():
        target = real(item)
        if _under(resolved, target) or _under(target, resolved):
            return True
    return False


def off_warning() -> str:
    return ('Warning: sandbox = "off". A job can change the installed trun (' + sys.prefix + "), "
            + str(config.config_path()) + " (server address, auto_update, trusted_builds), "
            + str(config.home() / "updates.log") + ", the pipx folders, and the shell start files "
            "(~/.zshrc, ~/.bashrc, ~/.profile, ~/.zprofile).")


def uncovered_protected(cfg: dict[str, Any] | None = None, workspace: Path | None = None,
                        agent: str = "") -> list[Path]:
    """Protected paths a job could still write: sandbox off, tool missing, or a write path covers them."""
    cfg = config.load() if cfg is None else cfg
    try:
        mode = mode_of(cfg)
    except SandboxError:
        return protected_paths()
    if mode == "off":
        return protected_paths()
    path, _why = tool_works()
    if path is None:
        return protected_paths()
    writes = write_paths(cfg, workspace, agent)
    bad: list[Path] = []
    for item in protected_paths():
        target = real(item)
        for writable in writes:
            root = real(writable)
            if _under(target, root):
                bad.append(item)
                break
    return bad


def start_warnings(cfg: dict[str, Any] | None = None) -> list[str]:
    """Lines `trun work` prints after the sandbox start line."""
    cfg = config.load() if cfg is None else cfg
    lines: list[str] = []
    try:
        mode = mode_of(cfg)
    except SandboxError as e:
        return [str(e)]
    if mode == "off":
        lines.append(off_warning())
        return lines
    uncovered = uncovered_protected(cfg)
    if uncovered:
        names = ", ".join(str(p) for p in uncovered[:8])
        lines.append("Warning: a job can still write " + names
                     + " (the sandbox does not cover them).")
    return lines


def extra_paths(cfg: dict[str, Any], key: str) -> list[Path]:
    raw = cfg.get(key)
    if not isinstance(raw, list):
        return []
    out: list[Path] = []
    for item in raw:
        text = str(item).strip()
        if text:
            out.append(Path(text).expanduser())
    return out


def tool_name() -> str:
    return "bwrap" if sys.platform.startswith("linux") else "sandbox-exec" if sys.platform == "darwin" else ""


def install_hint() -> str:
    name = tool_name()
    if name == "bwrap":
        return ("Install bubblewrap (Debian/Ubuntu: `sudo apt-get install bubblewrap`; "
                "Fedora: `sudo dnf install bubblewrap`).")
    if name == "sandbox-exec":
        return "sandbox-exec is part of macOS; this system does not have /usr/bin/sandbox-exec."
    return f"File sandboxing is supported on Linux (bwrap) and macOS (sandbox-exec), not on {platform.system()}."


def _which_tool() -> str | None:
    name = tool_name()
    if not name:
        return None
    found = shutil.which(name)
    if found:
        return found
    if name == "sandbox-exec" and Path("/usr/bin/sandbox-exec").is_file():
        return "/usr/bin/sandbox-exec"
    return None


def tool_works() -> tuple[str | None, str]:
    """(path of the sandbox tool, "") when a job can be sandboxed, else (None, why not)."""
    path = _which_tool()
    if path is None:
        missing = tool_name() or "a sandbox tool"
        return None, f"{missing} is not installed. {install_hint()}"
    try:
        if tool_name() == "bwrap":
            done = subprocess.run(
                [path, "--ro-bind", "/", "/", "--dev", "/dev", "--proc", "/proc",
                 "--die-with-parent", "--", "/bin/true"],
                capture_output=True, text=True, timeout=10)
        else:
            done = subprocess.run(
                [path, "-p", "(version 1)(allow default)", "/usr/bin/true"],
                capture_output=True, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError) as e:
        return None, f"{tool_name()} is installed but could not start ({e}). {install_hint()}"
    if done.returncode != 0:
        err = (done.stderr or done.stdout or "").strip().splitlines()
        detail = err[-1] if err else f"exit {done.returncode}"
        return None, f"{tool_name()} is installed but could not start ({detail}). {install_hint()}"
    return path, ""


def start_line(cfg: dict[str, Any] | None = None) -> str:
    """The one line `trun work` prints: `Sandbox: on (bwrap)` or why not."""
    try:
        mode = mode_of(cfg)
    except SandboxError as e:
        return f"Sandbox: off ({e})"
    if mode == "off":
        return 'Sandbox: off (sandbox = "off" in config.toml). Agents run as you, with no file sandbox.'
    path, why = tool_works()
    if path:
        return f"Sandbox: on ({tool_name()})"
    if mode == "required":
        return f"Sandbox: required, but {why}"
    return f"Sandbox: off ({why})"


def ensure_ready(cfg: dict[str, Any] | None = None, *, unattended: bool = False) -> None:
    """Refuse to work when the sandbox is required and missing. Unattended `trun work` also refuses
    sandbox = auto without a working tool, unless sandbox = "off" was set by hand."""
    cfg = config.load() if cfg is None else cfg
    mode = mode_of(cfg)
    if mode == "off":
        return
    path, why = tool_works()
    if path is not None:
        return
    if mode == "required":
        raise SandboxError(f'sandbox = "required" but the sandbox is not available: {why}')
    if unattended:
        raise SandboxError(
            f"trun work needs a file sandbox. {why} "
            f'Or accept the risk: set sandbox = "off" by hand in {config.config_path()}.'
        )


def real(path: Path | str) -> str:
    return os.path.realpath(os.path.expanduser(str(path)))


def _home() -> Path:
    return Path.home()


def deny_paths(cfg: dict[str, Any] | None = None, workspace: Path | None = None) -> list[Path]:
    """Paths a sandboxed process may not read. Missing paths are kept: they may appear later."""
    cfg = config.load() if cfg is None else cfg
    home = _home()
    found: list[Path] = []

    def add(path: Path) -> None:
        if path not in found:
            found.append(path)

    for rel in (*_HOME_DIRS, *_BROWSER, *_PASSWORDS, *_KEYCHAINS):
        add(home / rel)
    for rel in (*_HOME_FILES, *_HISTORY):
        add(home / rel)
    add(home / "Library" / "Keychains")
    add(Path("/Library/Keychains"))
    # trun's own secrets: both ~/.trun and $TRUN_HOME
    for root in {home / ".trun", config.home()}:
        add(root / "credentials")
        add(root / "config.toml")
    # Deny other jobs' workspaces, not the work folder itself: tools walk parent
    # directories of the clone, and denying ~/.trun/work would hide this job too.
    work = config.work_dir()
    current = real(workspace) if workspace is not None else ""
    try:
        children = list(work.iterdir()) if work.is_dir() else []
    except OSError:
        children = []
    for child in children:
        if current and real(child) == current:
            continue
        add(child)
    for extra in extra_paths(cfg, "sandbox_deny"):
        add(extra)
    return found


def write_paths(cfg: dict[str, Any] | None = None, workspace: Path | None = None,
                agent: str = "", mirror: Path | None = None) -> list[Path]:
    """Paths a sandboxed process may write."""
    cfg = config.load() if cfg is None else cfg
    home = _home()
    found: list[Path] = []

    def add(path: Path) -> None:
        if path not in found:
            found.append(path)

    if workspace is not None:
        add(workspace)
        add(workspace / "tmp")
    if mirror is not None:
        add(mirror)
    else:
        add(config.mirrors_dir())
    if agent:
        try:
            ad = adapters.adapter(agent)
            for folder in ad.state_dirs():
                add(folder)
            if agent == "cursor":
                # cursor-agent may now be Grok Build, which keeps its state in ~/.grok.
                for folder in adapters.GrokAdapter().state_dirs():
                    add(folder)
        except ValueError:
            pass
    for rel in _CACHES:
        add(home / rel)
    for sock in _DOCKER_SOCKS:
        path = Path(sock) if sock.startswith("/") else home / sock
        if path.exists():
            add(path)
    docker_host = os.environ.get("DOCKER_HOST", "")
    if docker_host.startswith("unix://"):
        add(Path(docker_host[len("unix://"):]))
    for extra in extra_paths(cfg, "sandbox_write"):
        if path_is_protected(extra):
            continue
        add(extra)
    return found


def no_write_paths(agent: str = "") -> list[Path]:
    """Paths inside an agent's state that a job must not write."""
    if not agent:
        return []
    try:
        found = list(adapters.adapter(agent).no_write_dirs())
        if agent == "cursor":
            found.extend(adapters.GrokAdapter().no_write_dirs())
        return found
    except ValueError:
        return []


def prepare_dirs(paths: Iterable[Path]) -> None:
    """Create writable folders the job may need, so the sandbox can bind them."""
    for path in paths:
        try:
            if path.exists() and not path.is_dir():
                continue
            if path.name in _FILE_NAMES or path.suffix in {".sock", ".json", ".toml"}:
                continue
            path.mkdir(mode=0o700, parents=True, exist_ok=True)
        except OSError:
            pass


def _sb_escape(path: str) -> str:
    return path.replace("\\", "\\\\").replace('"', '\\"')


def _is_dir_path(path: Path) -> bool:
    try:
        if path.exists():
            return path.is_dir()
    except OSError:
        pass
    if path.name in _FILE_NAMES or path.suffix in {".json", ".toml", ".txt", ".sock"}:
        return False
    return True


def _is_keychain_path(path: Path) -> bool:
    target = Path(real(path))
    return target.name == "Keychains" and target.parent.name == "Library"


def macos_profile(deny: list[Path], write: list[Path], workspace: Path | None,
                 no_write: list[Path] | None = None) -> str:
    """A sandbox-exec profile: allow default, deny secret reads, deny writes outside the allow list."""
    lines = ["(version 1)", "(allow default)"]
    deny_forms: list[str] = []
    keychain_filters: list[str] = []
    for path in deny:
        target = real(path)
        form = "subpath" if _is_dir_path(path) or Path(target).is_dir() else "literal"
        entry = f'({form} "{_sb_escape(target)}")'
        if _is_keychain_path(path):
            keychain_filters.append(entry)
        else:
            deny_forms.append("  " + entry)
    if deny_forms:
        lines.append("(deny file-read* file-write*")
        lines.extend(deny_forms)
        lines.append(")")
    if keychain_filters:
        lines.append("(deny file-read* file-write*")
        lines.extend("  " + item for item in keychain_filters)
        lines.append(")")
    if workspace is not None:
        ws = _sb_escape(real(workspace))
        lines.append(f'(allow file-read* file-write* (subpath "{ws}"))')
    lines.append("(deny file-write*)")
    lines.append("(allow file-write*")
    lines.append('  (literal "/dev/null")')
    lines.append('  (literal "/dev/tty")')
    lines.append('  (literal "/dev/stdout")')
    lines.append('  (literal "/dev/stderr")')
    lines.append('  (literal "/dev/dtracehelper")')
    lines.append('  (regex #"^/dev/")')
    seen: set[str] = set()
    for path in write:
        target = real(path)
        if target in seen:
            continue
        seen.add(target)
        form = "subpath" if _is_dir_path(path) else "literal"
        lines.append(f'  ({form} "{_sb_escape(target)}")')
    lines.append(")")
    blocked: list[str] = []
    seen_block: set[str] = set()
    for path in [*(no_write or []), *protected_paths()]:
        target = real(path)
        if target in seen_block:
            continue
        seen_block.add(target)
        form = "subpath" if _is_dir_path(path) else "literal"
        blocked.append(f'  ({form} "{_sb_escape(target)}")')
    if blocked:
        lines.append("(deny file-write*")
        lines.extend(blocked)
        lines.append(")")
    # Keychain files stay unreadable, but agents sign in through /usr/bin/security.
    if keychain_filters:
        for op in ("file-read*", "file-write*"):
            lines.append(f"(allow {op}")
            for item in keychain_filters:
                lines.append(f'  (require-all (process-path "/usr/bin/security") {item})')
            lines.append(")")
    return "\n".join(lines) + "\n"


def _bwrap_hide(argv: list[str], path: Path) -> None:
    target = Path(real(path))
    try:
        exists = target.exists()
    except OSError:
        exists = False
    if not exists:
        return
    if target.is_dir():
        argv.extend(["--tmpfs", str(target)])
    else:
        argv.extend(["--ro-bind", "/dev/null", str(target)])


def bwrap_argv(tool: str, command: list[str], deny: list[Path], write: list[Path],
               workspace: Path | None, cwd: Path | None, no_write: list[Path] | None = None) -> list[str]:
    argv = [tool, "--die-with-parent", "--ro-bind", "/", "/",
            "--dev-bind", "/dev", "/dev", "--proc", "/proc"]
    if Path("/sys").is_dir():
        argv.extend(["--ro-bind", "/sys", "/sys"])
    for path in deny:
        _bwrap_hide(argv, path)
    for path in write:
        target = Path(real(path))
        if not target.exists():
            continue
        argv.extend(["--bind", str(target), str(target)])
    if workspace is not None and Path(real(workspace)).exists():
        argv.extend(["--bind", real(workspace), real(workspace)])
    for path in [*(no_write or []), *protected_paths()]:
        target = Path(real(path))
        try:
            exists = target.exists()
        except OSError:
            exists = False
        if exists:
            argv.extend(["--ro-bind", str(target), str(target)])
    if cwd is not None:
        argv.extend(["--chdir", str(cwd)])
    argv.append("--")
    argv.extend(command)
    return argv


@dataclass
class Session:
    """One job's sandbox: wrap argv, keep the profile, explain a blocked path."""

    cfg: dict[str, Any]
    workspace: Path | None
    agent: str = ""
    mirror: Path | None = None
    mode: str = "auto"
    tool: str | None = None
    why_off: str = ""
    deny: list[Path] = field(default_factory=list)
    write: list[Path] = field(default_factory=list)
    no_write: list[Path] = field(default_factory=list)
    profile_path: Path | None = None

    @classmethod
    def for_job(cls, cfg: dict[str, Any], workspace: Path | None, agent: str = "",
                mirror: Path | None = None) -> "Session":
        session = cls(cfg=cfg, workspace=workspace, agent=agent, mirror=mirror)
        session.mode = mode_of(cfg)
        if session.mode == "off":
            session.why_off = 'sandbox = "off"'
            return session
        path, why = tool_works()
        if path is None:
            if session.mode == "required":
                raise SandboxError(f'sandbox = "required" but the sandbox is not available: {why}')
            session.why_off = why
            return session
        session.tool = path
        session.deny = deny_paths(cfg, workspace)
        session.write = write_paths(cfg, workspace, agent, mirror)
        session.no_write = no_write_paths(agent)
        prepare_dirs(session.write)
        prepare_dirs(session.no_write)
        if workspace is not None and tool_name() == "sandbox-exec":
            profile = macos_profile(session.deny, session.write, workspace, session.no_write)
            dest = workspace / "sandbox.sb"
            dest.write_text(profile, encoding="utf-8")
            session.profile_path = dest
        return session

    @property
    def active(self) -> bool:
        return self.tool is not None

    def wrap(self, argv: list[str], cwd: Path | None = None) -> list[str]:
        if not self.active or self.tool is None:
            return list(argv)
        if tool_name() == "bwrap":
            return bwrap_argv(self.tool, list(argv), self.deny, self.write, self.workspace, cwd, self.no_write)
        profile = self.profile_path
        if profile is None or not profile.is_file():
            text = macos_profile(self.deny, self.write, self.workspace, self.no_write)
            if self.workspace is not None:
                profile = self.workspace / "sandbox.sb"
                profile.write_text(text, encoding="utf-8")
                self.profile_path = profile
            else:
                return [self.tool, "-p", text, *argv]
        return [self.tool, "-f", str(profile), *argv]

    def explain(self, output: str) -> str:
        """A release-reason sentence when the sandbox blocked a path, else ""."""
        if not self.active or not output:
            return ""
        cleaned = _without_command_lines(output)
        if not _looks_blocked(cleaned):
            return ""
        blocked = _blocked_path(cleaned, self.deny, self.write)
        if not blocked or not _is_fs_path(blocked):
            return ""
        return allow_hint(blocked, self.deny, self.write)


def _without_command_lines(output: str) -> str:
    """Drop the `$ <command>` lines trun writes at the top of agent.log."""
    return _COMMAND_LINE.sub("", output)


def _looks_blocked(output: str) -> bool:
    return bool(_REAL_PERMISSION.search(output or ""))


def _is_fs_path(path: str) -> bool:
    text = (path or "").strip()
    if not text.startswith("/") and not text.startswith("~"):
        return False
    if " " in text or text.startswith("/ ") or "$" in text:
        return False
    return text.count("/") >= 1 and len(text) > 1


def _first_mentioned_path(output: str) -> str:
    match = _PATH_IN_ERROR.search(output)
    if match:
        found = next(g for g in match.groups() if g).rstrip(".,;\"'")
        return found if _is_fs_path(found) else ""
    return ""


def _blocked_path(output: str, deny: list[Path], write: list[Path]) -> str:
    mentioned = _first_mentioned_path(output)
    if mentioned:
        return mentioned
    # A permission error named a denied path.
    if not _looks_blocked(output):
        return ""
    for path in deny:
        text = str(path)
        real_text = real(path)
        if text in output or real_text in output:
            return real_text
    return ""


def allow_hint(path: str, deny: list[Path], write: list[Path]) -> str:
    if not _is_fs_path(path):
        return ""
    resolved = real(path)
    if not _is_fs_path(resolved):
        return ""
    for denied in deny:
        d = real(denied)
        if resolved == d or resolved.startswith(d.rstrip("/") + "/"):
            return (f"The sandbox blocked {resolved}. That path is on the sandbox deny list. "
                    f"If you added it with sandbox_deny, remove it from config.toml.")
    return (f"The sandbox blocked {resolved}. To allow writes there, add it to sandbox_write "
            f'in config.toml (sandbox_write = ["{resolved}"]).')


def explain_failure(session: Session | None, output: str) -> str:
    if session is None:
        return ""
    return session.explain(output)
