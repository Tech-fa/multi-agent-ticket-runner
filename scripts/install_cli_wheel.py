#!/usr/bin/env python3
"""Put the trun wheel the image serves into DEST.

When cli/published holds the GitHub release wheel (scripts/release_version.py --write on the Image
workflow), that file is checked against SHA256SUMS and copied. A mismatch fails the image build, so
latest and the version tag are not pushed. When cli/published/.required is present (written by --write
on the Image workflow), a missing staged wheel fails the build instead of building a second one.
Otherwise the wheel is built from CLI, as a local or self-hosted image does.

    python3 scripts/install_cli_wheel.py cli /dist
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("usage: install_cli_wheel.py CLI_DIR DEST")
    cli = Path(sys.argv[1])
    dest = Path(sys.argv[2])
    dest.mkdir(parents=True, exist_ok=True)
    published = cli / "published"
    wheels = sorted(published.glob("trun-*-py3-none-any.whl")) if published.is_dir() else []
    if wheels:
        if len(wheels) != 1:
            raise SystemExit(f"{published} has {len(wheels)} wheels, expected one")
        wheel = wheels[0]
        sums = published / "SHA256SUMS"
        checked = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("check_cli_wheel.py")), str(wheel), str(sums)],
            check=False,
        )
        if checked.returncode != 0:
            raise SystemExit(checked.returncode)
        shutil.copy2(wheel, dest / wheel.name)
        return
    required = (published / ".required").is_file() or (
        (os.environ.get("REQUIRE_PUBLISHED_CLI_WHEEL") or "").strip().lower() in ("1", "true", "yes")
    )
    if required:
        raise SystemExit(
            f"{published} has no published trun wheel. The official image copies the GitHub release "
            "file and does not build a second one."
        )
    subprocess.run(
        [sys.executable, "-m", "pip", "wheel", "--no-deps", "--no-cache-dir", "--wheel-dir", str(dest), str(cli)],
        check=True,
    )


if __name__ == "__main__":
    main()
