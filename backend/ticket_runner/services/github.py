"""GitHub pull requests through the gh CLI. Port of src/github.php.

Also holds a few PHP-semantics helpers (trim, string and int casts, nested lookups) that the
forge, bitbucket, prverify and watchdog ports share.
"""

from __future__ import annotations

import json
import os
import re
import shlex
import subprocess
from contextvars import ContextVar
from typing import Any

from ..config import env_value

# --- PHP helpers -----------------------------------------------------------------------------

_PHP_TRIM = " \t\n\r\0\x0b"


def php_trim(value: str, chars: str = _PHP_TRIM) -> str:
    """PHP trim()."""
    return value.strip(chars)


def php_str(value: Any) -> str:
    """PHP (string) cast for scalars: null and false give '', true gives '1'."""
    if value is None or value is False:
        return ""
    if value is True:
        return "1"
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if isinstance(value, (list, dict)):
        return "Array"
    return str(value)


def php_int(value: Any) -> int:
    """PHP (int) cast: a non-numeric string gives 0, a numeric prefix is kept."""
    if value is None or value is False:
        return 0
    if value is True:
        return 1
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        return int(value)
    if isinstance(value, str):
        m = re.match(r"[ \t\n\r\v\f]*([+-]?\d+(?:\.\d*)?(?:[eE][+-]?\d+)?)", value)
        if not m:
            return 0
        try:
            return int(m.group(1))
        except ValueError:
            return int(float(m.group(1)))
    return 0


def php_float(value: Any) -> float:
    """PHP (float) cast."""
    if isinstance(value, bool):
        return 1.0 if value else 0.0
    if isinstance(value, (int, float)):
        return float(value)
    if isinstance(value, str):
        m = re.match(r"[ \t\n\r\v\f]*([+-]?(?:\d+(?:\.\d*)?|\.\d+)(?:[eE][+-]?\d+)?)", value)
        return float(m.group(1)) if m else 0.0
    return 0.0


def dig(data: Any, *keys: Any) -> Any:
    """PHP `$data['a']['b'] ?? null`: None as soon as a level is missing or not an array."""
    for key in keys:
        if isinstance(data, dict):
            data = data.get(key)
        elif isinstance(data, list) and isinstance(key, int) and 0 <= key < len(data):
            data = data[key]
        else:
            return None
        if data is None:
            return None
    return data


def exec_lines(stdout: str) -> list[str]:
    """The lines PHP exec() collects: split on newlines, trailing whitespace removed from each."""
    if stdout == "":
        return []
    lines = stdout.split("\n")
    if lines and lines[-1] == "":
        lines.pop()
    return [line.rstrip(" \t\n\r\0\x0b") for line in lines]


# --- github.php ------------------------------------------------------------------------------

_REMOTE_PATTERNS = [
    re.compile(r"\Ahttps://(?:[^@/\s]*@)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?\Z", re.ASCII),
    re.compile(r"\Agit@github\.com:([^/\s]+)/([^/\s]+?)(?:\.git)?\Z", re.ASCII),
    re.compile(r"\Assh://(?:git@)?github\.com/([^/\s]+)/([^/\s]+?)(?:\.git)?/?\Z", re.ASCII),
]


def gh_bin() -> str:
    """bootstrap.php gh_bin(): the gh binary from GH_BIN."""
    return env_value("GH_BIN", "gh")


def gh_parse_remote(remote: str) -> list[str] | None:
    """Split a git remote URL into [owner, repo], or None when it is not GitHub."""
    remote = php_trim(remote)
    for pattern in _REMOTE_PATTERNS:
        m = pattern.search(remote)
        if m:
            return [m.group(1), m.group(2)]
    return None


def gh_parse_pr_url(url: str) -> list | None:
    """Split a GitHub pull request URL into [owner, repo, number], or None."""
    m = re.search(r"\Ahttps://github\.com/([^/\s]+)/([^/\s]+)/pull/(\d+)/?\Z", url, re.ASCII)
    if not m:
        return None
    return [m.group(1), m.group(2), int(m.group(3))]


