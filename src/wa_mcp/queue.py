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

from . import config as C
from .acl import Acl, ChatRef
from .mac import Mac, MacError

SNOOZE = dt.timedelta(minutes=10)


class Queue:
    def __init__(self, path: Path):
        self.path = path
        path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)

    @contextmanager
    def _locked(self):
        fd = os.open(self.path.with_suffix(".lock"), os.O_RDWR | os.O_CREAT, 0o600)
        with os.fdopen(fd, "w") as lock:
            fcntl.flock(lock, fcntl.LOCK_EX)
            yield

    def _read(self) -> dict:
        return json.loads(self.path.read_text()) if self.path.exists() else {"next": 1, "items": []}

    def _write(self, data: dict) -> None:
        tmp = self.path.with_suffix(".tmp")
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w") as fh:
            json.dump(data, fh, ensure_ascii=False)
        os.replace(tmp, self.path)

    def items(self) -> list[dict]:
        with self._locked():
            return sorted(self._read()["items"], key=lambda i: i["at"])

    def get(self, item_id: int) -> dict | None:
        return next((i for i in self.items() if i["id"] == item_id), None)

    def add(self, chat: ChatRef, text: str, at: dt.datetime, file: Path | None) -> int:
        with self._locked():
            data = self._read()
            item_id = data["next"]
            data["next"] += 1
            data["items"].append({
                "id": item_id, "jid": chat.jid, "title": chat.title, "phone": chat.phone, "text": text,
                "file": str(file) if file else None, "at": at.astimezone(dt.timezone.utc).isoformat()})
            self._write(data)
            return item_id

    def remove(self, item_id: int) -> bool:
        with self._locked():
            data = self._read()
            keep = [i for i in data["items"] if i["id"] != item_id]
            found = len(keep) < len(data["items"])
            data["items"] = keep
            self._write(data)
            return found

    def postpone(self, item_id: int, at: dt.datetime) -> None:
        with self._locked():
            data = self._read()
            for i in data["items"]:
                if i["id"] == item_id:
                    i["at"] = at.astimezone(dt.timezone.utc).isoformat()
            self._write(data)


def item_chat(item: dict) -> ChatRef:
    return ChatRef(item["jid"], item["title"], item["phone"])


def compose(mac: Mac, chat: ChatRef, text: str, file: Path | None) -> str:
    """Put a draft in front of the user. Returns what they need to do next."""
    if file:
        mac.reveal(file)
    if chat.phone:
        mac.prefill(chat.phone, text)
        done = f"Draft is in the message box of '{chat.title}'. Not sent: review it and press send."
    else:
        mac.copy(text)
        mac.open_whatsapp()
        done = f"Text copied and WhatsApp opened. WhatsApp can't pre-fill this chat: open '{chat.title}', paste, review and send."
    return done + (f" Drag {file.name} in from the Finder window." if file else "")


def run_due(cfg: C.Config, queue: Queue, acl: Acl, holy, mac: Mac, audit, now=lambda: dt.datetime.now(dt.timezone.utc)) -> None:
    for item in queue.items():
        moment = now()
        if dt.datetime.fromisoformat(item["at"]) > moment:
            continue
        if holy(moment):  # the Mac woke up late: wait until Shabbat or Yom Tov is over
            continue
        chat = item_chat(item)
        if not acl.can(chat, C.SCHEDULE):
            queue.remove(item["id"])
            audit.log("due", chat_id=chat.jid, ok=False, outcome="permission_removed")
            continue
        due = dt.datetime.fromisoformat(item["at"]).astimezone(holy.tz)
        answer = mac.ask_due(f"To: {chat.title}\nDue: {due:%a %d/%m %H:%M}\n\n{item['text'][:600]}")
        if queue.get(item["id"]) is None:  # cancelled while the dialog was open
            continue
        if answer == "Open draft" and not holy(now()):
            file = Path(item["file"]) if item["file"] else None
            try:
                compose(mac, chat, item["text"], file if file and file.is_file() else None)
            except MacError:
                queue.postpone(item["id"], now() + SNOOZE)
                audit.log("due", chat_id=chat.jid, ok=False, outcome="open_failed")
                continue
            queue.remove(item["id"])
        elif answer == "Skip":
            queue.remove(item["id"])
        else:
            answer = "Snooze"
            queue.postpone(item["id"], now() + SNOOZE)
        audit.log("due", chat_id=chat.jid, outcome=answer)
