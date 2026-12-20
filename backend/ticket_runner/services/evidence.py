"""Test evidence: the test command check, the captured run, and the evidence text (src/evidence.php)."""

from __future__ import annotations

import os
import re
import subprocess
import time
from typing import Callable

from ..config import now_iso
from ..coerce import trim


def text_length(value: str) -> int:
    """mb_strlen: characters, not bytes."""
    return len(value)


def limit_tail(text: str, max_len: int) -> tuple[str, bool]:
    """The last $max bytes of the text, and whether it was trimmed (PHP passes $trimmed by reference)."""
    raw = text.encode("utf-8", "surrogateescape")
    if len(raw) <= max_len:
        return text, False
    return raw[-max_len:].decode("utf-8", "ignore"), True


def test_command_problems(command: str) -> list[str]:
    """Reject a command that does not run a check. The board shows whatever command was accepted."""
    command = trim(command)
    if command == "":
        return ["A test command is required."]
    if "\0" in command:
        return ["The test command is not valid."]
    if len(command.encode("utf-8")) > 500:
        return ["The test command must be 500 characters or fewer."]
    if re.fullmatch(r"(?:true|false|:|exit(?:\s+\d+)?|echo(?:\s+.*)?)", command, re.S | re.A):
        return ["That command does not test the ticket. Run the project tests."]
    return []


def evidence_text(command: str, exit_code: int, stdout: str, stderr: str, captured_at: str | None = None) -> str:
    stdout, trimmed_out = limit_tail(stdout, 16000)
    stderr, trimmed_err = limit_tail(stderr, 4000)
    if trimmed_out:
        stdout = "[truncated]\n" + stdout
    if trimmed_err:
        stderr = "[truncated]\n" + stderr
    when = captured_at if captured_at is not None else now_iso()
    text = f"Command: {command}\nResult: exit {exit_code}\nCaptured: {when}\nOutput:\n{stdout}"
    if trim(stderr) != "":
        text += f"\nStderr:\n{stderr}"
    return text


def evidence_problems(evidence: str) -> list[str]:
    evidence = trim(evidence)
    if evidence == "":
        return ["Testing evidence is required."]
    problems = []
    if not re.search(r"^Command:[ \t]*\S", evidence, re.M | re.A):
        problems.append("Evidence needs a Command: line.")
    if not re.search(r"^Result:[ \t]*exit 0\b", evidence, re.M | re.A):
        problems.append('Evidence needs a Result: line of "exit 0". A failing run cannot be marked done.')
    if not re.search(r"^Output:", evidence, re.M):
        problems.append("Evidence needs an Output: section.")
    return problems


def finish_evidence(command: str, captured: dict) -> str:
    """captured: {code, stdout, stderr}."""
    from ..coerce import to_int, to_str

    text = evidence_text(command, to_int(captured["code"]), to_str(captured["stdout"]), to_str(captured["stderr"]))
    if to_int(captured["code"]) != 0:
        raise RuntimeError("Tests failed.\n" + text)
    problems = evidence_problems(text)
    if problems:
        raise RuntimeError(" ".join(problems))
    return text


def _tail_bytes(data: bytes, over: int, keep: int) -> bytes:
    return data[-keep:] if len(data) > over else data


def capture_command(cwd: str, command: str, timeout_seconds: int, tick: Callable[[], None] | None = None) -> dict:
    """Run $command in $cwd through /bin/sh. Returns the exit code and the tail of both streams."""
    command = trim(command)
    problems = test_command_problems(command)
    if problems:
        raise ValueError(problems[0])
    if not os.path.isdir(cwd):
        raise ValueError("The repo path is not a directory.")
    if timeout_seconds < 1:
        raise ValueError("Timeout must be at least one second.")

    try:
        process = subprocess.Popen(
            ["/bin/sh", "-c", command],
            cwd=cwd,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
    except OSError:
        raise RuntimeError("Could not run the test command.") from None

    started = time.monotonic()
    last_tick = time.monotonic()
    timed_out = False
    out = b""
    err = b""
    while True:
        remaining = timeout_seconds - (time.monotonic() - started)
        if remaining <= 0:
            timed_out = True
            break
        wait = remaining if tick is None else min(remaining, max(0.05, 30 - (time.monotonic() - last_tick)))
        try:
            out, err = process.communicate(timeout=wait)
            break
        except subprocess.TimeoutExpired:
            if tick is not None and time.monotonic() - last_tick >= 30:
                last_tick = time.monotonic()
                tick()
    if timed_out:
        process.terminate()
        try:
            process.wait(timeout=0.2)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        for pipe in (process.stdout, process.stderr):
            if pipe is not None:
                pipe.close()
        raise RuntimeError("The test command timed out after " + str(timeout_seconds) + " seconds.")

    out = _tail_bytes(out, 200000, 16000)
    err = _tail_bytes(err, 80000, 4000)
    code = process.returncode
    if code is None or code < 0:
        code = 1
    return {
        "code": code,
        "stdout": out.decode("utf-8", "replace"),
        "stderr": err.decode("utf-8", "replace"),
    }