def gh_normalize_state(state: str) -> str:
    """gh prints OPEN, MERGED, or CLOSED."""
    return state.upper()


def gh_pr_create_command(gh: str, base: str, head: str, title: str, body: str, body_file: str) -> list[str]:
    command = [gh, "pr", "create", "--base", base, "--head", head, "--title", title]
    if body_file != "":
        command += ["--body-file", body_file]
    else:
        command += ["--body", body]
    return command


def gh_pr_list_command(gh: str, base: str, head: str) -> list[str]:
    return [gh, "pr", "list", "--base", base, "--head", head, "--state", "open", "--json", "url"]


def gh_pr_merge_command(gh: str, url: str) -> list[str]:
    return [gh, "pr", "merge", url, "--merge"]


def gh_pr_body_command(gh: str, url: str, body: str, body_file: str) -> list[str]:
    command = [gh, "pr", "edit", url]
    if body_file != "":
        command += ["--body-file", body_file]
    else:
        command += ["--body", body]
    return command


def gh_extract_pr_url(stdout: str) -> str:
    m = re.search(r"https://github\.com/[^/\s]+/[^/\s]+/pull/\d+", stdout, re.ASCII)
    if m:
        return m.group(0)
    raise RuntimeError("gh did not return a pull request URL.")


def gh_pr_urls_from_json(stdout: str) -> list[str]:
    try:
        data = json.loads(stdout)
    except ValueError:
        raise RuntimeError("gh did not return JSON.") from None
    if isinstance(data, dict):
        data = list(data.values())
    if not isinstance(data, list):
        raise RuntimeError("gh did not return a list of pull requests.")
    urls: list[str] = []
    for row in data:
        if isinstance(row, dict) and isinstance(row.get("url"), str):
            urls.append(row["url"])
    return urls


def gh_git(directory: str, args: str) -> str | None:
    """Run git in a checkout and return trimmed stdout, or None on failure. args is a fixed git invocation."""
    try:
        result = subprocess.run(
            ["git", "-C", directory, *shlex.split(args)],
            capture_output=True, text=True, encoding="utf-8", errors="replace",
        )
    except OSError:
        return None
    out = exec_lines(result.stdout)
    if result.returncode != 0 or out == []:
        return None
    return php_trim("\n".join(out))


# A token taken from the checkout's origin URL (see forge_with_github_token) wins over GH_TOKEN.
# PHP kept it in $GLOBALS['TICKET_RUNNER_GH_TOKEN'].
gh_token_override: ContextVar[str | None] = ContextVar("gh_token_override", default=None)

_WHITESPACE = re.compile(r"\s", re.ASCII)


def gh_token() -> str:
    """Token from GH_TOKEN. Blank, or any value with whitespace, counts as unset."""
    override = gh_token_override.get()
    if isinstance(override, str) and override != "" and not _WHITESPACE.search(override):
        return override
    if "GH_TOKEN" not in os.environ:
        return ""
    token = php_trim(os.environ["GH_TOKEN"])
    if token == "" or _WHITESPACE.search(token):
        return ""
    return token


def gh_child_env() -> dict[str, str]:
    """Environment for a gh child. A blank GH_TOKEN is removed so it is not sent."""
    clean = dict(os.environ)
    token = gh_token()
    if token == "":
        clean.pop("GH_TOKEN", None)
    else:
        clean["GH_TOKEN"] = token
    return clean


def gh_redact(text: str) -> str:
    from .forge import forge_redact

    token = gh_token()
    if token == "":
        return text
    return forge_redact(text.replace(token, "[token]"))


