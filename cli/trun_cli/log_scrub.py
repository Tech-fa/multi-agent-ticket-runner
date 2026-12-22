"""Remove agent-host workspace paths from lines sent to the shared ticket log."""

from __future__ import annotations

import re

_HOST_WORKSPACE = re.compile(
    r"(?:~(?:/[^\s\"'`,:]+)?|/(?:Users|home)/[^\s\"'`,:]+)/\.trun/work/[^/\s\"'`,:]+/(?:repo/)?",
    re.IGNORECASE,
)


def scrub_host_paths(text: str) -> str:
    if text == "":
        return text
    return _HOST_WORKSPACE.sub("", text)