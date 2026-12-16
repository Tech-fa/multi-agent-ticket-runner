"""Pull request checks for a finished ticket, and the rules project skills declare. Port of src/prverify.php."""

from __future__ import annotations

import json
import re
import subprocess
from typing import Any, Callable
from urllib.parse import urlsplit

from .forge import forge_kind, forge_label, forge_pr_url_problems
from .github import exec_lines, gh_parse_pr_url, php_str, php_trim

Lookup = Callable[[str], "dict[str, Any] | None"]


def github_pr_url_problems(urls: list[str]) -> list[str]:
    return forge_pr_url_problems(urls)


def github_only_pr_url_problems(urls: list[str]) -> list[str]:
    """Only GitHub URLs. Kept for callers that need GitHub."""
    problems: list[str] = []
    kept = 0
    for url in urls:
        url = php_trim(str(url))
        if url == "":
            continue
        kept += 1
        if gh_parse_pr_url(url) is None:
            problems.append(url + " is not a GitHub pull request URL (https://github.com/OWNER/REPO/pull/N).")
    if kept == 0:
        problems.append("done requires a pull request URL.")
    return problems


def pull_request_problems(
    urls: list[str],
    command: str,
    lookup: Lookup,
    acceptance_ids: list[str] | None = None,
    requirement_ids: list[str] | None = None,
) -> list[str]:
    """lookup returns {'state': OPEN|MERGED|CLOSED, 'body': text}, or None when the host cannot find the pull request.
    Empty means every URL is a real, not-closed pull request and the command is in a ## Testing section.
    acceptance_ids: work item criteria the body must cover. Empty for a plain ticket."""
    acceptance_ids = acceptance_ids or []
    requirement_ids = requirement_ids or []
    problems = github_pr_url_problems(urls)
    if problems:
        return problems
    bodies: list[str] = []
    for url in urls:
        url = php_trim(str(url))
        if url == "":
            continue
        record = lookup(url)
        state = record.get("state") if isinstance(record, dict) else None
        if not isinstance(state, str) or state == "":
            problems.append(
                url + " could not be read on " + forge_label(forge_kind(url))
                + ". Check that the checkout's origin URL carries a token."
            )
            continue
        if state == "CLOSED":
            problems.append(url + " is closed.")
        bodies.append(php_str(record.get("body")))
    if not problems and not evidence_published(command, bodies):
        problems.append("The pull request body needs a ## Testing section that includes the test command.")
    # Both workitems checks return [] for an empty id list, so they are only imported when needed.
    if not problems and acceptance_ids:
        from .workitems import acceptance_body_problems

        problems = acceptance_body_problems(acceptance_ids, bodies)
    if not problems and requirement_ids:
        from .workitems import requirement_body_problems

        problems = requirement_body_problems(requirement_ids, bodies)
    return problems


def evidence_published(command: str, bodies: list[str]) -> bool:
    """True when a body has a Testing heading and contains the exact command."""
    command = php_trim(command)
    if command == "":
        return False
    for body in bodies:
        body = php_str(body)
        if re.search(r"^## Testing[ \t\r]*$", body, re.M) and command in body:
            return True
    return False


def _unique(values: list[str]) -> list[str]:
    out: list[str] = []
    for value in values:
        value = php_trim(value)
        if value != "" and value not in out:
            out.append(value)
    return out


def declared_pr_sections(skill_bodies: list[str]) -> list[str]:
    """Headings a project's skill documents require in the pull request body. A skill declares one with a line
    `Required pull request section: \\`## Agent helper\\``. Heading text without the `## `."""
    found: list[str] = []
    for body in skill_bodies:
        found += re.findall(
            r"^Required pull request section:\s*`?##\s+([^`\r\n]+?)`?\s*$", php_str(body), re.M | re.I | re.ASCII
        )
    return _unique(found)


