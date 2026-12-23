"""Audit log and compact text formatting."""

from __future__ import annotations

import datetime as dt
import json
import os
import sys
from pathlib import Path


class Audit:
    """Append-only JSONL: tool, chat ids, outcome. Never message text."""

    MAX_BYTES = 5_000_000  # then the log moves to audit.jsonl.1, replacing the previous one

    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    def log(self, tool: str, *, ok: bool = True, **extra) -> None:
        rec = {"ts": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"), "tool": tool, "ok": ok}
        rec.update({k: v for k, v in extra.items() if v not in (None, [])})
        if self.path.exists() and self.path.stat().st_size > self.MAX_BYTES:
            os.replace(self.path, f"{self.path}.1")
        fd = os.open(self.path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
        with os.fdopen(fd, "a") as fh:
            fh.write(json.dumps(rec, ensure_ascii=False) + "\n")


def cli(command: str) -> str:
    """How to run a wa-mcp command in a terminal: it is not on the PATH."""
    return f"{Path(sys.prefix) / 'bin' / 'wa-mcp'} {command}"


def clip(text: str, limit: int) -> str:
    text = " ".join((text or "").split())
    if len(text) <= limit:
        return text
    return f"{text[:limit]}…[+{len(text) - limit} chars]"


def excerpt(text: str, query: str, width: int) -> str:
    """Up to `width` characters of `text` around the first match of `query`."""
    text, query = " ".join((text or "").split()), " ".join(query.split())
    if len(text) <= width:
        return text
    at = max(0, text.casefold().find(query.casefold()))
    start = max(0, min(at - (width - len(query)) // 2, len(text) - width))
    end = start + width
    return ("…" if start else "") + text[start:end] + ("…" if end < len(text) else "")


class Budget:
    """Stops adding lines once a response reaches its character budget."""

    def __init__(self, limit: int):
        self.limit, self.used, self.lines, self.truncated = limit, 0, [], False

    def add(self, line: str) -> bool:
        if self.used + len(line) + 1 > self.limit:
            self.truncated = True
            return False
        self.lines.append(line)
        self.used += len(line) + 1
        return True

    def text(self, more_hint: str = "") -> str:
        out = "\n".join(self.lines)
        if self.truncated and more_hint:
            out += f"\n…truncated at {self.limit} chars. {more_hint}"
        return out


def local_time(value: dt.datetime | None, tz) -> str:
    if not value:
        return "?"
    local = value.astimezone(tz)
    today = dt.datetime.now(tz).date()
    if local.date() == today:
        return local.strftime("%H:%M")
    if local.year == today.year:
        return local.strftime("%a %d/%m %H:%M")
    return local.strftime("%d/%m/%Y %H:%M")
