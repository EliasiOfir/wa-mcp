"""Tool logic: resolve the chat, check permissions, act, format compactly."""

from __future__ import annotations

import contextvars
import datetime as dt
import functools
import io
import re
from pathlib import Path

from . import config as C
from .acl import Acl, ChatRef, plain_title
from .ids import chat_link, international, phone_from_jid
from .mac import MAX_TEXT, Mac
from .queue import Queue, compose, item_chat, next_step, utcnow
from .store import MEDIA_TYPES, Chat, Contact, Message, Store, StoreError
from .transcribe import transcribe
from .util import Audit, Budget, clip, cli, excerpt, local_time

SEARCH_EXCERPT = 300
OLD = dt.timedelta(hours=24)  # without a new message, WhatsApp on this Mac may be closed or unlinked


class ToolError(Exception):
    """Shown to Claude as the tool's error."""


def ref(chat: Chat) -> ChatRef:
    return ChatRef(chat.jid, chat.title, chat.phone, chat.lid, chat.unsure_name)


_note: contextvars.ContextVar[dict] = contextvars.ContextVar("note")


def audited(fn):
    """Log every call with its outcome and the chats it touched, including refused and failed calls."""
    @functools.wraps(fn)
    def inner(self, *args, **kwargs):
        note, error = {"chats": []}, None
        _note.set(note)
        try:
            return fn(self, *args, **kwargs)
        except Exception as exc:
            error = type(exc).__name__
            raise
        finally:
            self.audit.log(fn.__name__, ok=error is None, error=error, **note)
    return inner


