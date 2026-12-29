"""Read-only access to the WhatsApp Mac app's local databases.

The schema is WhatsApp's own Core Data store and is undocumented, so optional
columns are looked up before use and `missing()` reports what changed.
Nothing here writes to WhatsApp's folder, not even SQLite's helper files.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
import sqlite3
import sys
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass, field
from pathlib import Path
from urllib.parse import quote

from .ids import international, jid_kind, lid_from, one_line, phone_from_jid
from .util import cli

EPOCH = 978307200  # Core Data dates count from 2001-01-01 UTC
CHATS_DB, CONTACTS_DB, LID_DB = "ChatStorage.sqlite", "ContactsV2.sqlite", "LID.sqlite"
LISTS_DB = "Labels.sqlite"

GROUP_EVENT = 6  # joins, leaves and similar notices: noise for reading, so they are left out
KINDS = {
    0: "text", 1: "photo", 2: "video", 3: "voice", 4: "contact", 5: "location",
    7: "link", 8: "document", 10: "system", 11: "gif", 14: "deleted", 15: "sticker", 46: "poll", 59: "call",
}
MEDIA_TYPES = {"photo": 1, "video": 2, "voice": 3, "document": 8, "gif": 11, "sticker": 15}

REQUIRED = {
    "ZWACHATSESSION": {"Z_PK", "ZCONTACTJID", "ZPARTNERNAME", "ZLASTMESSAGEDATE", "ZUNREADCOUNT"},
    "ZWAMESSAGE": {"Z_PK", "ZCHATSESSION", "ZISFROMME", "ZMESSAGEDATE", "ZMESSAGETYPE", "ZTEXT", "ZGROUPMEMBER", "ZMEDIAITEM"},
    "ZWAGROUPMEMBER": {"Z_PK", "ZCHATSESSION", "ZMEMBERJID"},
    "ZWAMEDIAITEM": {"Z_PK", "ZMEDIALOCALPATH"},
}


class StoreError(Exception):
    """A problem reading WhatsApp's data, worded for the user."""


@dataclass(frozen=True)
class Chat:
    pk: int
    jid: str
    title: str
    phone: str | None
    lid: str | None
    unread: int  # -1: marked as unread by hand
    last: dt.datetime | None
    archived: bool
    unsure_name: bool = False  # contacts couldn't be read, so the title may not be the saved name
    pinned: bool = False

    @property
    def kind(self) -> str:
        return jid_kind(self.jid)


@dataclass(frozen=True)
class Contact:
    name: str
    phone: str | None  # international form, or None when unclear
    raw_phone: str
    jid: str | None
    lid: str | None


@dataclass
class People:
    contacts: list[Contact] = field(default_factory=list)
    problem: str | None = None  # why contacts are unavailable
    phone_by_lid: dict[str, str] = field(default_factory=dict)
    lid_by_phone: dict[str, str] = field(default_factory=dict)
    name_by_id: dict[str, str] = field(default_factory=dict)  # saved name by jid, private id or phone

    def saved_name(self, *ids: str | None) -> str | None:
        return next((self.name_by_id[i] for i in ids if i in self.name_by_id), None)


@dataclass(frozen=True)
class Message:
    pk: int
    chat_pk: int
    from_me: bool
    when: dt.datetime | None
    kind: str
    text: str
    sender: str  # "" for me and for one-to-one chats
    media_path: str | None = None
    media_title: str = ""
    duration: int = 0
    reply_to: int | None = None


def from_core(value) -> dt.datetime | None:
    return dt.datetime.fromtimestamp(float(value) + EPOCH, dt.timezone.utc) if value else None


def last_activity(value) -> tuple[dt.datetime | None, bool]:
    """(date, pinned). WhatsApp appears to keep a pinned chat on top by moving its date 7,000 years ahead."""
    try:
        when = from_core(value)
        if when and when.year >= 9000:
            return when.replace(year=when.year - 7000), True
        return when, False
    except (OverflowError, ValueError):
        return None, False


def to_core(value: dt.datetime) -> float:
    return value.timestamp() - EPOCH


