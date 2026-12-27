"""trun updates itself when its server needs a newer one.

The server carries the trun built from its own commit and serves it at /api/cli/<wheel>. When a request is refused
with 426 (client.UpdateRequired), main() calls install(): download that wheel, pip-install it into the Python trun
runs on (a pipx venv or any other), and start the same command again on the new code.

The download in the 426 answer must be exactly /api/cli/trun-<version>-py3-none-any.whl, with that version equal to
the answer's version and higher than the running one. The file is refused above 20 MB. trun then fetches the
matching GitHub release of the repository named by `trusted_builds` (default Tech-fa/multi-agent-ticket-runner):
SHA-256 must match, the release must not be yanked, and the attestation bundle must prove the wheel was built by
`.github/workflows/cli-release.yml` on that repository's `main` branch. A version with no such release is refused.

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

import contextlib
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Iterator
from urllib.parse import urlparse

import httpx

from . import __version__, config
from .client import MAX_DOWNLOAD_BYTES

NO_AUTO_UPDATE = "TRUN_NO_AUTO_UPDATE"
# Set on the restarted process to the version just installed: a refusal for that same version again is not
# retried in a loop. A later update to another version goes ahead.
JUST_UPDATED = "TRUN_JUST_UPDATED"
MAX_WHEEL_BYTES = MAX_DOWNLOAD_BYTES
MAX_RELEASE_FILE_BYTES = 2 * 1024 * 1024
WHEEL_PATH = re.compile(r"^/api/cli/trun-(\d+(?:\.\d+)*)-py3-none-any\.whl$")
REPO_RE = re.compile(r"^[A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+$")
IDENTITY_RE = re.compile(
    r"^https://github\.com/([A-Za-z0-9_.-]+/[A-Za-z0-9_.-]+)/(\.github/workflows/[^@]+)@(.+)$"
)
DEFAULT_TRUSTED_BUILDS = "Tech-fa/multi-agent-ticket-runner"
RELEASE_WORKFLOW = ".github/workflows/cli-release.yml"
RELEASE_REF = "refs/heads/main"
BUNDLE_NAME = "attestation.sigstore.json"
GITHUB_ISSUER = "https://token.actions.githubusercontent.com"
IN_TOTO_JSON = "application/vnd.in-toto+json"

ASK_WARNING = "This server can replace trun on this machine. Only allow it for a server you trust."
DEFERRED = "trun is updating after this job"
WAIT_SECONDS = 2.0
UPDATE_STAMP = "updated-to"

_VERIFIER: Any = None


class UpdateFailed(Exception):
    pass


def trusted_builds() -> str:
    """The GitHub repository whose signed cli-v* releases this machine will install."""
    value = str(config.load().get("trusted_builds") or DEFAULT_TRUSTED_BUILDS).strip()
    if not REPO_RE.fullmatch(value):
        raise UpdateFailed(f"trusted_builds {value!r} is not owner/repo. Set it with `trun trust owner/repo`.")
    return value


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


def inside_job() -> bool:
    """True when this process is a trun command an agent is running inside a job."""
    if os.environ.get("TRUN_RUN_ID") or os.environ.get("TRUN_WORKSPACE"):
        return True
    try:
        from .workspace import Workspace

        if Workspace.containing(Path.cwd()) is not None:
            return True
    except OSError:
        pass
    return False


def open_jobs() -> list[dict]:
    """Jobs on this machine that still block an update: a live work process, or an interactive `trun next` run."""
    found: list[dict] = []
    if inside_job():
        found.append({"key": os.environ.get("TRUN_RUN_ID") or "this job", "mode": "inside", "interactive": False})
    try:
        runs = config.runs()
    except OSError:
        return found
    from . import jobrun

    for run_id, entry in runs.items():
        item = {"key": str(entry.get("key") or run_id), "mode": str(entry.get("mode") or ""),
                "interactive": str(entry.get("mode") or "") == "interactive", "run_id": run_id}
        if item["interactive"]:
            found.append(item)
            continue
        gone = jobrun.run_process_gone(entry)
        if gone is False or gone is None:
            found.append(item)
    return found


def job_is_open() -> bool:
    """True when this process is inside a job, or a job of this trun is still running on the machine."""
    return bool(open_jobs())


def wait_message(jobs: list[dict], version: str) -> str:
    """What `trun work` prints while another session still has a job."""
    keys = []
    interactive = []
    for job in jobs:
        key = str(job.get("key") or "a job")
        if key not in keys:
            keys.append(key)
        if job.get("interactive") and key not in interactive:
            interactive.append(key)
    named = ", ".join(keys) if keys else "a job"
    text = f"Waiting for {named} in another session to finish, then updating to {version}."
    for key in interactive:
        text += (f" {key} is open from trun next. Finish it with `trun report …` or give it back with "
                 f"`trun release {key} --reason …`.")
    return text


def wait_while_jobs_open(version: str, say: Callable[[str], None], server: str = "") -> None:
    """Stay open until no job is running on this machine. Checks locally; does not ask the server."""
    last = ""
    logged = False
    while True:
        jobs = [j for j in open_jobs() if j.get("mode") != "inside"]
        if not jobs:
            return
        message = wait_message(jobs, version)
        if message != last:
            say(message)
            last = message
        if not logged:
            log_update(server=server, to_version=version, result="deferred")
            logged = True
        time.sleep(WAIT_SECONDS)


def deferred_message(jobs: list[dict], version: str) -> str:
    if not jobs:
        return DEFERRED
    return wait_message(jobs, version) + " " + DEFERRED


@contextlib.contextmanager
def update_lock() -> Iterator[None]:
    import fcntl

    config.ensure_home()
    with open(config.home() / ".update.lock", "a+") as fh:
        fcntl.flock(fh, fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh, fcntl.LOCK_UN)


def stamp_path() -> Path:
    return config.home() / UPDATE_STAMP


def already_installed(version: str) -> bool:
    """True when another session on this machine already installed this version."""
    try:
        stamped = stamp_path().read_text(encoding="utf-8").strip()
    except OSError:
        return False
    return stamped == version


def write_stamp(version: str) -> None:
    config.ensure_home()
    stamp_path().write_text(version + "\n", encoding="utf-8")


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


def confirm_trust(prompt: str) -> bool:
    return confirm_update(prompt)


def set_trusted_builds(repository: str, say: Callable[[str], None]) -> None:
    """Record trusted_builds after the person confirms. The server never calls this."""
    repo = (repository or "").strip()
    if not REPO_RE.fullmatch(repo):
        raise UpdateFailed(f"{repository!r} is not a GitHub owner/repo.")
    say(f"releases built by {repo} will be installed on this machine without asking")
    if not has_terminal():
        raise UpdateFailed("Not changed: confirming trusted_builds needs a terminal. Run `trun trust` from a terminal.")
    if not confirm_trust(f"Trust releases built by {repo}?"):
        raise UpdateFailed("trusted_builds was not changed.")
    config.update(trusted_builds=repo)
    say(f"trusted_builds is now {repo}.")


def _github_host_ok(url: str) -> bool:
    host = (urlparse(url).hostname or "").lower()
    return host == "github.com" or host.endswith(".githubusercontent.com")


def github_get(url: str) -> tuple[int, bytes, str]:
    """GET a GitHub release file. Returns status, body and final URL. Redirects must stay on GitHub hosts."""
    try:
        with httpx.Client(timeout=15.0, follow_redirects=True) as http:
            response = http.get(url, headers={"User-Agent": "trun/" + __version__})
    except httpx.HTTPError as e:
        raise UpdateFailed(f"Could not fetch {url}: {e}") from None
    final = str(response.url)
    if not _github_host_ok(final):
        raise UpdateFailed("A release file was not served by GitHub. Refusing to install.")
    if len(response.content) > MAX_RELEASE_FILE_BYTES:
        raise UpdateFailed("A release file from GitHub is larger than 2 MB. Refusing to install.")
    return response.status_code, response.content, final


def release_url(version: str, name: str) -> str:
    return f"https://github.com/{trusted_builds()}/releases/download/cli-v{version}/{name}"


def not_a_release(server: str, version: str) -> UpdateFailed:
    return UpdateFailed(f"trun {version} from {server} is not a release of {trusted_builds()}. Not installed.")


def published_wheel_sha256(version: str) -> str | None:
    """The SHA-256 of the wheel on the trusted GitHub release, or None when that version is not a release."""
    status, body, _ = github_get(release_url(version, "SHA256SUMS"))
    if status == 404:
        return None
    if status >= 400:
        raise UpdateFailed(f"Could not check the published release of trun {version} ({status}).")
    wheel = f"trun-{version}-py3-none-any.whl"
    text = body.decode("utf-8", "replace")
    for line in text.splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].endswith(wheel) and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
        if len(parts) == 1 and re.fullmatch(r"[0-9a-fA-F]{64}", parts[0]):
            return parts[0].lower()
    raise UpdateFailed(f"The published release of trun {version} has no SHA-256 for {wheel}. Refusing to install.")


def _bundle_json_candidates(raw: bytes) -> list[str]:
    """JSON objects in a Sigstore bundle file: one object, a JSON list, or JSONL."""
    text = raw.decode("utf-8", "replace").strip()
    if not text:
        return []
    try:
        parsed = json.loads(text)
    except ValueError:
        parsed = None
    if isinstance(parsed, dict):
        return [text]
    if isinstance(parsed, list):
        return [json.dumps(item) for item in parsed if isinstance(item, dict)]
    return [line.strip() for line in text.splitlines() if line.strip()]


def _load_bundle(raw: str) -> Any:
    from sigstore.models import Bundle
    from sigstore.errors import Error as SigstoreError

    try:
        return Bundle.from_json(raw)
    except (SigstoreError, ValueError) as e:
        raise UpdateFailed(f"The attestation bundle is not valid: {e}.") from None


def _ext_text(cert: Any, oid: str) -> str:
    from cryptography import x509
    from cryptography.x509 import ExtensionNotFound

    try:
        ext = cert.extensions.get_extension_for_oid(x509.ObjectIdentifier(oid)).value
    except ExtensionNotFound:
        return ""
    raw = getattr(ext, "value", b"")
    if isinstance(raw, str):
        return raw
    if isinstance(raw, bytes):
        try:
            return raw.decode()
        except UnicodeDecodeError:
            pass
        try:
            from pyasn1.codec.der.decoder import decode as der_decode
            from pyasn1.type.char import UTF8String

            return str(der_decode(raw, asn1Spec=UTF8String())[0])
        except Exception:  # noqa: BLE001 - unreadable extension is treated as missing
            return ""
    return ""


def claims_from_certificate(cert: Any) -> dict[str, str]:
    """Repository, workflow path, ref and SAN identity from a verified signing certificate."""
    from cryptography import x509

    identity = ""
    try:
        sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        for uri in sans.get_values_for_type(x509.UniformResourceIdentifier):
            if IDENTITY_RE.fullmatch(uri):
                identity = uri
                break
        if not identity:
            uris = sans.get_values_for_type(x509.UniformResourceIdentifier)
            identity = uris[0] if uris else ""
    except x509.ExtensionNotFound:
        identity = ""
    match = IDENTITY_RE.fullmatch(identity)
    repository = (match.group(1) if match else "") or _ext_text(cert, "1.3.6.1.4.1.57264.1.5")
    if not repository:
        uri = _ext_text(cert, "1.3.6.1.4.1.57264.1.12")
        if uri.startswith("https://github.com/"):
            repository = uri[len("https://github.com/"):]
    workflow = match.group(2) if match else ""
    ref = (match.group(3) if match else "") or _ext_text(cert, "1.3.6.1.4.1.57264.1.6") or _ext_text(
        cert, "1.3.6.1.4.1.57264.1.14")
    return {"identity": identity, "repository": repository, "workflow": workflow, "ref": ref}


def _prepare_sigstore_home() -> None:
    """Keep Sigstore TUF metadata under TRUN_HOME so verification does not need another writable cache."""
    root = config.ensure_home() / "sigstore"
    data, cache = root / "data", root / "cache"
    data.mkdir(parents=True, exist_ok=True)
    cache.mkdir(parents=True, exist_ok=True)
    os.environ.setdefault("XDG_DATA_HOME", str(data))
    os.environ.setdefault("XDG_CACHE_HOME", str(cache))


def _verifier() -> Any:
    global _VERIFIER
    if _VERIFIER is None:
        from sigstore.errors import Error as SigstoreError
        from sigstore.verify import Verifier

        _prepare_sigstore_home()
        try:
            _VERIFIER = Verifier.production()
        except SigstoreError as e:
            raise UpdateFailed(f"Could not load Sigstore trust roots: {e}") from None
    return _VERIFIER


def _verify_one_bundle(raw: str) -> tuple[dict, dict]:
    from sigstore.errors import VerificationError
    from sigstore.verify.policy import AnyOf, OIDCIssuer, OIDCIssuerV2

    bundle = _load_bundle(raw)
    policy = AnyOf([OIDCIssuer(GITHUB_ISSUER), OIDCIssuerV2(GITHUB_ISSUER)])
    try:
        payload_type, payload = _verifier().verify_dsse(bundle, policy)
    except VerificationError as e:
        raise UpdateFailed(f"The attestation bundle is not valid: {e}") from None
    if payload_type.split(";")[0].strip() != IN_TOTO_JSON:
        raise UpdateFailed(f"The attestation payload type is {payload_type!r}, expected {IN_TOTO_JSON}.")
    try:
        statement = json.loads(payload)
    except ValueError:
        raise UpdateFailed("The attestation payload is not JSON.") from None
    if not isinstance(statement, dict):
        raise UpdateFailed("The attestation payload is not an in-toto statement.")
    return statement, claims_from_certificate(bundle.signing_certificate)


def verify_bundle_crypto(bundle_bytes: bytes) -> tuple[dict, dict]:
    """Verify the Sigstore bundle and return the in-toto statement and the certificate claims."""
    verified = list(iter_verified_attestations(bundle_bytes))
    return verified[0]


def iter_verified_attestations(bundle_bytes: bytes) -> list[tuple[dict, dict]]:
    """Every cryptographically valid in-toto statement in the bundle file."""
    candidates = _bundle_json_candidates(bundle_bytes)
    if not candidates:
        raise UpdateFailed("The attestation bundle is not valid: empty file.")
    verified: list[tuple[dict, dict]] = []
    last: UpdateFailed | None = None
    for item in candidates:
        try:
            verified.append(_verify_one_bundle(item))
        except UpdateFailed as e:
            last = e
    if not verified:
        raise last or UpdateFailed("The attestation bundle is not valid.")
    return verified


def statement_sha256s(statement: dict) -> list[str]:
    found: list[str] = []
    for subject in statement.get("subject") or []:
        if not isinstance(subject, dict):
            continue
        digest = str((subject.get("digest") or {}).get("sha256") or "").lower()
        if re.fullmatch(r"[0-9a-f]{64}", digest):
            found.append(digest)
    return found


def check_attestation(statement: dict, claims: dict, digest: str, repo: str) -> None:
    """Refuse unless the verified attestation is for this digest, repository, workflow and main."""
    found = statement_sha256s(statement)
    if digest not in found:
        raise UpdateFailed(
            "The attestation is not for this file's SHA-256. "
            f"Expected SHA-256: {digest}. Found: {', '.join(found) or 'none'}."
        )
    expected_identity = f"https://github.com/{repo}/{RELEASE_WORKFLOW}@{RELEASE_REF}"
    got_repo = str(claims.get("repository") or "")
    got_workflow = str(claims.get("workflow") or "")
    got_ref = str(claims.get("ref") or "")
    got_identity = str(claims.get("identity") or "")
    if got_repo != repo:
        raise UpdateFailed(
            f"The attestation was made by repository {got_repo or 'unknown'}, expected {repo}."
        )
    if got_workflow != RELEASE_WORKFLOW:
        raise UpdateFailed(
            f"The attestation was made by workflow {got_workflow or 'unknown'}, "
            f"expected {RELEASE_WORKFLOW} of {repo}."
        )
    if got_ref != RELEASE_REF:
        raise UpdateFailed(
            f"The attestation was made on {got_ref or 'unknown'}, expected {RELEASE_REF} of {repo}."
        )
    if got_identity and got_identity != expected_identity:
        raise UpdateFailed(
            f"The attestation identity is {got_identity}, expected {expected_identity}."
        )


def verify_release(server: str, version: str, digest: str, say: Callable[[str], None]) -> None:
    """Refuse unless this digest is a signed, unyanked release of the trusted repository."""
    repo = trusted_builds()
    published = published_wheel_sha256(version)
    if published is None:
        raise not_a_release(server, version)
    if published != digest:
        raise UpdateFailed(
            f"The download does not match the published release of trun {version}. "
            f"Downloaded SHA-256: {digest}. Published SHA-256: {published}. "
            "Refusing to install it."
        )
    say("matches the published release")

    status, bundle, _ = github_get(release_url(version, BUNDLE_NAME))
    if status == 404:
        raise UpdateFailed(
            f"The release of trun {version} from {repo} has no attestation bundle. "
            f"Expected {BUNDLE_NAME} beside SHA256SUMS. Not installed."
        )
    if status >= 400:
        raise UpdateFailed(f"Could not fetch the attestation bundle of trun {version} ({status}).")
    last_check: UpdateFailed | None = None
    matched = False
    for statement, claims in iter_verified_attestations(bundle):
        try:
            check_attestation(statement, claims, digest, repo)
            matched = True
            break
        except UpdateFailed as e:
            last_check = e
    if not matched:
        raise last_check or UpdateFailed("The attestation bundle is not valid.")
    say(f"verified the build attestation of {repo}")

    status, _, _ = github_get(release_url(version, "YANKED"))
    if status == 200:
        raise UpdateFailed(f"The release of trun {version} from {repo} is yanked. Not installed.")
    if status != 404:
        raise UpdateFailed(f"Could not check whether trun {version} is yanked ({status}). Refusing to install.")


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
        with update_lock():
            if job_is_open():
                raise UpdateFailed(DEFERRED)
            if already_installed(version) and os.environ.get(JUST_UPDATED) != version:
                say(f"trun {version} is already installed. Starting again …")
                restarter(version)
                return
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
                try:
                    verify_release(api.server, version, digest, say)
                except UpdateFailed as e:
                    extra = "" if "Not installed." in str(e) or "Update by hand:" in str(e) else f" Update by hand: {by_hand}."
                    raise UpdateFailed(f"{e}{extra}") from None
                verified = "attested-release"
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
            write_stamp(version)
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
                or "did not say where" in text or "still refuses" in text or "not installed" in text \
                or "not a release" in text or "yanked" in text or "attestation" in text:
            done("refused")
        else:
            done("failed")
        raise