def between(value: int | None, default: int, top: int) -> int:
    return max(1, min(default if value is None else value, top))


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

    def _phone(self, value: str) -> str | None:
        """A number typed by the user; without a prefix it is taken as already international."""
        return international(value, self.cfg.default_country_code) or phone_from_jid(re.sub(r"\D", "", value))

    def resolve(self, chat: str, perm: str) -> Chat:
        """Find one chat by id:<n>, phone or title. Hidden chats look as if they don't exist."""
        chat = " ".join(str(chat).split())
        chats, want, hits = self._visible(), plain_title(chat), []
        if re.fullmatch(r"id:\d+", chat):
            hits = [c for c in chats if c.pk == int(chat[3:])]
        else:
            if re.fullmatch(r"\+?[\d\s()\-]{7,}", chat) and (phone := self._phone(chat)):
                hits = [c for c in chats if c.phone == phone]
            hits = hits or [c for c in chats if plain_title(c.title) == want] or [c for c in chats if want and want in c.title.casefold()]
        if not hits:
            raise ToolError(f"no chat matches '{chat}'. Use wa_chats to find it.")
        if len(hits) > 1:
            names = "; ".join(f"id:{c.pk} {c.title} ({c.kind}{', ' + c.phone if c.phone else ''})" for c in hits[:8])
            raise ToolError(f"{len(hits)} chats match '{chat}': {names}. Use the id.")
        _note.get({}).update(chats=[hits[0].jid])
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
        return between(n, self.cfg.limits.default_messages, self.cfg.limits.max_messages)

    def _upload(self, path: str | None) -> Path | None:
        if not path:
            return None
        real = self.cfg.media.upload(path)
        if real is None:
            dirs = ", ".join(map(str, self.cfg.media.upload_dirs)) or "none set"
            raise ToolError(f"'{path}' is not a file inside media.upload_dirs ({dirs})")
        return real

    def _line(self, m: Message, title: str, when: str, *, chars: int | None = None, query: str | None = None, with_chat: bool = False) -> str:
        """One message on one line: #id time [chat] sender ↩#reply: [media] text"""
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
        body = excerpt(body, query, SEARCH_EXCERPT) if query else clip(body, chars or self.cfg.limits.max_chars_per_message)
        return f"#{m.pk} {when} {where}{who}{reply}: {tag}{body}".rstrip()

    def _check_text(self, text: str | None) -> str:
        if not text or not text.strip():
            raise ToolError("text is required")
        if len(text) > MAX_TEXT:
            raise ToolError(f"text is longer than {MAX_TEXT} characters")
        return text

    def _draftable(self, chat: str, perm: str) -> Chat:
        c = self.resolve(chat, perm)
        if c.kind == "channel":
            raise ToolError("channels can't take drafts")
        return c

    def _message(self, c: Chat, message_id: int) -> Message:
        found = self.store.messages([c.pk], limit=1, only_id=message_id)
        if not found:
            raise ToolError(f"message {message_id} is not in '{c.title}'")
        return found[0]

    # --- status

    @audited
    def wa_status(self) -> str:
        try:
            missing = self.store.missing()
            if missing:
                return f"Not working: WhatsApp's database layout changed; missing: {', '.join(missing)}. wa-mcp needs an update."
            s, chats = self.store.stats(), self.store.chats()
        except StoreError as exc:
            return f"Not working: {exc}"
        visible = sum(bool(self.acl.perms(ref(c))) for c in chats)
        lines = [f"OK. {visible} chats available. Messages on this Mac run from {local_time(s['oldest'], self.tz)} to {local_time(s['newest'], self.tz)}. "
                 "Older ones may exist only on the phone. New ones arrive only while the WhatsApp app is running."]
        if s["newest"] and utcnow() - s["newest"] > OLD:
            lines.append(f"Warning: nothing new since {local_time(s['newest'], self.tz)}. Check that WhatsApp on the Mac that runs wa-mcp is open and still linked to the phone.")
        lines.append("Drafts: " + ("open in WhatsApp on this Mac, and people also get a link." if self.cfg.drafts.open_on_this_mac
                                   else "links only; nothing opens on the Mac that runs wa-mcp."))
        unused = len(self.acl.unused(map(ref, chats)))
        if unused:
            lines.append(f"Warning: {unused} chat rule(s) in config.yaml match no chat, so they may not hide what was intended. To see them, run: {cli('doctor')}")
        limited = sum(self.acl.limited(ref(c)) for c in chats)
        if limited:
            lines.append(f"Note: {limited} chats are hidden or limited because WhatsApp doesn't say who they are and a rule might be about them. To list them, run: {cli('doctor')}")
        if problem := self.store.people().problem:
            lines.append(f"Warning: contacts are unavailable: {problem}")
        if self.cfg.drafts.open_on_this_mac and (problem := self.queue.job_problem()):
            lines.append(f"Warning: scheduled drafts won't be offered: {problem}")
        return "\n".join(lines)

    # --- reading

    @audited
    def wa_chats(self, query=None, kind=None, unread_only=False, archived=False, limit=50, list_name=None, muted=None) -> str:
        want = " ".join((query or "").split()).casefold()
        phone = self._phone(query) if query and re.fullmatch(r"\+?[\d\s()\-]{7,}", query.strip()) else None
        mutes = self._mutes() if muted is None else self.store.mutes()
        inside = self._list(list_name) if list_name else None
        found = [c for c in self._visible()
                 if (c.archived == archived or (inside is not None and not archived))
                 and (inside is None or c.pk in inside) and (muted is None or (c.pk in mutes) == muted) and (not kind or c.kind == kind) and (not unread_only or c.unread)
                 and (not want or want in c.title.casefold() or want in (c.phone or "") or (phone and c.phone == phone))]
        limit = between(limit, 50, 200)
        out = Budget(self.cfg.limits.response_char_budget)
        for c in found[:limit]:
            unread = " marked-unread" if c.unread < 0 else f" unread:{c.unread}" if c.unread else ""
            number = f" {c.phone}" if c.phone and c.phone != c.title else ""
            perms = self.acl.perms(ref(c))
            special = f" [only {','.join(sorted(perms))}]" if perms != self.acl.default else ""
            if not out.add(f"id:{c.pk} {c.kind} {c.title}{number} last:{local_time(c.last, self.tz)}{unread}{' pinned' if c.pinned else ''}{' muted' if c.pk in mutes else ''}{special}"):
                break
        if len(out.lines) < len(found):
            out.lines.append(f"…{len(found) - len(out.lines)} more. Narrow with query.")
        return out.text() or "No matching chats."

    def _mutes(self) -> dict:
        try:
            return self.store.mutes()
        except StoreError:
            return {}  # only an extra on a chat line; asking for muted chats reports the problem

    def _lists(self) -> list[tuple[str, set[int], int]]:
        """Each list with its visible chats, and how many entries match no known chat."""
        everyone, out = self.store.chats(), []
        by_id = {i: c for c in everyone for i in (c.lid, c.phone and f"{c.phone[1:]}@s.whatsapp.net", c.jid) if i}
        visible = {c.pk for c in everyone if self.acl.perms(ref(c))}
        for name, ids in self.store.lists():
            chats = {by_id[i].pk for i in ids if i in by_id}
            out.append((name, chats & visible, sum(i not in by_id for i in ids)))
        return out

    def _list(self, name: str) -> set[int]:
        found = [chats for title, chats, _ in self._lists() if plain_title(title) == plain_title(name)]
        if not found:
            raise ToolError(f"no list named '{name}'. Use wa_lists to see them.")
        return set().union(*found)

    @audited
    def wa_lists(self) -> str:
        return "\n".join(f"{name}: {len(chats)} chats" + (f" (+{lost} entries that match no chat here)" if lost else "")
                         for name, chats, lost in self._lists()) or "No lists."

    @audited
    def wa_unread(self, include_archived=False, limit=30) -> str:
        chats = self._readable()
        found = [c for c in chats if c.unread and (include_archived or not c.archived)]
        shown = found[:between(limit, 30, 100)]
        last = self.store.last_messages([c.pk for c in shown])
        out, count = Budget(self.cfg.limits.response_char_budget), 0
        for c in shown:
            many = "marked unread" if c.unread < 0 else f"{c.unread} unread"
            m = last.get(c.pk)
            line = f"\n  {self._line(m, c.title, local_time(m.when, self.tz), chars=200)}" if m else ""
            if not out.add(f"id:{c.pk} {c.title} ({c.kind}, {many}){line}"):
                break
            count += 1
        if count < len(found):
            out.lines.append(f"…{len(found) - count} more unread chats.")
        _note.get().update(chats=[c.jid for c in shown[:count]])
        newest = max((c.last for c in chats if c.last), default=None)
        return (out.text() or "Nothing unread.") + f"\n(Newest message on the Mac that runs wa-mcp: {local_time(newest, self.tz)}.)"

    @audited
    def wa_messages(self, chat, limit=None, since=None, until=None, before_id=None, around_id=None) -> str:
        c, n = self.resolve(chat, C.READ), self._limit(limit)
        if around_id is not None:
            if since or until or before_id is not None:
                raise ToolError("use around_id on its own, not with since, until or before_id")
            target = [self._message(c, around_id)]
            older = self.store.messages([c.pk], limit=n // 2 + 1, before_id=around_id)
            newer = self.store.messages([c.pk], limit=n // 2 + 1, after_id=around_id)
            more_older, more_newer = len(older) > n // 2, len(newer) > n // 2
            older, newer = older[-(n // 2):] if n > 1 else [], newer[:n // 2]
            msgs, focus = older + target + newer, len(older)
        else:
            if before_id is not None:
                self._message(c, before_id)  # an id from another chat would page from the wrong place
            msgs = self.store.messages([c.pk], limit=n + 1, before_id=before_id, since=self.parse_time(since),
                                       until=self.parse_time(until, end_of_day=True))
            more_older, more_newer = len(msgs) > n, False
            msgs = msgs[-n:]
            focus = len(msgs) - 1
        _note.get().update(count=len(msgs))
        if not msgs:
            return "No messages on this Mac for that range."

        # Fill the budget from the focus outwards, so a cut never leaves a gap and never drops the focus.
        budget, kept, days = self.cfg.limits.response_char_budget, {}, set()
        for i in sorted(range(len(msgs)), key=lambda i: (abs(i - focus), i)):
            m = msgs[i]
            local = m.when.astimezone(self.tz) if m.when else None
            day = f"{local:%a %d/%m/%Y}" if local else "Unknown date"
            chars = budget if around_id is not None and i == focus else min(self.cfg.limits.max_chars_per_message, budget)
            line = self._line(m, c.title, f"{local:%H:%M}" if local else "?", chars=chars)
            cost = len(line) + 1 + (0 if day in days else len(day) + 1)
            if kept and cost > budget:
                break
            budget -= cost
            days.add(day)
            kept[i] = (day, line)
        first, last = min(kept), max(kept)
        lines, current = [f"{c.title} ({c.kind})"], None
        for i in sorted(kept):
            day, line = kept[i]
            if day != current:
                lines.append(current := day)
            lines.append(line)
        if more_older or first > 0:
            lines.append(f"Older: before_id={msgs[first].pk}")
        if more_newer or last < len(msgs) - 1:
            lines.append(f"Newer: around_id={msgs[last].pk}")
        return "\n".join(lines)

    @audited
    def wa_search(self, query, chat=None, since=None, until=None, from_me=None, limit=None) -> str:
        if not query or not query.strip():
            raise ToolError("query is required")
        query, n = query.strip(), self._limit(limit)
        chats = [self.resolve(chat, C.READ)] if chat else self._readable()
        titles = {c.pk: c.title for c in chats}
        msgs = self.store.messages(list(titles), limit=n + 1, since=self.parse_time(since),
                                   until=self.parse_time(until, end_of_day=True), query=query, from_me=from_me)
        more, msgs = len(msgs) > n, msgs[-n:]
        found = {m.chat_pk for m in msgs}
        _note.get().update(count=len(msgs), chats=[c.jid for c in chats if chat or c.pk in found])
        out = Budget(self.cfg.limits.response_char_budget)
        for m in reversed(msgs):  # newest first
            if not out.add(self._line(m, titles[m.chat_pk], local_time(m.when, self.tz), query=query, with_chat=not chat)):
                more = True
                break
        if more:
            out.lines.append("…more matches. Narrow by chat or dates.")
        return out.text() or "No matches on this Mac."

    @audited
    def wa_chat_info(self, chat) -> str:
        c = self.resolve(chat, C.READ)
        lines = [f"id:{c.pk} {c.title} ({c.kind})", f"jid: {c.jid}"]
        if c.phone:
            lines.append(f"phone: {c.phone}")
        if until := self._mutes().get(c.pk):
            far = until - utcnow() > dt.timedelta(days=366)
            lines.append("muted: always" if far else f"muted until: {local_time(until, self.tz)}")
        try:
            lines.append(f"lists: {', '.join(name for name, chats, _ in self._lists() if c.pk in chats) or 'none'}")
        except StoreError:
            pass  # wa_lists reports the problem
        lines.append(f"your permissions: {', '.join(sorted(self.acl.perms(ref(c))))}")
        if c.kind == "group":
            members = sorted(self.store.members(c.pk), key=lambda m: (not m["admin"], m["name"].casefold()))
            names = ", ".join(m["name"] + (" (admin)" if m["admin"] else "") for m in members)
            lines.append(f"{len(members)} members: {clip(names, 4000)}")
        return "\n".join(lines)

    # --- drafts

    @audited
    def wa_draft(self, chat, text, file=None) -> str:
        text, path = self._check_text(text), self._upload(file)
        c = self._draftable(chat, C.DRAFT)
        here, link = self.cfg.drafts.open_on_this_mac, chat_link(c.phone, text) if c.phone else None
        _note.get().update(prefilled=bool(c.phone), file=bool(path), opened=here)
        if here:
            compose(self.mac, ref(c), text, path)
            out = [f"Opened WhatsApp. Nothing was sent. {next_step(ref(c), path)}"]
            if link:
                out.append(f"To send from another device instead, the user can tap: {link}")
        else:
            out = ["Nothing was opened or sent."]
            if link:
                out.append(f"Give the user this link. It opens '{c.title}' with the text filled in, on whichever device they tap it: {link}")
            else:
                why = "The text is too long for a link" if c.phone else "WhatsApp can't pre-fill this chat"
                out.append(f"{why}. Show the user the text to copy and paste into '{c.title}'.")
            if path:
                out.append(f"A link can't carry a file. {path.name} is on the Mac that runs wa-mcp; the user attaches their own copy on the device they send from.")
        return "\n".join(out)

    def _scheduled(self) -> list[dict]:
        """Waiting drafts for chats that aren't hidden, judged by each chat's current title."""
        items = self.queue.items()
        now = {c.jid: ref(c) for c in self.store.chats()} if items else {}
        return [i for i in items if self.acl.perms(now.get(i["jid"]) or item_chat(i)) and self.acl.perms(item_chat(i))]

    @audited
    def wa_scheduled(self, action, chat=None, text=None, at=None, file=None, id=None) -> str:
        _note.get().update(action=action)
        shown = self._scheduled()
        if action == "list":
            out = Budget(self.cfg.limits.response_char_budget)
            for i in shown:
                if id not in (None, i["id"]):
                    continue
                when = dt.datetime.fromisoformat(i.get("due") or i["at"]).astimezone(self.tz)
                state = " (already opened, kept for 24 h)" if i.get("opened") else " (due, not answered yet)" if i.get("due") else ""
                attached = f" [file {Path(i['file']).name}]" if i["file"] else ""
                if not out.add(f"{i['id']}. {when:%a %d/%m %H:%M} {i['title']}{state}: {clip(i['text'], 200) if id is None else i['text']}{attached}"):
                    break
            return out.text("Cancel some first.") or "No scheduled drafts."
        if action == "cancel":
            if id not in [i["id"] for i in shown] or not self.queue.remove(id):
                raise ToolError("no scheduled draft with that id (see action=list)")
            return f"Scheduled draft {id} cancelled."
        text, path = self._check_text(text), self._upload(file)
        if not chat or not at or len(at) == 10:
            raise ToolError("schedule needs chat, text and at (YYYY-MM-DDTHH:MM)")
        when, c = self.parse_time(at), self._draftable(chat, C.SCHEDULE)
        now, rules = utcnow(), self.cfg.schedule
        if when < now + dt.timedelta(minutes=rules.min_lead_minutes):
            raise ToolError(f"time must be at least {rules.min_lead_minutes} minutes ahead")
        if when > now + dt.timedelta(days=rules.max_days_ahead):
            raise ToolError(f"time must be within {rules.max_days_ahead} days")
        if reason := self.holy(when):
            raise ToolError(reason)
        if not self.cfg.drafts.open_on_this_mac:
            link = chat_link(c.phone, text) if c.phone else None
            return (f"Nothing is scheduled yet: a reminder from wa-mcp would show only on the Mac that runs it. The chat and time are allowed. "
                    f"Add an event to the user's calendar at {when.astimezone(self.tz):%a %d/%m/%Y %H:%M}, titled 'WhatsApp to {c.title}', with an alert at the start. "
                    + (f"Put this link in its description, exactly as given: {link}\nThe user taps it and presses send." if link else
                       "Put the message text in its description. The user copies it into the chat and presses send.")
                    + (f" They attach {path.name} themselves." if path else "")
                    + " If you have no calendar tool, tell the user it is not scheduled.")
        item_id = self.queue.add(ref(c), text, when, path)
        problem = self.queue.job_problem()
        return (f"Scheduled draft {item_id} for '{c.title}' at {when.astimezone(self.tz):%a %d/%m %H:%M}. "
                "It will NOT send by itself: this Mac asks, opens the draft, and you press send. The Mac must be awake."
                + (f"\nWarning: it won't be offered yet, because {problem}." if problem else ""))

    # --- media

    def _media_file(self, c: Chat, message_id) -> tuple[Message, Path]:
        if message_id is None:
            raise ToolError("message_id is required")
        m = self._message(c, message_id)
        path = self.store.media_file(m)
        if path.stat().st_size > self.cfg.media.max_file_mb * 1024 * 1024:
            raise ToolError(f"file is larger than {self.cfg.media.max_file_mb} MB (media.max_file_mb)")
        return m, path

    @audited
    def wa_media(self, action, chat, message_id=None, kind=None, limit=20):
        _note.get().update(action=action)
        c = self.resolve(chat, C.READ)
        if action == "list":
            if kind and kind not in MEDIA_TYPES:
                raise ToolError(f"kind must be one of {sorted(MEDIA_TYPES)}")
            msgs = self.store.messages([c.pk], limit=self._limit(limit), kinds=[kind] if kind else list(MEDIA_TYPES))
            return "\n".join(self._line(m, c.title, local_time(m.when, self.tz), chars=200) + ("" if m.media_path else " (not on this Mac)")
                             for m in reversed(msgs)) or "No media."
        _, path = self._media_file(c, message_id)
        return str(path) if action == "path" else self._jpeg(path)

    def _jpeg(self, path: Path) -> bytes:
        from PIL import Image, ImageOps

        size = (self.cfg.media.image_max_px,) * 2
        try:
            with Image.open(path) as img:
                img.draft("RGB", size)  # lets JPEG decode at a lower resolution, which is much faster
                img = ImageOps.exif_transpose(img)
                img.thumbnail(size)
                buf = io.BytesIO()
                img.convert("RGB").save(buf, "JPEG", quality=80)
                return buf.getvalue()
        except (OSError, ValueError, SyntaxError, Image.DecompressionBombError):
            raise ToolError("not a viewable image; use action=path to get the file") from None

    @audited
    def wa_transcribe(self, chat, message_id, language=None) -> str:
        self.acl.require_cap(C.TRANSCRIBE)
        c = self.resolve(chat, C.READ)
        m, path = self._media_file(c, message_id)
        if m.kind not in ("voice", "video", "document"):
            raise ToolError(f"message {message_id} is a {m.kind}, not a recording")
        if m.duration > self.cfg.media.max_transcribe_minutes * 60:
            raise ToolError(f"recording is longer than {self.cfg.media.max_transcribe_minutes} minutes (media.max_transcribe_minutes)")
        text, lang = self.transcriber(path, self.cfg.media.whisper_model, language)
        return f"[{lang}] {text}" if text else "No speech found."

    # --- contacts

    def _contacts(self) -> list[Contact]:
        people = self.store.people()
        if people.problem:
            raise StoreError(people.problem)
        return people.contacts

    def _contact_hidden(self, c: Contact) -> bool:
        phone = c.phone or self.store.people().phone_by_lid.get(c.lid)
        jid = c.jid or c.lid or (f"{phone[1:]}@s.whatsapp.net" if phone else "@lid")
        return not self.acl.perms(ChatRef(jid, c.name, phone, c.lid))

    @audited
    def wa_contacts(self, action, query=None, phone=None, first_name=None, last_name="") -> str:
        _note.get().update(action=action)
        if action == "search":
            want = " ".join((query or "").split()).casefold()
            if not want:
                raise ToolError("query is required")
            digits = re.sub(r"\D", "", want)
            hits = [c for c in self._contacts() if want in c.name.casefold()
                    or (len(digits) >= 4 and (digits.lstrip("0") in (c.phone or "") or digits in re.sub(r"\D", "", c.raw_phone)))]
            hits = [c for c in hits if not self._contact_hidden(c)]
            more = [f"…{len(hits) - 50} more. Narrow the query."] if len(hits) > 50 else []
            return "\n".join([f"{c.name} {c.phone or c.raw_phone or '(no phone)'}" for c in hits[:50]] + more) or "No matching contacts."
        self.acl.require_cap(C.CONTACTS_ADD)
        first_name, last_name = " ".join((first_name or "").split()), " ".join((last_name or "").split())
        if not phone or not first_name:
            raise ToolError("add needs phone and first_name")
        if first_name.startswith("-") or last_name.startswith("-"):  # osascript would read it as an option
            raise ToolError("names can't start with '-'")
        code, digits = self.cfg.default_country_code, re.sub(r"\D", "", phone)
        number = international(phone, code) or (phone_from_jid(digits) if digits.startswith(code) and len(digits) >= len(code) + 8 else None)
        if not number:
            raise ToolError(f"'{phone}' is not a full phone number; write it with + and the country code")
        existing = next((c for c in self._contacts() if c.phone == number), None)
        if existing:
            raise ToolError(f"{number} is already saved" + ("" if self._contact_hidden(existing) else f" as {existing.name}"))
        self.mac.add_contact(first_name, last_name, number)
        return (f"Added {' '.join(filter(None, [first_name, last_name]))} {number} to Contacts on the Mac that runs wa-mcp. It reaches the phone, and then "
                "WhatsApp, only if both use the same contacts account, such as iCloud. That can take a while, so don't add it again.")
