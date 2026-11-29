"""Safe Telegram text helpers."""

from __future__ import annotations

import html
import re

_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")
MAX_MESSAGE = 4000


def escape_html(value: object) -> str:
    return html.escape(str(value), quote=False)


def clean_text(value: object) -> str:
    return _CONTROL_RE.sub("", str(value))


def split_message(text: str, limit: int = MAX_MESSAGE) -> list[str]:
    """Split text on line boundaries without exceeding Telegram's limit."""
    text = clean_text(text)
    if len(text) <= limit:
        return [text] if text else []
    chunks: list[str] = []
    current: list[str] = []
    current_len = 0
    for line in text.splitlines(keepends=True):
        while len(line) > limit:
            if current:
                chunks.append("".join(current).rstrip())
                current, current_len = [], 0
            chunks.append(line[:limit])
            line = line[limit:]
        if current_len + len(line) > limit:
            chunks.append("".join(current).rstrip())
            current, current_len = [], 0
        current.append(line)
        current_len += len(line)
    if current:
        chunks.append("".join(current).rstrip())
    return [chunk for chunk in chunks if chunk]