def declared_section_problems(headings: list[str], bodies: list[str]) -> list[str]:
    """Each declared heading must be in some body, with at least one line of text under it."""
    problems: list[str] = []
    for heading in headings:
        found = False
        pattern = re.compile(
            r"^##[ \t]+" + re.escape(heading) + r"[ \t\r]*\n(.*?)(?=^##[ \t]|\Z)", re.M | re.S | re.I
        )
        for body in bodies:
            match = pattern.search(php_str(body).replace("\r\n", "\n"))
            if match and php_trim(match.group(1)) != "":
                found = True
                break
        if not found:
            problems.append(
                "The project skill requires a ## " + heading + " section in the pull request body, with content."
            )
    return problems


def pull_request_bodies(urls: list[str], lookup: Lookup) -> list[str]:
    """Bodies of the open pull requests, for checks that run after pull_request_problems passed."""
    bodies: list[str] = []
    for url in urls:
        url = php_trim(str(url))
        if url == "":
            continue
        record = lookup(url)
        bodies.append(php_str(record.get("body")) if isinstance(record, dict) else "")
    return bodies


def declared_build_commands(skill_bodies: list[str]) -> list[str]:
    """Build commands the project skills declare with a line such as
    Required build command: `cd web_backend && npm run build`"""
    found: list[str] = []
    for body in skill_bodies:
        found += re.findall(r"^Required build command:\s*`([^`\r\n]+)`\s*$", body, re.M | re.I | re.ASCII)
    return _unique(found)