def quoted_stanza(meta) -> str | None:
    """Id of the quoted message: protobuf field 5 (tag 0x2a) at the start of ZMETADATA."""
    if not isinstance(meta, bytes) or len(meta) < 3 or meta[0] != 0x2A or meta[1] > 127:
        return None
    raw = meta[2:2 + meta[1]]
    return raw.decode("ascii") if len(raw) == meta[1] and raw.isalnum() else None


def _like(text: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"


def _marks(values) -> str:
    return ",".join("?" * len(values))


class Store:
    def __init__(self, root: Path, country_code: str = "972"):
        self.root, self.country_code = Path(root), country_code
        self._people: tuple[tuple, People] | None = None

    # --- opening

    @contextmanager
    def _open(self, name: str):
        path = self.root / name
        try:
            with open(path, "rb"):
                pass
        except FileNotFoundError:
            raise StoreError(f"{name} not found. Is the WhatsApp Mac app installed and linked to your phone?") from None
        except PermissionError:
            raise StoreError("macOS blocked access to WhatsApp's data. On the Mac that runs wa-mcp, open System Settings > Privacy & "
                             "Security > Full Disk Access, press +, then Cmd-Shift-G, and add the program below. If macOS offers Choose Folders, "
                             f"choose only {self.root} . Program: "
                             f"{Path(sys.executable).resolve()} . Then quit and reopen Claude. Turning on Claude itself doesn't help, "
                             "because it starts local servers with their own permissions.") from None
        tmp = con = None
        try:
            try:
                con = self._connect(path, self._read_only_options(path))
            except sqlite3.DatabaseError:
                # The live write-ahead log couldn't be read in place: work on a private copy.
                tmp = tempfile.TemporaryDirectory(prefix="wa-mcp-")
                copy = Path(tmp.name) / path.name
                shutil.copyfile(path, copy)
                try:
                    shutil.copyfile(f"{path}-wal", f"{copy}-wal")
                except FileNotFoundError:
                    pass
                con = self._connect(copy, "mode=rw")
            yield con
        except (sqlite3.DatabaseError, OSError) as exc:
            raise StoreError(f"could not read {name}: {exc}. To check the database layout, run: {cli('doctor')}") from exc
        finally:
            if con is not None:
                con.close()
            if tmp is not None:
                tmp.cleanup()

    @staticmethod
    def _read_only_options(path: Path) -> str:
        """Plain mode=ro still creates -wal and -shm files next to the database, so be stricter.

        While WhatsApp runs, both files exist and can be read as they are. When it is closed
        there is no log, and the database can be read as an unchanging file.
        """
        if Path(f"{path}-wal").exists():
            return "mode=ro&readonly_shm=1"
        return "mode=ro&immutable=1"

    @staticmethod
    def _connect(path: Path, options: str) -> sqlite3.Connection:
        con = sqlite3.connect(f"file:{quote(str(path))}?{options}", uri=True, timeout=5)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only = ON")
            con.create_function("wa_has", 2, lambda text, want: want in text.casefold() if isinstance(text, str) else False, deterministic=True)
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except BaseException:
            con.close()
            raise
        return con

    @staticmethod
    def _cols(con, table: str) -> set[str]:
        return {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}

    # --- health

    def missing(self) -> list[str]:
        """Required tables and columns that this WhatsApp version doesn't have."""
        with self._open(CHATS_DB) as con:
            out = []
            for table, need in REQUIRED.items():
                have = self._cols(con, table)
                out += [f"{table}.{c}" for c in sorted(need - have)] if have else [table]
            return out

    def stats(self) -> dict:
        with self._open(CHATS_DB) as con:
            r = con.execute("SELECT count(*) n, min(ZMESSAGEDATE) lo, max(ZMESSAGEDATE) hi FROM ZWAMESSAGE WHERE ZMESSAGEDATE > 0").fetchone()
            return {"messages": r["n"], "oldest": from_core(r["lo"]), "newest": from_core(r["hi"])}

    # --- people

    def people(self) -> People:
        """Contacts and the private-id-to-phone map. Cached until WhatsApp changes either database."""
        stamp = []
        for name in (CONTACTS_DB, LID_DB):
            for suffix in ("", "-wal"):
                try:
                    st = (self.root / (name + suffix)).stat()
                    stamp.append((st.st_mtime_ns, st.st_size))
                except OSError:
                    stamp.append(None)
        cached = self._people
        if cached and cached[0] == tuple(stamp) and not cached[1].problem:
            return cached[1]
        people = self._load_people()
        self._people = (tuple(stamp), people)
        return people

    def _load_people(self) -> People:
        out = People()
        try:
            with self._open(CONTACTS_DB) as con:
                cols = self._cols(con, "ZWAADDRESSBOOKCONTACT")
                if "ZFULLNAME" not in cols:
                    out.problem = "WhatsApp's contacts layout changed (ZWAADDRESSBOOKCONTACT.ZFULLNAME is missing); wa-mcp needs an update."
                else:
                    pick = ", ".join(c if c in cols else f"NULL AS {c}" for c in ("ZFULLNAME", "ZPHONENUMBER", "ZWHATSAPPID", "ZLID"))
                    for r in con.execute(f"SELECT {pick} FROM ZWAADDRESSBOOKCONTACT"):
                        jid, raw = r["ZWHATSAPPID"], str(r["ZPHONENUMBER"] or "")
                        phone = phone_from_jid(jid) or international(raw, self.country_code)
                        lid = lid_from(r["ZLID"]) or (lid_from(jid) if jid and jid.endswith("@lid") else None)
                        if lid and phone:
                            out.phone_by_lid[lid] = phone
                        if r["ZFULLNAME"]:
                            out.contacts.append(Contact(one_line(r["ZFULLNAME"]), phone, one_line(raw), jid, lid))
        except StoreError as exc:
            out.problem = str(exc)
        try:
            with self._open(LID_DB) as con:
                known = {"ZIDENTIFIER", "ZPHONENUMBER"} <= self._cols(con, "ZWAZACCOUNT")
                for r in con.execute("SELECT ZIDENTIFIER, ZPHONENUMBER FROM ZWAZACCOUNT") if known else ():
                    lid, phone = lid_from(r["ZIDENTIFIER"]), phone_from_jid(str(r["ZPHONENUMBER"] or "").lstrip("+"))
                    if lid and phone:
                        out.phone_by_lid[lid] = phone
        except StoreError:
            pass  # optional: without it, some people have no known phone number
        out.lid_by_phone = {phone: lid for lid, phone in out.phone_by_lid.items()}
        for c in out.contacts:
            for i in filter(None, (c.jid, c.lid, c.phone, out.lid_by_phone.get(c.phone))):
                out.name_by_id.setdefault(i, c.name)
        return out

    # --- chats

    def chats(self) -> list[Chat]:
        people = self.people()
        with self._open(CHATS_DB) as con:
            cols = self._cols(con, "ZWACHATSESSION")
            where = " AND ".join(["ZCONTACTJID IS NOT NULL"] + [f"IFNULL({c},0)=0" for c in ("ZREMOVED", "ZHIDDEN") if c in cols])
            archived = "ZARCHIVED" if "ZARCHIVED" in cols else "0"
            rows = con.execute(
                f"SELECT Z_PK, ZCONTACTJID, ZPARTNERNAME, ZUNREADCOUNT, ZLASTMESSAGEDATE, {archived} AS archived "
                f"FROM ZWACHATSESSION WHERE {where} ORDER BY ZLASTMESSAGEDATE DESC").fetchall()
        out = []
        for r in rows:
            jid = r["ZCONTACTJID"]
            if jid_kind(jid) == "other":  # status updates and broadcast lists
                continue
            is_lid = jid.endswith("@lid")
            phone = people.phone_by_lid.get(jid) if is_lid else phone_from_jid(jid)
            lid = jid if is_lid else people.lid_by_phone.get(phone)
            title = one_line(r["ZPARTNERNAME"]) or phone or jid
            if jid_kind(jid) == "person" and (name := people.saved_name(jid, phone, lid)):
                title = name
            elif jid_kind(jid) == "person" and not people.problem and re.search(r"[^\W\d_]", title) and title != jid:
                title = f"~{title.lstrip('~ ')}"  # not a saved contact, so possibly a name they chose
            last, pinned = last_activity(r["ZLASTMESSAGEDATE"])
            out.append(Chat(r["Z_PK"], jid, title, phone, lid,
                            r["ZUNREADCOUNT"] or 0, last, bool(r["archived"]),
                            jid_kind(jid) == "person" and bool(people.problem), pinned))
        return sorted(out, key=lambda c: c.last.timestamp() if c.last else 0, reverse=True)

    def mutes(self) -> dict[int, dt.datetime]:
        """End of the mute by chat, for chats muted now. WhatsApp has two places for it, so the later date counts."""
        now, out = dt.datetime.now(dt.timezone.utc), {}
        with self._open(CHATS_DB) as con:
            found, known = [], False
            if {"ZJID", "ZMUTEDUNTIL"} <= self._cols(con, "ZWACHATPUSHCONFIG"):
                known = True
                found += con.execute("SELECT s.Z_PK, p.ZMUTEDUNTIL FROM ZWACHATPUSHCONFIG p JOIN ZWACHATSESSION s ON s.ZCONTACTJID = p.ZJID").fetchall()
            if {"ZCHATSESSION", "ZMUTEDATE"} <= self._cols(con, "ZWACHATPROPERTIES"):
                known = True
                found += con.execute("SELECT ZCHATSESSION, ZMUTEDATE FROM ZWACHATPROPERTIES WHERE ZCHATSESSION IS NOT NULL").fetchall()
        if not known:
            raise StoreError("WhatsApp's layout for muted chats changed; wa-mcp needs an update")
        for pk, value in found:
            try:
                until = from_core(value)
            except (OverflowError, ValueError):  # beyond the calendar: muted for good
                until = dt.datetime.max.replace(tzinfo=dt.timezone.utc)
            if until and until > max(now, out.get(pk, now)):
                out[pk] = until
        return out

    def lists(self) -> list[tuple[str, set[str]]]:
        """WhatsApp's chat lists in their own order: name, and the ids of the entries in it."""
        with self._open(LISTS_DB) as con:
            label, entry = self._cols(con, "ZWASMBLABEL"), self._cols(con, "ZWASMBLABELEDENTITYPROXY")
            link = None  # Core Data numbers the join table and its columns, so look them up
            for r in con.execute("SELECT name FROM sqlite_master WHERE type='table' AND name LIKE 'Z\\_%' ESCAPE '\\'").fetchall():
                cols = self._cols(con, r["name"])
                ends = [next((c for c in cols if re.fullmatch(rf"Z_\d+{end}", c)), None) for end in ("LABELS", "PROXIES")]
                if all(ends):
                    link = (r["name"], *ends)
            if not {"Z_PK", "ZNAME"} <= label or not {"Z_PK", "ZENTITYKEY", "ZCONTACTJID"} <= entry or not link:
                raise StoreError("WhatsApp's layout for lists changed; wa-mcp needs an update")
            active = "WHERE IFNULL(ZISACTIVE,1)=1" if "ZISACTIVE" in label else ""
            order = "ZORDERINDEX, Z_PK" if "ZORDERINDEX" in label else "Z_PK"
            out = {r["Z_PK"]: (one_line(r["ZNAME"]), set()) for r in
                   con.execute(f"SELECT Z_PK, ZNAME FROM ZWASMBLABEL {active} ORDER BY {order}") if one_line(r["ZNAME"])}
            table, to_label, to_entry = link
            for r in con.execute(f"SELECT j.{to_label} AS label, e.ZENTITYKEY AS k, e.ZCONTACTJID AS c FROM {table} j "
                                 f"JOIN ZWASMBLABELEDENTITYPROXY e ON e.Z_PK = j.{to_entry}"):
                if r["label"] in out and (r["k"] or r["c"]):
                    out[r["label"]][1].add(str(r["k"] or r["c"]))
            return list(out.values())

    def members(self, chat_pk: int) -> list[dict]:
        with self._open(CHATS_DB) as con:
            cols = self._cols(con, "ZWAGROUPMEMBER")
            active = " AND IFNULL(ZISACTIVE,1)=1" if "ZISACTIVE" in cols else ""
            rows = con.execute(f"SELECT * FROM ZWAGROUPMEMBER WHERE ZCHATSESSION=?{active}", (chat_pk,)).fetchall()
            names = self._member_names(con, rows)
            return [{"name": names[r["Z_PK"]], "admin": "ZISADMIN" in cols and bool(r["ZISADMIN"])} for r in rows]

    def _member_names(self, con, rows) -> dict[int, str]:
        """Best name per group member: saved name, then the name they chose (marked ~), then the phone number."""
        people = self.people()
        out, unnamed = {}, {}
        for r in rows:
            keys, jid = r.keys(), r["ZMEMBERJID"] or ""
            name = people.saved_name(jid, phone_from_jid(jid), people.phone_by_lid.get(jid)) or next(
                (one_line(r[c]) for c in ("ZCONTACTNAME", "ZFIRSTNAME") if c in keys and r[c]), "")
            if name:
                out[r["Z_PK"]] = name
            else:
                unnamed[r["Z_PK"]] = jid
        push = {}
        if unnamed and {"ZJID", "ZPUSHNAME"} <= self._cols(con, "ZWAPROFILEPUSHNAME"):
            jids = sorted(set(unnamed.values()))
            for r in con.execute(f"SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME WHERE ZJID IN ({_marks(jids)})", jids):
                push[r["ZJID"]] = one_line(r["ZPUSHNAME"])
        for pk, jid in unnamed.items():
            chosen = f"~{push[jid]}" if push.get(jid) else None
            out[pk] = chosen or phone_from_jid(jid) or people.phone_by_lid.get(jid) or jid.split("@")[0] or "?"
        return out

    # --- messages

    def messages(self, chat_pks: list[int], *, limit: int, since=None, until=None, before_id: int | None = None,
                 after_id: int | None = None, only_id: int | None = None, query: str | None = None,
                 kinds: list[str] | None = None, from_me: bool | None = None) -> list[Message]:
        """Up to `limit` matching messages, oldest first: the newest ones, or the first ones after `after_id`."""
        if not chat_pks:
            return []
        with self._open(CHATS_DB) as con:
            dcols = self._cols(con, "ZWAMEDIAITEM")
            where, args = [f"m.ZCHATSESSION IN ({_marks(chat_pks)})", f"IFNULL(m.ZMESSAGETYPE,0) <> {GROUP_EVENT}"], list(chat_pks)

            def add(sql, *values):
                where.append(sql)
                args.extend(values)

            if since:
                add("m.ZMESSAGEDATE >= ?", to_core(since))
            if until:
                add("m.ZMESSAGEDATE < ?", to_core(until))
            for op, anchor in (("<", before_id), (">", after_id)):
                if anchor is not None:
                    add(f"(m.ZMESSAGEDATE, m.Z_PK) {op} (SELECT ZMESSAGEDATE, Z_PK FROM ZWAMESSAGE WHERE Z_PK=?)", anchor)
            if only_id is not None:
                add("m.Z_PK = ?", only_id)
            if query:
                # LIKE is fast but ignores case only for a-z, so other cased alphabets use Python
                cased = any(ch > "\x7f" and ch.lower() != ch.upper() for ch in query)
                test, want = ("wa_has({}, ?)", query.casefold()) if cased else ("{} LIKE ? ESCAPE '\\'", _like(query))
                fields = ["m.ZTEXT"] + ["d.ZTITLE"] * ("ZTITLE" in dcols)
                add("(" + " OR ".join(map(test.format, fields)) + ")", *[want] * len(fields))
            if kinds:
                add(f"m.ZMESSAGETYPE IN ({_marks(kinds)})", *(MEDIA_TYPES[k] for k in kinds))
            if from_me is not None:
                add("m.ZISFROMME = ?", int(from_me))
            order = "ASC" if after_id is not None else "DESC"
            return self._fetch(con, dcols, " AND ".join(where), args, order, limit)

    def last_messages(self, chat_pks: list[int]) -> dict[int, Message]:
        """The newest message of each chat."""
        with self._open(CHATS_DB) as con:
            dcols = self._cols(con, "ZWAMEDIAITEM")
            out = {}
            for pk in chat_pks:
                for m in self._fetch(con, dcols, f"m.ZCHATSESSION = ? AND IFNULL(m.ZMESSAGETYPE,0) <> {GROUP_EVENT}", [pk], "DESC", 1):
                    out[pk] = m
            return out

    def _fetch(self, con, dcols: set[str], where: str, args: list, order: str, limit: int) -> list[Message]:
        media = ", ".join(f"d.{c}" if c in dcols else f"NULL AS {c}" for c in ("ZMEDIALOCALPATH", "ZTITLE", "ZMOVIEDURATION", "ZMETADATA"))
        rows = con.execute(
            f"SELECT m.Z_PK, m.ZCHATSESSION, m.ZISFROMME, m.ZMESSAGEDATE, m.ZMESSAGETYPE, m.ZTEXT, m.ZGROUPMEMBER, {media} "
            f"FROM ZWAMESSAGE m LEFT JOIN ZWAMEDIAITEM d ON d.Z_PK = m.ZMEDIAITEM "
            f"WHERE {where} ORDER BY m.ZMESSAGEDATE {order}, m.Z_PK {order} LIMIT ?", (*args, limit)).fetchall()
        if order == "DESC":
            rows.reverse()

        member_ids = sorted({r["ZGROUPMEMBER"] for r in rows if r["ZGROUPMEMBER"]})
        names = {}
        if member_ids:
            names = self._member_names(con, con.execute(
                f"SELECT * FROM ZWAGROUPMEMBER WHERE Z_PK IN ({_marks(member_ids)})", member_ids).fetchall())

        quotes = {r["Z_PK"]: (r["ZCHATSESSION"], stanza) for r in rows if (stanza := quoted_stanza(r["ZMETADATA"]))}
        targets = {}
        if quotes and "ZSTANZAID" in self._cols(con, "ZWAMESSAGE"):
            chats, stanzas = (sorted(set(v)) for v in zip(*quotes.values()))
            for r in con.execute(f"SELECT Z_PK, ZCHATSESSION, ZSTANZAID FROM ZWAMESSAGE WHERE ZCHATSESSION IN ({_marks(chats)}) "
                                 f"AND ZSTANZAID IN ({_marks(stanzas)})", (*chats, *stanzas)):
                targets[(r["ZCHATSESSION"], r["ZSTANZAID"])] = r["Z_PK"]

        out = []
        for r in rows:
            mtype = r["ZMESSAGETYPE"] or 0
            out.append(Message(
                r["Z_PK"], r["ZCHATSESSION"], bool(r["ZISFROMME"]), from_core(r["ZMESSAGEDATE"]),
                KINDS.get(mtype, f"type-{mtype}"), r["ZTEXT"] or "", names.get(r["ZGROUPMEMBER"], ""),
                r["ZMEDIALOCALPATH"], one_line(r["ZTITLE"]), int(r["ZMOVIEDURATION"] or 0), targets.get(quotes.get(r["Z_PK"]))))
        return out

    def media_file(self, msg: Message) -> Path:
        """Local file of a message, confined to WhatsApp's own Message folder."""
        if not msg.media_path:
            raise StoreError("no local file: open the message once in WhatsApp on the Mac that runs wa-mcp, so it downloads there")
        base = (self.root / "Message").resolve()
        path = (base / msg.media_path.lstrip("/")).resolve()
        if not path.is_relative_to(base):
            raise StoreError("media path is outside WhatsApp's folder")
        if not path.is_file():
            raise StoreError("the file is not on the Mac that runs wa-mcp: open the message in WhatsApp there to download it")
        return path
