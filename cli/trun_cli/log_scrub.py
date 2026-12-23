"""Remove agent-host workspace paths from lines sent to the shared ticket log."""

from __future__ import annotations

import re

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
_TILDE_PATH = re.compile(r"~(?:/[^\s\"'`,:<>|]+)+")


def scrub_host_paths(text: str) -> str:
    if text == "":
        return text
    text = _HOST_WORKSPACE.sub("", text)
    text = _WIN_TRUN_WORKSPACE.sub("", text)
    text = _TRUN_NOT_WORK.sub("[trun]", text)
    text = _CURSOR.sub("[cursor]", text)
    text = _CURSOR_PROJECT_USER.sub(".cursor/projects/[home]", text)
    text = _HOME_SEGMENT.sub("[home]", text)
    text = _WIN_HOME_SEGMENT.sub("Users\\[home]", text)
    text = _TILDE_PATH.sub("[home]", text)
    return text