def _ascii_lower(value: str) -> str:
    return value.translate(str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz"))


def case_clash_problems(paths: list[str]) -> list[str]:
    """Paths that differ only by letter case. A Mac or Windows disk keeps one of them, so every checkout
    shows the other as changed and finished tickets can no longer be applied. One message per clash."""
    groups: dict[str, dict[str, bool]] = {}
    for path in paths:
        path = php_trim(path)
        if path != "":
            groups.setdefault(_ascii_lower(path), {})[path] = True
    problems: list[str] = []
    for names in groups.values():
        if len(names) > 1:
            problems.append(
                "These files differ only by letter case: " + ", ".join(names.keys())
                + ". Keep one of them and move its content into it."
            )
    return problems


def _git_lines(repo: str, *args: str) -> tuple[int, list[str]]:
    try:
        result = subprocess.run(
            ["git", "-C", repo, *args], capture_output=True, text=True, encoding="utf-8", errors="replace"
        )
    except OSError:
        return 127, []
    return result.returncode, exec_lines(result.stdout)


def tracked_paths(repo: str) -> list[str] | None:
    """Every path tracked at HEAD in repo."""
    code, out = _git_lines(repo, "ls-tree", "-r", "--name-only", "HEAD")
    return out if code == 0 else None


def declared_after_merge_commands(skill_bodies: list[str]) -> list[str]:
    """Commands the project skills declare with a line such as
    After merge command: `cd web_backend && bash check-migrations.sh --apply coding_db`
    They run in the ticket's checkout after its pull request is merged."""
    found: list[str] = []
    for body in skill_bodies:
        found += re.findall(r"^After merge command:\s*`([^`\r\n]+)`\s*$", body, re.M | re.I | re.ASCII)
    return _unique(found)


def declared_browser_check_paths(skill_bodies: list[str]) -> list[str]:
    """Folders whose changes need a browser check, from a project skill line such as
    Required browser check for changes in: `web_dashboard/src/`, `web_backend/src/`"""
    found: list[str] = []
    for body in skill_bodies:
        for line in re.findall(r"^Required browser check for changes in:(.*)$", body, re.M | re.I):
            found += re.findall(r"`([^`\r\n]+)`", line)
    return _unique(found)


def changes_need_browser_check(changed: list[str], prefixes: list[str]) -> bool:
    for file in changed:
        for prefix in prefixes:
            if file.startswith(prefix):
                return True
    return False


def browser_app_page(url: str) -> bool:
    """True for an app page on this machine that is not a sign-in page."""
    try:
        parts = urlsplit(url)
        raw_scheme = url[: len(parts.scheme)]
        host = parts.netloc.rpartition("@")[2]
        if host.startswith("["):
            host = host[: host.find("]") + 1] if "]" in host else host
        else:
            host = host.split(":", 1)[0]
    except ValueError:
        return False
    if raw_scheme not in ("http", "https"):
        return False
    if _ascii_lower(host) not in ("localhost", "127.0.0.1", "[::1]", "::1"):
        return False
    path = _ascii_lower(parts.path or "/")
    return re.match(r"^/(login|signin|sign-in|auth|activate|reset|forgot)", path) is None


def php_json_encode(value: Any) -> str:
    """json_encode() with default flags: slashes and non-ASCII escaped."""
    return json.dumps(value, ensure_ascii=True, separators=(",", ":")).replace("/", "\\/")


_CESCAPES = {"n": "\n", "t": "\t", "r": "\r", "a": "\x07", "v": "\x0b", "b": "\x08", "f": "\x0c"}


def stripcslashes(text: str) -> str:
    """PHP stripcslashes()."""
    out: list[str] = []
    i = 0
    n = len(text)
    while i < n:
        ch = text[i]
        if ch != "\\" or i + 1 >= n:
            out.append(ch)
            i += 1
            continue
        i += 1
        ch = text[i]
        if ch in _CESCAPES:
            out.append(_CESCAPES[ch])
            i += 1
        elif ch == "x" and i + 1 < n and text[i + 1] in "0123456789abcdefABCDEF":
            j = i + 1
            while j < n and j < i + 3 and text[j] in "0123456789abcdefABCDEF":
                j += 1
            out.append(chr(int(text[i + 1:j], 16)))
            i = j
        elif ch in "01234567":
            j = i
            while j < n and j < i + 3 and text[j] in "01234567":
                j += 1
            out.append(chr(int(text[i:j], 8) & 0xFF))
            i = j
        else:
            out.append(ch)
            i += 1
    return "".join(out)


_URL_PATTERNS = [
    re.compile(r"\((https?://[^)\s]+)\)\s*\[selected\]", re.ASCII),
    re.compile(r"Page navigated to (https?://[^\s\"\x5c]+?)[.,]?(?:\s|$)", re.ASCII),
    re.compile(r"RootWebArea \"[^\"\n]*\" url=\"(https?://[^\"\s]+)\"", re.ASCII),
]


def browser_check_evidence(raw: str) -> dict[str, Any]:
    """What the agent's own log shows it did in Chrome (chrome-devtools MCP), read from stream-json events:
    whether it reached an app page past sign-in, read the console, read the network log, and acted on a page."""
    seen: dict[str, Any] = {"page": False, "console": False, "network": False, "acted": False, "pages": []}
    for line in re.split(r"\r\n|[\n\x0b\x0c\r\x85]", raw):
        if "mcpToolCall" not in line or '"completed"' not in line:
            continue
        try:
            event = json.loads(line)
        except ValueError:
            event = None
        call = event.get("tool_call", {}).get("mcpToolCall") if isinstance(event, dict) and isinstance(
            event.get("tool_call"), dict) else None
        if not isinstance(call, dict):
            continue
        args = call.get("args") if isinstance(call.get("args"), dict) else {}
        server_value = args.get("serverIdentifier")
        if server_value is None:
            server_value = args.get("providerIdentifier")
        server = php_str(server_value)
        tool = php_str(args.get("toolName"))
        if tool == "":
            m = re.match(r"chrome-devtools-(.+)$", php_str(args.get("name")))
            if m:
                tool = m.group(1)
                server = "chrome-devtools"
        if server != "chrome-devtools":
            continue
        result = call.get("result", [])
        if result is None:
            result = []
        if not isinstance(result, dict) or result.get("success") is None:
            continue
        success = result["success"]
        is_error = success.get("isError", False) if isinstance(success, dict) else False
        if is_error is True or (isinstance(is_error, str) and is_error in ("True", "true")):
            continue
        content = success.get("content") if isinstance(success, dict) else None
        text = stripcslashes(php_json_encode(content if content is not None else []))
        # Where the call left the page: the selected page in the page list, "Page navigated to URL"
        # after a click, or the url of a page snapshot.
        urls: list[str] = []
        for pattern in _URL_PATTERNS:
            urls += pattern.findall(text)
        for url in urls:
            if browser_app_page(url):
                seen["page"] = True
                if url not in seen["pages"] and len(seen["pages"]) < 20:
                    seen["pages"].append(url)
        inner = args.get("args") if isinstance(args.get("args"), (dict, list)) else []
        if tool in ("list_console_messages", "get_console_message"):
            seen["console"] = True
        if tool in ("list_network_requests", "get_network_request"):
            seen["network"] = True
        if tool in ("click", "fill", "fill_form", "press_key", "drag", "upload_file", "handle_dialog"):
            seen["acted"] = True
        if tool == "evaluate_script":
            script = php_json_encode(inner)
            if re.search(r"__appControl.{0,40}(set_fields|select_option|clicks|document_apply)", script, re.S):
                seen["acted"] = True
    return seen


def browser_check_problems(raw: str, how_to_start: str) -> list[str]:
    """Why the log does not show a browser check; empty when it does."""
    seen = browser_check_evidence(raw)
    missing: list[str] = []
    if not seen["page"]:
        missing.append("opened an app page past the sign-in screen (signed in)")
    if not seen["acted"]:
        missing.append(
            "created or changed something through the page (click, fill, or the agent helper set_fields/select_option/clicks)"
        )
    if not seen["console"]:
        missing.append("read the console (list_console_messages)")
    if not seen["network"]:
        missing.append("read the network requests (list_network_requests)")
    if not missing:
        return []
    return [
        "This ticket changes code that needs a browser check, and your log does not show that you "
        + "; ".join(missing) + ". "
        + "Start the app" + (" (" + how_to_start + ")" if how_to_start != "" else "")
        + ", sign in, create the data you need through the app, "
        + "and test what this ticket changed in Chrome with the chrome-devtools tools. If you cannot, report "
        "need_help; a note in the pull request is not a browser check."
    ]


def declared_app_start_command(skill_bodies: list[str]) -> str:
    """The command that starts a ticket's own app, from ``App start command: `...` `` in a project skill."""
    for body in skill_bodies:
        m = re.search(r"^App start command:\s*`([^`\r\n]+)`\s*$", body, re.M | re.I | re.ASCII)
        if m:
            return php_trim(m.group(1))
    return ""


def declared_cleanup_commands(skill_bodies: list[str]) -> list[str]:
    """Commands run from the project folder when the runner cleans up after a ticket, from
    ``Ticket cleanup command: `...` ``. {key} is replaced with the ticket key, shell-quoted."""
    found: list[str] = []
    for body in skill_bodies:
        found += re.findall(r"^Ticket cleanup command:\s*`([^`\r\n]+)`\s*$", body, re.M | re.I | re.ASCII)
    return _unique(found)


def latest_run_log(raw: str) -> str:
    """The part of an agent log written by its latest run: after the last "[time] KEY started" marker."""
    last = None
    for last in re.finditer(r"^\[[^\]\r\n]+\] \S+ started$", raw, re.M | re.ASCII):
        pass
    return raw[last.start():] if last is not None else raw


def conflict_marker_problems(repo: str) -> list[str]:
    """Committed merge conflict markers in the checkout's HEAD."""
    code, out = _git_lines(repo, "grep", "-n", "-I", "-E", "^(<<<<<<<|>>>>>>>)( |$)", "HEAD", "--", ".")
    if code != 0 or out == []:
        return []
    places = [re.sub(r"^HEAD:", "", line, count=1) for line in out[:10]]
    return [
        "Your branch has merge conflict markers committed: " + "; ".join(places)
        + ". Resolve them (keep both sides where both are right), commit, push, and report again."
    ]
