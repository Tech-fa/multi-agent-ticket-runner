"""Remove agent-host workspace paths and secrets from lines sent to the shared ticket log."""

from __future__ import annotations

import re

REDACTED = "[redacted]"
_SECRET_NAME = re.compile(r"TOKEN|SECRET|PASSWORD|PASSWD|KEY|CREDENTIAL", re.IGNORECASE)
_GITHUB = re.compile(r"\b(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]{20,}|\bgithub_pat_[A-Za-z0-9_]{20,}")
_SK_ANT = re.compile(r"\bsk-ant-[A-Za-z0-9_-]{20,}")
_SK = re.compile(r"\bsk-[A-Za-z0-9_-]{20,}")
_AWS = re.compile(r"\bAKIA[0-9A-Z]{16}\b")
_SLACK = re.compile(r"\bxox[A-Za-z]?-[A-Za-z0-9-]{10,}")
_PEM = re.compile(
    r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*?-----END [A-Z0-9 ]*PRIVATE KEY-----",
    re.DOTALL,
)
_AUTH = re.compile(r'(?i)(Authorization:\s*(?:Bearer|Basic)\s+)[^\s"]+')
_URL_PASS = re.compile(r"([A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:)([^/\s@]+)(@)")
_HOLD_PATTERNS = (
    re.compile(r"(?:ghp|gho|ghu|ghs)_[A-Za-z0-9]*$"),
    re.compile(r"github_pat_[A-Za-z0-9_]*$"),
    re.compile(r"sk-(?:ant-)?[A-Za-z0-9_-]*$"),
    re.compile(r"AKIA[0-9A-Z]*$"),
    re.compile(r"xox[A-Za-z]?-[A-Za-z0-9-]*$"),
    re.compile(r'(?i)Authorization:\s*(?:Bearer|Basic)\s+[^\s"]*$'),
    re.compile(r"[A-Za-z][A-Za-z0-9+.-]*://[^/\s:@]+:[^/\s@]*$"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----.*$", re.DOTALL),
)
_SPAN_PATTERNS = (_GITHUB, _SK_ANT, _SK, _AWS, _SLACK)

_HOST_WORKSPACE = re.compile(
    r"(?:~(?:/[^\s\"'`,:]+)?|/(?:Users|home)/[^\s\"'`,:]+)/\.trun/work/[^/\s\"'`,:]+/(?:repo/)?",
    re.IGNORECASE,
)
_WIN_TRUN_WORKSPACE = re.compile(
    r"(?<![A-Za-z0-9_])[A-Za-z]:\\Users\\[^\\s\"'`,:]+\\.trun\\work\\[^\\s\"'`,:]+\\(?:repo\\)?",
    re.IGNORECASE,
)
_HOME_SEGMENT = re.compile(r"/(?:Users|home)/[^\s\"'`,:<>|/\\]+", re.IGNORECASE)
_WIN_HOME_SEGMENT = re.compile(r"(?<=[A-Za-z]:\\)Users\\[^\s\"'`,:<>|\\]+", re.IGNORECASE)
_TRUN_NOT_WORK = re.compile(
    r"(?:~(?:/[^\s\"'`,:]+)?|/(?:Users|home)/[^\s\"'`,:]+)/\.trun/(?!work(?:/|\s|$))[^\s\"'`,:]*",
    re.IGNORECASE,
)
_CURSOR = re.compile(
    r"(?:~(?:/[^\s\"'`,:]+)?|/(?:Users|home)/[^\s\"'`,:]+)/\.cursor/[^\s\"'`,:]*",
    re.IGNORECASE,
)
_CURSOR_PROJECT_USER = re.compile(r"\.cursor/projects/Users-[^/\s\"'`,:]+", re.IGNORECASE)
_GROK = re.compile(
    r"(?:~(?:/[^\s\"'`,:]+)?|/(?:Users|home)/[^\s\"'`,:]+)/\.grok/[^\s\"'`,:]*",
    re.IGNORECASE,
)
_TILDE_PATH = re.compile(r"~(?:/[^\s\"'`,:<>|]+)+")


def scrub_host_paths(text: str) -> str:
    if text == "":
        return text
    text = _HOST_WORKSPACE.sub("", text)
    text = _WIN_TRUN_WORKSPACE.sub("", text)
    text = _TRUN_NOT_WORK.sub("[trun]", text)
    text = _CURSOR.sub("[cursor]", text)
    text = _CURSOR_PROJECT_USER.sub(".cursor/projects/[home]", text)
    text = _GROK.sub("[grok]", text)
    text = _HOME_SEGMENT.sub("[home]", text)
    text = _WIN_HOME_SEGMENT.sub("Users\\[home]", text)
    text = _TILDE_PATH.sub("[home]", text)
    return text


def looks_secret_env(name: str) -> bool:
    """True when a job environment variable's name looks like it holds a secret."""
    upper = (name or "").upper()
    if upper == "DATABASE_URL" or upper.endswith("_DSN"):
        return True
    return bool(_SECRET_NAME.search(upper))


def secrets_from_env(env: dict | None) -> list[str]:
    """Values of secret-looking job environment variables that are long enough to scrub."""
    found: list[str] = []
    for name, value in (env or {}).items():
        text = str(value or "").strip()
        if looks_secret_env(str(name)) and len(text) >= 8:
            found.append(text)
    return found


def scrub_secrets(text: str) -> str:
    """Replace known secret shapes with [redacted]. Ordinary words and hex commit ids stay."""
    if not text:
        return text
    text = _PEM.sub(REDACTED, text)
    text = _GITHUB.sub(REDACTED, text)
    text = _SK_ANT.sub(REDACTED, text)
    text = _SK.sub(REDACTED, text)
    text = _AWS.sub(REDACTED, text)
    text = _SLACK.sub(REDACTED, text)
    text = _AUTH.sub(r"\1" + REDACTED, text)
    text = _URL_PASS.sub(r"\1" + REDACTED + r"\3", text)
    return text


def _hold_suffix(text: str) -> int:
    """How many trailing characters to keep back: they may be the start of a secret."""
    hold = 0
    for pattern in _HOLD_PATTERNS:
        match = pattern.search(text)
        if match:
            hold = max(hold, len(text) - match.start())
    return hold


def scrub_uploaded_log(text: str, carry: str = "", final: bool = False) -> tuple[str, str]:
    """Scrub one uploaded piece of a log line. `carry` is the unsent tail of the previous piece.
    A secret split across two pieces is held until it is complete, then replaced."""
    combined = (carry or "") + (text or "")
    if combined == "":
        return "", ""
    if final:
        return scrub_secrets(combined), ""
    hold = _hold_suffix(combined)
    if hold:
        emit, held = combined[:-hold], combined[-hold:]
        return scrub_secrets(emit), held
    return scrub_secrets(combined), ""


def redact_split_lines(text: str) -> str:
    """Redact a secret whose halves sit on consecutive lines (two uploaded batches of one line)."""
    if not text or "\n" not in text:
        return text
    lines = text.split("\n")
    for i in range(len(lines) - 1):
        left, right = lines[i], lines[i + 1]
        if left == "" or right == "":
            continue
        joined = left + right
        for pattern in _SPAN_PATTERNS:
            match = pattern.search(joined)
            if match and match.start() < len(left) < match.end():
                lines[i] = left[: match.start()] + REDACTED
                lines[i + 1] = right[match.end() - len(left) :]
                break
    return "\n".join(lines)


def scrub_log_chunk(text: str) -> str:
    return scrub_secrets(redact_split_lines(text))