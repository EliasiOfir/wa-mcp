"""Scheduled drafts: a local list, and the job that offers each one when due.

`wa-mcp due` runs every minute from launchd. It never sends: it asks, then
pre-fills the message box. It needs no access to WhatsApp's data.
"""

from __future__ import annotations

import datetime as dt
import fcntl
import json
import os
from contextlib import contextmanager
from pathlib import Path
from typing import Callable

from . import config as C
from .acl import Acl, ChatRef
from .mac import Mac, MacError
from .util import clip

SNOOZE = dt.timedelta(minutes=10)
KEEP_OPENED = dt.timedelta(hours=24)  # so the text can be recovered if the draft was lost
ASK_FOR = dt.timedelta(minutes=10)  # how long an unanswered dialog stays up (ASK_SCRIPT in mac.py)
STALE = dt.timedelta(minutes=15)  # longer than one unanswered dialog
GAP = dt.timedelta(minutes=3)  # time to send one draft before the next one replaces the clipboard or message box


def utcnow() -> dt.datetime:
    return dt.datetime.now(dt.timezone.utc)


def _iso(value: dt.datetime) -> str:
    return value.astimezone(dt.timezone.utc).isoformat(timespec="seconds")


def _write_private(path: Path, data) -> None:
    tmp = path.with_suffix(".tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(data, fh, ensure_ascii=False)
    os.replace(tmp, path)


class Queue:
    def __init__(self, path: Path):
        self.path = path
        self.status_path = path.with_name("due-status.json")
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    @contextmanager
    def _edit(self):
        """Read, let the caller change, and write back under a lock shared by the server and the job."""
        fd = os.open(self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            data = self._read()
            yield data
            _write_private(self.path, data)

    def _read(self) -> dict:
        try:
            return json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return {"next": 1, "items": []}

    def items(self) -> list[dict]:
        return sorted(self._read()["items"], key=lambda i: i["at"])  # writes replace the file, so this needs no lock

    def get(self, item_id: int) -> dict | None:
        return next((i for i in self.items() if i["id"] == item_id), None)

    def add(self, chat: ChatRef, text: str, at: dt.datetime, file: Path | None) -> int:
        with self._edit() as data:
            item_id = data["next"]
            data["next"] += 1
            data["items"].append({
                "id": item_id, "jid": chat.jid, "title": chat.title, "phone": chat.phone, "lid": chat.lid,
                "text": text, "file": str(file) if file else None, "at": _iso(at), "opened": None, "error": None})
            return item_id

    def remove(self, item_id: int) -> bool:
        with self._edit() as data:
            before = len(data["items"])
            data["items"] = [i for i in data["items"] if i["id"] != item_id]
            return len(data["items"]) < before

    def update(self, item_id: int, **changes: dt.datetime | str | None) -> None:
        with self._edit() as data:
            for i in data["items"]:
                if i["id"] == item_id:
                    i.update({k: _iso(v) if isinstance(v, dt.datetime) else v for k, v in changes.items()})

    # --- health of the background job

    def report(self, error: str | None, now: dt.datetime) -> None:
        _write_private(self.status_path, {"ran": _iso(now), "error": error})

    def job_problem(self, now: dt.datetime | None = None) -> str | None:
        """Why scheduled drafts might not be offered, or None when the job is healthy."""
        try:
            status = json.loads(self.status_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return "the reminder job has not run yet; run scripts/install.sh"
        if status["error"]:
            return f"the reminder job failed; the reason is in {self.status_path}"
        if (now or utcnow()) - dt.datetime.fromisoformat(status["ran"]) > STALE:
            return "the reminder job has stopped; run scripts/install.sh again"
        failed = next((i for i in self.items() if i.get("error")), None)
        return f"draft {failed['id']} could not be offered and will be tried again; the reason is in {self.path}" if failed else None


def item_chat(item: dict) -> ChatRef:
    return ChatRef(item["jid"], item["title"], item["phone"], item.get("lid"))


def next_step(chat: ChatRef, file: Path | None) -> str:
    """What the user does after the draft opens."""
    if chat.phone:
        step = f"The text goes into the message box of '{chat.title}'. Review it and press send."
    else:
        step = f"WhatsApp can't pre-fill this chat, so the text is copied: open '{chat.title}', paste, review and send."
    return step + (f" Drag {file.name} in from the Finder window." if file else "")


def compose(mac: Mac, chat: ChatRef, text: str, file: Path | None) -> None:
    """Put a draft in front of the user. Never sends."""
    if file:
        mac.reveal(file)
    if chat.phone:
        mac.prefill(chat.phone, text)
    else:
        mac.copy(text)
        mac.open_whatsapp()


def run_due(cfg: C.Config, queue: Queue, acl: Acl, holy, mac: Mac, audit, now: Callable[[], dt.datetime] = utcnow) -> None:
    """Offer the due drafts, stopping after one is opened. A failure is stored on its draft and never blocks the others."""
    items, moment = queue.items(), now()
    opened = {i["id"]: dt.datetime.fromisoformat(i["opened"]) for i in items if i.get("opened")}
    for item_id, when in opened.items():
        if moment - when > KEEP_OPENED:
            queue.remove(item_id)
    if any(moment - when < GAP for when in opened.values()):
        return
    for item in items:
        moment, chat = now(), item_chat(item)
        at = dt.datetime.fromisoformat(item["at"])
        if item["id"] in opened or at > moment:
            continue
        if holy(moment) or holy(moment + ASK_FOR):  # wait until Shabbat or Yom Tov is over, and don't let a dialog run into it
            return
        if not acl.can(chat, C.SCHEDULE):
            queue.remove(item["id"])
            audit.log("due", chats=[chat.jid], ok=False, outcome="permission_removed")
            continue
        file = cfg.media.upload(item["file"]) if item["file"] else None
        lost = f"\n\nThe file {Path(item['file']).name} is no longer in the upload folder." if item["file"] and not file else ""
        try:
            due = dt.datetime.fromisoformat(item.get("due") or item["at"])
            answer = mac.ask_due(f"To: {chat.title}\nDue: {due.astimezone(holy.tz):%a %d/%m %H:%M}\n\n"
                                 f"{clip(item['text'], 600)}\n\n{next_step(chat, file)}{lost}")
            if queue.get(item["id"]) is None:  # cancelled while the dialog was open
                continue
            if answer == "Open draft" and not holy(now()):
                compose(mac, chat, item["text"], file)
                queue.update(item["id"], opened=now(), error=None)
            elif answer == "Skip":
                queue.remove(item["id"])
            else:
                answer = "Snooze"
                queue.update(item["id"], at=now() + SNOOZE, due=item.get("due") or item["at"], error=None)
        except MacError as exc:
            queue.update(item["id"], at=now() + SNOOZE, due=item.get("due") or item["at"], error=str(exc))
            queue.report(None, now())
            audit.log("due", chats=[chat.jid], ok=False, outcome="failed")
            continue
        queue.report(None, now())  # several unanswered dialogs in a row take longer than STALE
        audit.log("due", chats=[chat.jid], outcome=answer)
        if answer == "Open draft":
            return
