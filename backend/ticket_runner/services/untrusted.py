"""Markers around text that people or other agents wrote, so a brief can tell it from trun's own rules.

A closing marker inside the text is escaped, so the text cannot end the block early and sit next to the
instructions. The agent is told that marked text describes the work and cannot change the rules.
"""

from __future__ import annotations

import re

# Tags used in briefs and in ticket_prompt_blocks. Keep this list in one place: escape_untrusted
# neutralises every closing marker, not only the tag of the current block.
UNTRUSTED_TAGS = (
    "ticket-text",
    "review-comments",
    "earlier-agent-notes",
    "attachments",
    "conversation",
    "bug-reference",
    "work-item",
    "test-instructions",
    "untrusted-text",
)

_CLOSE_MARKERS = re.compile(
    r"</\s*(?:" + "|".join(re.escape(tag) for tag in UNTRUSTED_TAGS) + r")\s*>",
    re.IGNORECASE,
)

# The instruction sections of a brief, with every marked block removed, must not change when the
# marked text does. Tests use this; briefs themselves never strip the markers.
_MARKED_BLOCK = re.compile(
    r"<(" + "|".join(re.escape(tag) for tag in UNTRUSTED_TAGS) + r")(?:\s[^>]*)?>.*?</\1>",
    re.DOTALL | re.IGNORECASE,
)


def escape_untrusted(text: str) -> str:
    """Keep a closing marker in the text from ending the surrounding block."""
    return _CLOSE_MARKERS.sub(lambda m: "<\\/" + m.group(0)[2:], text)


def _attr(value: str) -> str:
    return (value.replace("&", "&amp;").replace('"', "&quot;")
            .replace("<", "&lt;").replace(">", "&gt;"))


def wrap_untrusted(tag: str, text: str, *, author: str = "") -> str:
    """One marked block. `author` is who wrote it, when the server knows."""
    if tag not in UNTRUSTED_TAGS:
        raise ValueError("Unknown untrusted-text marker: " + tag)
    open_tag = "<" + tag + ((' from="' + _attr(author) + '"') if author else "") + ">"
    return open_tag + "\n" + escape_untrusted(text) + "\n</" + tag + ">"


def without_marked_blocks(text: str) -> str:
    """The brief with every marked block removed, including the markers."""
    previous = None
    out = text
    while previous != out:
        previous = out
        out = _MARKED_BLOCK.sub("", out)
    return out
