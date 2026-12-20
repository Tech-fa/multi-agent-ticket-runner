"""Shared signed-in shell helpers. Port of src/chrome.php.

chrome_begin() and chrome_end() render the PHP page shell (side navigation and project tabs) as HTML.
They are web-only and are not ported: the SPA draws the shell. The two pure helpers it uses for the
project marks are kept so the API can send the same hue and initials.
"""

from __future__ import annotations

import re
import zlib

from ..coerce import trim, upper


def chrome_hue(seed: str) -> int:
    """One of 8 colours for a project mark, from crc32 of its name."""
    return (zlib.crc32(seed.encode()) & 0xFFFFFFFF) % 8


def chrome_initials(name: str) -> str:
    parts = re.split(r"\s+", trim(name), flags=re.ASCII)
    letters = ""
    taken = 0
    for part in parts:
        if part == "":
            continue
        # PHP takes the first byte ($part[0]), which breaks a multibyte letter. Here the whole first
        # character is taken; each part still adds one letter, as in PHP.
        letters += upper(part[0])
        taken += 1
        if taken >= 2:
            break
    return letters if letters != "" else "P"
