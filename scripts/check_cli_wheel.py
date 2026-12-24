#!/usr/bin/env python3
"""Fail when a wheel's SHA-256 is not the one in a SHA256SUMS file.

Used after the image is built: take the wheel out of the image and compare it with the GitHub release.
A mismatch must fail the release so a different file is never published under the version tag or latest.

    python3 scripts/check_cli_wheel.py path/to/trun-<version>-py3-none-any.whl path/to/SHA256SUMS
"""

from __future__ import annotations

import hashlib
import sys
from pathlib import Path


def published_sha256(sums: Path, wheel_name: str) -> str:
    for line in sums.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) >= 2 and parts[-1].endswith(wheel_name) and len(parts[0]) == 64:
            return parts[0].lower()
        if len(parts) == 1 and len(parts[0]) == 64:
            return parts[0].lower()
    raise SystemExit(f"{sums} has no SHA-256 for {wheel_name}")


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("usage: check_cli_wheel.py WHEEL SHA256SUMS")
    wheel = Path(sys.argv[1])
    sums = Path(sys.argv[2])
    digest = hashlib.sha256(wheel.read_bytes()).hexdigest()
    expected = published_sha256(sums, wheel.name)
    print(f"wheel     {digest}  {wheel}")
    print(f"published {expected}  {sums}")
    if digest != expected:
        raise SystemExit(
            f"The wheel {wheel.name} does not match the published release "
            f"(wheel {digest}, published {expected})."
        )
    print("matches the published release")


if __name__ == "__main__":
    main()