def gh_run(cwd: str, argv: list[str]) -> dict[str, Any]:
    """Returns {'code', 'stdout', 'stderr'}."""
    try:
        result = subprocess.run(
            argv,
            capture_output=True,
            cwd=None if cwd == "" else cwd,
            env=gh_child_env(),
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except OSError:
        raise RuntimeError("Could not run gh.") from None
    return {"code": result.returncode, "stdout": result.stdout or "", "stderr": result.stderr or ""}


def _byte_prefix(text: str, length: int) -> str:
    """PHP substr($text, 0, $length): bytes, not characters."""
    return text.encode("utf-8")[:length].decode("utf-8", errors="ignore")


def gh_fail(result: dict[str, Any], what: str) -> None:
    stderr = php_trim(str(result.get("stderr", "")))
    detail = stderr if stderr != "" else php_trim(str(result.get("stdout", "")))
    detail = php_trim(_byte_prefix(gh_redact(detail), 300))
    raise RuntimeError(what + (": " + detail if detail != "" else "."))


def gh_create_pr(gh: str, cwd: str, base: str, head: str, title: str, body: str, body_file: str) -> str:
    result = gh_run(cwd, gh_pr_create_command(gh, base, head, title, body, body_file))
    if result["code"] != 0:
        gh_fail(result, "Could not open the pull request")
    return gh_extract_pr_url(result["stdout"])


def gh_list_prs(gh: str, cwd: str, base: str, head: str) -> list[str]:
    result = gh_run(cwd, gh_pr_list_command(gh, base, head))
    if result["code"] != 0:
        gh_fail(result, "Could not list pull requests")
    return gh_pr_urls_from_json(result["stdout"])


def gh_merge_pr(gh: str, cwd: str, url: str) -> None:
    if gh_parse_pr_url(url) is None:
        raise ValueError(url + " is not a GitHub pull request URL.")
    result = gh_run(cwd, gh_pr_merge_command(gh, url))
    if result["code"] != 0:
        gh_fail(result, "Could not merge the pull request")


def gh_update_body(gh: str, cwd: str, url: str, body: str, body_file: str) -> None:
    result = gh_run(cwd, gh_pr_body_command(gh, url, body, body_file))
    if result["code"] != 0:
        gh_fail(result, "Could not update the pull request")


def gh_pr_lookup(gh: str, cwd: str, url: str) -> dict[str, str] | None:
    """{'state', 'body'} or None."""
    if gh_parse_pr_url(url) is None:
        return None
    try:
        result = gh_run(cwd, [gh, "pr", "view", url, "--json", "state,body"])
    except RuntimeError:
        return None
    if result["code"] != 0:
        return None
    try:
        data = json.loads(result["stdout"])
    except ValueError:
        return None
    if not isinstance(data, dict) or not isinstance(data.get("state"), str):
        return None
    return {
        "state": gh_normalize_state(data["state"]),
        "body": php_str(data.get("body", "")),
    }


_GHPR_USAGE = (
    "Usage: pr create --base BRANCH --title TITLE (--body TEXT | --body-file PATH) [--head BRANCH]  |  "
    "pr list --base BRANCH [--head BRANCH]  |  pr body --url URL (--body TEXT | --body-file PATH)"
)


def parse_ghpr_args(argv: list[str]) -> dict[str, str]:
    """Parse ghpr.php arguments: a command, then --name value pairs."""
    command = argv[1] if len(argv) > 1 and argv[1] is not None else ""
    if command not in ("create", "list", "body"):
        raise ValueError(_GHPR_USAGE)
    args = {
        "command": command,
        "base": "",
        "head": "",
        "title": "",
        "body": "",
        "body_file": "",
        "url": "",
    }
    count = len(argv)
    for i in range(2, count, 2):
        name = str(argv[i]).lstrip("-").replace("-", "_")
        if name not in args or name == "command" or i + 1 >= count or argv[i + 1] is None:
            raise ValueError("Bad argument: " + str(argv[i]))
        args[name] = str(argv[i + 1])
    if command == "list" and args["base"] == "":
        raise ValueError("--base is required.")
    if command == "create" and args["base"] == "":
        raise ValueError("--base is required. Always name the base branch.")
    if command == "create" and args["title"] == "":
        raise ValueError("--title is required.")
    if command == "body" and args["url"] == "":
        raise ValueError("--url is required.")
    if command != "list":
        has_body = args["body"] != ""
        has_file = args["body_file"] != ""
        if has_body == has_file:
            raise ValueError("Pass exactly one of --body or --body-file.")
    return args
