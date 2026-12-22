"""Tool logic: resolve the chat, check permissions, act, format compactly."""

from __future__ import annotations

import datetime as dt
import io
import re
import sys
from pathlib import Path

from . import config as C
from .acl import Acl, ChatRef
from .mac import MAX_TEXT, Mac
from .queue import Queue, compose
from .store import MEDIA_TYPES, Chat, Message, Store, StoreError, phone_from
from .transcribe import transcribe
from .util import Audit, Budget, clip, local_time


class ToolError(Exception):
    """Shown to Claude as the tool's error."""


def ref(chat: Chat) -> ChatRef:
    return ChatRef(chat.jid, chat.title, chat.phone)


class Service:
    def __init__(self, cfg: C.Config, store: Store, acl: Acl, audit: Audit, holy, queue: Queue, mac: Mac, transcriber=transcribe):
        self.cfg, self.store, self.acl, self.audit = cfg, store, acl, audit
        self.holy, self.queue, self.mac, self.transcriber = holy, queue, mac, transcriber
        self.tz = holy.tz

    # --- helpers

    def _visible(self) -> list[Chat]:
        return [c for c in self.store.chats() if self.acl.perms(ref(c))]

    def _readable(self) -> list[Chat]:
        return [c for c in self.store.chats() if self.acl.can(ref(c), C.READ)]

    def normalize_phone(self, value: str) -> str:
        value = value.strip()
        digits = re.sub(r"\D", "", value)
        if value.startswith("00"):
            digits = digits[2:]
        elif not value.startswith("+") and digits.startswith("0"):
            digits = self.cfg.default_country_code + digits[1:]
        phone = phone_from("+" + digits)
        if not phone:
            raise ToolError(f"not a phone number: {value}")
        return phone

    def resolve(self, chat: str, perm: str) -> Chat:
        """Find one chat by id:<n>, phone or title. Hidden chats look as if they don't exist."""
        chat = str(chat).strip()
        chats = self._visible()
        if re.fullmatch(r"id:\d+", chat):
            hits = [c for c in chats if c.pk == int(chat[3:])]
        elif re.fullmatch(r"\+?[\d\s()\-]{7,}", chat):
            phone = self.normalize_phone(chat)
            hits = [c for c in chats if c.phone == phone]
        else:
            want = chat.casefold()
            hits = [c for c in chats if c.title.casefold() == want] or [c for c in chats if want and want in c.title.casefold()]
        if not hits:
            raise ToolError(f"no chat matches '{chat}'. Use wa_chats to find it.")
        if len(hits) > 1:
            names = "; ".join(f"id:{c.pk} {c.title} ({c.kind})" for c in hits[:8])
            raise ToolError(f"{len(hits)} chats match '{chat}': {names}. Use the id.")
        self.acl.require(ref(hits[0]), perm)
        return hits[0]

    def parse_time(self, value: str | None, *, end_of_day: bool = False) -> dt.datetime | None:
        if not value:
            return None
        try:
            when = dt.datetime.fromisoformat(value)
        except ValueError:
            raise ToolError(f"bad time '{value}': use YYYY-MM-DD or YYYY-MM-DDTHH:MM") from None
        if len(value) == 10 and end_of_day:
            when += dt.timedelta(days=1)
        return when if when.tzinfo else when.replace(tzinfo=self.tz)

    def _limit(self, n: int | None) -> int:
        return max(1, min(n or self.cfg.limits.default_messages, self.cfg.limits.max_messages))

    def _file(self, path: str | None) -> Path | None:
        if not path:
            return None
        dirs = [d.resolve() for d in self.cfg.media.upload_dirs]
        given = Path(path).expanduser()
        options = [given] if given.is_absolute() else [d / given for d in dirs]
        for option in options:
            real = option.resolve()
            if real.is_file() and any(real.is_relative_to(d) for d in dirs):
                return real
        raise ToolError(f"'{path}' is not a file inside media.upload_dirs ({', '.join(map(str, dirs)) or 'none set'})")

    def _line(self, m: Message, title: str, *, with_chat: bool = False) -> str:
        who = "me" if m.from_me else (m.sender or title)
        where = f"[{title}] " if with_chat else ""
        reply = f" ↩#{m.reply_to}" if m.reply_to else ""
        tag = ""
        if m.kind != "text":
            bits = [m.kind]
            if m.duration:
                bits.append(f"{m.duration // 60}:{m.duration % 60:02d}")
            if m.kind == "document" and m.media_title:
                bits.append(clip(m.media_title, 80))
            tag = f"[{' '.join(bits)}] "
        body = m.text or (m.media_title if m.kind != "document" else "")
        return f"#{m.pk} {local_time(m.when, self.tz)} {where}{who}{reply}: {tag}{clip(body, self.cfg.limits.max_chars_per_message)}".rstrip()

    def _check_text(self, text: str | None) -> str:
        if not text or not text.strip():
            raise ToolError("text is required")
        if len(text) > MAX_TEXT:
            raise ToolError(f"text is longer than {MAX_TEXT} characters")
        return text

    # --- tools

    def wa_status(self) -> str:
        program = Path(sys.executable).resolve()
        try:
            missing = self.store.missing()
            if missing:
                return f"WhatsApp's database layout changed; missing: {', '.join(missing)}. wa-mcp needs an update."
            s = self.store.stats()
        except StoreError as exc:
            return f"Not working: {exc}\nServer program (add this to Full Disk Access if adding Claude is not enough): {program}"
        return (f"OK. {s['chats']} chats and {s['messages']} messages on this Mac, "
                f"from {local_time(s['oldest'], self.tz)} to {local_time(s['newest'], self.tz)}. "
                "Older messages may exist only on the phone. New ones arrive only while the WhatsApp app is running.")

    def wa_chats(self, query=None, kind=None, unread_only=False, archived=False, limit=50) -> str:
        out = Budget(self.cfg.limits.response_char_budget)
        shown = 0
        for c in self._visible():
            if c.archived != archived or (kind and c.kind != kind) or (unread_only and not c.unread):
                continue
            if query and query.casefold() not in c.title.casefold() and query not in (c.phone or ""):
                continue
            if shown >= max(1, min(limit, 200)):
                break
            unread = " marked-unread" if c.unread < 0 else f" unread:{c.unread}" if c.unread else ""
            phone = f" {c.phone}" if c.phone and c.phone != c.title else ""
            if not out.add(f"id:{c.pk} {c.kind} {c.title}{phone} last:{local_time(c.last, self.tz)}{unread} [{','.join(sorted(self.acl.perms(ref(c))))}]"):
                break
            shown += 1
        return out.text("Narrow with query.") or "No matching chats."

    def wa_unread(self, include_archived=False, limit=30) -> str:
        out = Budget(self.cfg.limits.response_char_budget)
        shown = 0
        for c in self._readable():
            if not c.unread or (c.archived and not include_archived):
                continue
            if shown >= max(1, min(limit, 100)):
                break
            last = self.store.messages([c.pk], limit=1)
            count = "marked unread" if c.unread < 0 else f"{c.unread} unread"
            if not out.add(f"id:{c.pk} {c.title} ({c.kind}, {count})" + (f"\n  {self._line(last[0], c.title)}" if last else "")):
                break
            shown += 1
        return out.text("Lower the limit.") or "Nothing unread."

    def wa_messages(self, chat, limit=None, since=None, until=None, before_id=None) -> str:
        c = self.resolve(chat, C.READ)
        msgs = self.store.messages([c.pk], limit=self._limit(limit), since=self.parse_time(since),
                                   until=self.parse_time(until, end_of_day=True), before_id=before_id)
        self.audit.log("wa_messages", chat_id=c.jid, count=len(msgs))
        if not msgs:
            return "No messages on this Mac for that range."
        # Fill the budget from the newest message back, so truncation drops the oldest.
        out = Budget(self.cfg.limits.response_char_budget)
        for m in reversed(msgs):
            if not out.add(self._line(m, c.title)):
                break
        out.lines.reverse()
        first = msgs[len(msgs) - len(out.lines)].pk if out.lines else msgs[-1].pk
        return f"{c.title} ({c.kind})\n" + "\n".join(out.lines) + f"\nOlder: before_id={first}"

    def wa_search(self, query, chat=None, since=None, until=None, from_me=None, limit=None) -> str:
        if not query or not query.strip():
            raise ToolError("query is required")
        chats = [self.resolve(chat, C.READ)] if chat else self._readable()
        titles = {c.pk: c.title for c in chats}
        msgs = self.store.messages(list(titles), limit=self._limit(limit), since=self.parse_time(since),
                                   until=self.parse_time(until, end_of_day=True), query=query.strip(), from_me=from_me)
        self.audit.log("wa_search", chat_id=chats[0].jid if chat else None, count=len(msgs))
        out = Budget(self.cfg.limits.response_char_budget)
        for m in reversed(msgs):  # newest first
            if not out.add(self._line(m, titles[m.chat_pk], with_chat=not chat)):
                break
        return out.text("Narrow by chat or dates.") or "No matches on this Mac."

    def wa_chat_info(self, chat) -> str:
        c = self.resolve(chat, C.READ)
        lines = [f"id:{c.pk} {c.title} ({c.kind})", f"jid: {c.jid}"]
        if c.phone:
            lines.append(f"phone: {c.phone}")
        lines.append(f"your permissions: {', '.join(sorted(self.acl.perms(ref(c))))}")
        if c.kind == "group":
            members = self.store.members(c.pk)
            names = ", ".join(m["name"] + (" (admin)" if m["admin"] else "") for m in members)
            lines.append(f"{len(members)} members: {clip(names, 4000)}")
        return "\n".join(lines)

    def wa_draft(self, chat, text, file=None) -> str:
        text, path = self._check_text(text), self._file(file)
        c = self.resolve(chat, C.DRAFT)
        if c.kind == "channel":
            raise ToolError("channels can't take drafts")
        done = compose(self.mac, ref(c), text, path)
        self.audit.log("wa_draft", chat_id=c.jid, prefilled=bool(c.phone), file=bool(path))
        return done

    def wa_scheduled(self, action, chat=None, text=None, at=None, file=None, id=None) -> str:
        if action == "list":
            out = Budget(self.cfg.limits.response_char_budget)
            for i in self.queue.items():
                if self.acl.perms(ChatRef(i["jid"], i["title"], i["phone"])):
                    when = dt.datetime.fromisoformat(i["at"]).astimezone(self.tz)
                    out.add(f"{i['id']}. {when:%a %d/%m %H:%M} {i['title']}: {clip(i['text'], 200)}" + (f" [file {Path(i['file']).name}]" if i["file"] else ""))
            return out.text() or "No scheduled drafts."
        if action == "cancel":
            if id is None or not self.queue.remove(id):
                raise ToolError("no scheduled draft with that id (see action=list)")
            self.audit.log("wa_scheduled", action="cancel")
            return f"Scheduled draft {id} cancelled."
        text, path, when = self._check_text(text), self._file(file), self.parse_time(at)
        if not chat or not when or len(at) == 10:
            raise ToolError("schedule needs chat, text and at (YYYY-MM-DDTHH:MM)")
        c = self.resolve(chat, C.SCHEDULE)
        if c.kind == "channel":
            raise ToolError("channels can't take drafts")
        now, rules = dt.datetime.now(dt.timezone.utc), self.cfg.schedule
        if when < now + dt.timedelta(minutes=rules.min_lead_minutes):
            raise ToolError(f"time must be at least {rules.min_lead_minutes} minutes ahead")
        if when > now + dt.timedelta(days=rules.max_days_ahead):
            raise ToolError(f"time must be within {rules.max_days_ahead} days")
        reason = self.holy(when)
        if reason:
            raise ToolError(reason)
        item_id = self.queue.add(ref(c), text, when, path)
        self.audit.log("wa_scheduled", chat_id=c.jid, action="schedule")
        return (f"Scheduled draft {item_id} for '{c.title}' at {when.astimezone(self.tz):%a %d/%m %H:%M}. "
                "It will NOT send by itself: this Mac shows a reminder that opens the draft, and you press send. The Mac must be awake.")

    def wa_media(self, action, chat, message_id=None, kind=None, limit=20):
        c = self.resolve(chat, C.READ)
        if action == "list":
            if kind and kind not in MEDIA_TYPES:
                raise ToolError(f"kind must be one of {sorted(MEDIA_TYPES)}")
            kinds = [kind] if kind else list(MEDIA_TYPES)
            n = self._limit(limit)
            found = [m for k in kinds for m in self.store.messages([c.pk], limit=n, kind=k)]
            found.sort(key=lambda m: m.pk, reverse=True)
            return "\n".join(self._line(m, c.title) + ("" if m.media_path else " (not on this Mac)") for m in found[:n]) or "No media."
        path = self._message_file(c, message_id)
        self.audit.log("wa_media", chat_id=c.jid, action=action)
        if action == "path":
            return str(path)
        from PIL import Image, UnidentifiedImageError
        try:
            with Image.open(path) as img:
                img.thumbnail((self.cfg.media.image_max_px,) * 2)
                buf = io.BytesIO()
                img.convert("RGB").save(buf, "JPEG", quality=80)
                return buf.getvalue()
        except (UnidentifiedImageError, OSError):
            raise ToolError("not a viewable image; use action=path to get the file") from None

    def _message_file(self, c: Chat, message_id) -> Path:
        if message_id is None:
            raise ToolError("message_id is required")
        msgs = self.store.messages([c.pk], limit=1, only_id=int(message_id))
        if not msgs:
            raise ToolError(f"message {message_id} is not in '{c.title}'")
        path = self.store.media_file(msgs[0])
        if path.stat().st_size > self.cfg.media.max_file_mb * 1024 * 1024:
            raise ToolError(f"file is larger than {self.cfg.media.max_file_mb} MB (media.max_file_mb)")
        return path

    def wa_transcribe(self, chat, message_id, language=None) -> str:
        self.acl.require_cap(C.TRANSCRIBE)
        c = self.resolve(chat, C.READ)
        text, lang = self.transcriber(self._message_file(c, message_id), self.cfg.media.whisper_model, language)
        self.audit.log("wa_transcribe", chat_id=c.jid)
        return f"[{lang}] {text}" if text else "No speech found."

    def _contact_hidden(self, c: dict) -> bool:
        phone = c["phone"]
        jid = c["jid"] or c["lid"] or (f"{phone[1:]}@s.whatsapp.net" if phone else "@lid")
        return not self.acl.perms(ChatRef(jid, c["name"], phone))

    def wa_contacts(self, action, query=None, phone=None, first_name=None, last_name="") -> str:
        if action == "search":
            want = (query or "").casefold().strip()
            if not want:
                raise ToolError("query is required")
            hits = [c for c in self.store.contacts() if want in c["name"].casefold() or want in (c["phone"] or "")]
            hits = [c for c in hits if not self._contact_hidden(c)]
            return "\n".join(f"{c['name']} {c['phone'] or '(no phone)'}" for c in hits[:50]) or "No matching contacts."
        self.acl.require_cap(C.CONTACTS_ADD)
        if not phone or not first_name:
            raise ToolError("add needs phone and first_name")
        if first_name.startswith("-") or last_name.startswith("-"):  # osascript would read it as an option
            raise ToolError("names can't start with '-'")
        number = self.normalize_phone(phone)
        existing = next((c for c in self.store.contacts() if c["phone"] == number), None)
        if existing:
            raise ToolError(f"{number} is already saved" + ("" if self._contact_hidden(existing) else f" as {existing['name']}"))
        self.mac.add_contact(first_name, last_name, number)
        self.audit.log("wa_contacts", action="add")
        return f"Added {' '.join(filter(None, [first_name, last_name]))} {number} to Mac Contacts. WhatsApp shows the name once your phone syncs contacts."
