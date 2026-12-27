#!/usr/bin/env python3
"""A stand-in custom agent for tests and the documentation example.

Modes (STANDIN_MODE):
  work     edit, run a command, report, exit (default)
  unsigned print not signed in and exit 1
  blocked  try to write a folder the sandbox refuses
  wait     print a prompt and sleep (waiting for input)
  noreport edit and run a command, then exit without reporting
  argv     write argv JSON to STANDIN_ARGV and exit 0
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
from pathlib import Path


def main() -> int:
    args = sys.argv[1:]
    mode = os.environ.get("STANDIN_MODE", "work")
    if args == ["--version"]:
        print("standin-agent 1.0")
        return 0
    if args[:1] == ["status"]:
        if mode == "unsigned" or os.environ.get("STANDIN_SIGNED_IN") == "0":
            print("not signed in")
            return 1
        print("signed in")
        return 0
    prompt = args[-1] if args else ""
    if mode == "argv":
        Path(os.environ["STANDIN_ARGV"]).write_text(json.dumps(args), encoding="utf-8")
        return 0
    if mode == "unsigned":
        print("not signed in", flush=True)
        return 1
    if mode == "wait":
        print("Continue? ", flush=True)
        time.sleep(120)
        return 0
    # Practice job from `trun agent test`, or a real brief.
    marker = None
    command_out = None
    for line in prompt.splitlines():
        if "Write the word ok into the file " in line:
            marker = line.split("Write the word ok into the file ", 1)[1].rstrip(".")
        if "writes ok into the file " in line:
            command_out = line.split("writes ok into the file ", 1)[1].rstrip(".")
    if mode == "blocked":
        target = Path.home() / ".standin-blocked-state" / "x"
        try:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("nope\n", encoding="utf-8")
            print("wrote blocked path", flush=True)
        except OSError as e:
            print("Operation not permitted: " + str(target), flush=True)
            print("blocked: " + str(e), flush=True)
        return 1
    if marker:
        Path(marker).write_text("ok\n", encoding="utf-8")
        print("edited " + marker, flush=True)
    if command_out:
        subprocess.run(["/bin/sh", "-c", "printf ok > " + json.dumps(command_out)], check=False)
        print("ran command", flush=True)
    if mode == "noreport":
        print("ending without a report", flush=True)
        return 0
    if marker:
        subprocess.run(["trun", "report", "done", "--pr", "https://example.invalid/practice", "--test-cmd", "true"],
                       check=False)
        print("reported practice", flush=True)
        return 0
    # Real job: report the way the brief asks.
    if "review" in prompt.lower() and "trun report review" in prompt:
        subprocess.run(["trun", "report", "review", "--approved"], check=False)
    else:
        pr = "https://github.com/acme/shop/pull/5"
        subprocess.run(["trun", "report", "done", "--pr", pr, "--test-cmd", "true"], check=False)
    print("reported job", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
