"""Read-only access to the WhatsApp Mac app's local databases.

The schema is WhatsApp's own Core Data store and is undocumented, so optional
columns are looked up before use and `missing()` reports what changed.
Databases are opened with mode=ro and query_only. Nothing here can write.
"""

from __future__ import annotations

import datetime as dt
import re
import shutil
import sqlite3
import tempfile
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote

EPOCH = 978307200  # Core Data dates count from 2001-01-01 UTC

KINDS = {
    0: "text", 1: "photo", 2: "video", 3: "voice", 4: "contact", 5: "location", 6: "system",
    7: "link", 8: "document", 10: "system", 11: "gif", 14: "deleted", 15: "sticker",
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
    unread: int  # -1: marked as unread by hand
    last: dt.datetime | None
    archived: bool

    @property
    def kind(self) -> str:
        return jid_kind(self.jid)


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
    media_size: int = 0
    duration: int = 0
    reply_to: int | None = None


def jid_kind(jid: str) -> str:
    if jid.endswith("@g.us"):
        return "group"
    if jid.endswith("@newsletter"):
        return "channel"
    if jid.endswith(("@s.whatsapp.net", "@lid")):
        return "person"
    return "other"


def from_core(value) -> dt.datetime | None:
    return dt.datetime.fromtimestamp(float(value) + EPOCH, dt.timezone.utc) if value else None


def to_core(value: dt.datetime) -> float:
    return value.timestamp() - EPOCH


def phone_from(value: str | None) -> str | None:
    """'972501234567@s.whatsapp.net' or '+972 50-123-4567' -> '+972501234567'."""
    if not value or value.endswith(("@lid", "@g.us", "@newsletter", "@broadcast")):
        return None
    digits = re.sub(r"\D", "", value.split("@")[0].split(":")[0])
    return f"+{digits}" if 7 <= len(digits) <= 15 else None


def quoted_stanza(meta) -> str | None:
    """Id of the quoted message: protobuf field 5 (tag 0x2a) at the start of ZMETADATA."""
    if not isinstance(meta, bytes) or len(meta) < 3 or meta[0] != 0x2A:
        return None
    raw = meta[2:2 + meta[1]]
    if meta[1] > 127 or len(raw) != meta[1]:
        return None
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        return None
    return text if text.isalnum() else None


def _like(text: str) -> str:
    return "%" + re.sub(r"([\\%_])", r"\\\1", text) + "%"


def _marks(values) -> str:
    return ",".join("?" * len(values))


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)

    @contextmanager
    def _open(self, name: str):
        path = self.root / name
        try:
            with open(path, "rb"):
                pass
        except FileNotFoundError:
            raise StoreError(f"{name} not found. Is the WhatsApp Mac app installed and linked to your phone?") from None
        except PermissionError:
            raise StoreError("macOS blocked access to WhatsApp's data. Give Full Disk Access to Claude "
                             "(System Settings > Privacy & Security > Full Disk Access), then restart Claude. "
                             "Run wa_status for the exact program to add if that is not enough.") from None
        tmp = None
        con = None
        try:
            try:
                con = self._connect(path)
            except sqlite3.OperationalError:
                # The live write-ahead log could not be opened read-only: work on a private copy.
                tmp = tempfile.TemporaryDirectory(prefix="wa-mcp-")
                for suffix in ("", "-wal"):
                    src = path.with_name(path.name + suffix)
                    if src.exists():
                        shutil.copyfile(src, Path(tmp.name) / src.name)
                con = self._connect(Path(tmp.name) / path.name, mode="rw")
            yield con
        except sqlite3.DatabaseError as exc:
            raise StoreError(f"could not read {name}: {exc}. Run `wa-mcp doctor` to check the database layout.") from exc
        finally:
            if con is not None:
                con.close()
            if tmp is not None:
                tmp.cleanup()

    @staticmethod
    def _connect(path: Path, mode: str = "ro") -> sqlite3.Connection:
        con = sqlite3.connect(f"file:{quote(str(path))}?mode={mode}", uri=True, timeout=5)
        try:
            con.row_factory = sqlite3.Row
            con.execute("PRAGMA query_only = ON")
            con.execute("SELECT count(*) FROM sqlite_master").fetchone()
        except BaseException:
            con.close()
            raise
        return con

    @staticmethod
    def _cols(con, table: str) -> set[str]:
        return {r["name"] for r in con.execute(f"PRAGMA table_info({table})")}

    def missing(self) -> list[str]:
        """Required tables and columns that this WhatsApp version doesn't have."""
        with self._open("ChatStorage.sqlite") as con:
            out = []
            for table, need in REQUIRED.items():
                have = self._cols(con, table)
                out += [f"{table}.{c}" for c in sorted(need - have)] if have else [table]
            return out

    def stats(self) -> dict:
        with self._open("ChatStorage.sqlite") as con:
            r = con.execute("SELECT count(*) n, min(ZMESSAGEDATE) lo, max(ZMESSAGEDATE) hi FROM ZWAMESSAGE WHERE ZMESSAGEDATE > 0").fetchone()
            chats = con.execute("SELECT count(*) FROM ZWACHATSESSION").fetchone()[0]
            return {"messages": r["n"], "chats": chats, "oldest": from_core(r["lo"]), "newest": from_core(r["hi"])}

    # --- people

    def contacts(self) -> list[dict]:
        """Address book as WhatsApp sees it: name, phone, jid, lid. Empty if unavailable."""
        try:
            with self._open("ContactsV2.sqlite") as con:
                cols = self._cols(con, "ZWAADDRESSBOOKCONTACT")
                if "ZFULLNAME" not in cols:
                    return []
                pick = [c for c in ("ZFULLNAME", "ZPHONENUMBER", "ZWHATSAPPID", "ZLID") if c in cols]
                rows = con.execute(f"SELECT {','.join(pick)} FROM ZWAADDRESSBOOKCONTACT WHERE ZFULLNAME IS NOT NULL")
                out = []
                for r in rows:
                    d = {c: r[c] for c in pick}
                    out.append({"name": d["ZFULLNAME"], "jid": d.get("ZWHATSAPPID"), "lid": d.get("ZLID"),
                                "phone": phone_from(d.get("ZWHATSAPPID")) or phone_from(d.get("ZPHONENUMBER"))})
                return out
        except StoreError:
            return []

    def lid_phones(self) -> dict[str, str]:
        """Private '@lid' ids mapped to phone numbers, where WhatsApp knows them."""
        out = {c["lid"]: c["phone"] for c in self.contacts() if c["lid"] and c["phone"]}
        try:
            with self._open("LID.sqlite") as con:
                phone_cols = [c for c in self._cols(con, "ZWAZACCOUNT") if "PHONE" in c]
                if phone_cols:
                    for r in con.execute("SELECT * FROM ZWAZACCOUNT"):
                        lid = next((v for v in tuple(r) if isinstance(v, str) and v.endswith("@lid")), None)
                        phone = next((p for p in (phone_from(str(r[c])) for c in phone_cols if r[c]) if p), None)
                        if lid and phone:
                            out[lid] = phone
        except StoreError:
            pass
        return out

    # --- chats

    def chats(self) -> list[Chat]:
        lids = self.lid_phones()
        with self._open("ChatStorage.sqlite") as con:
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
            phone = lids.get(jid) or phone_from(jid)
            out.append(Chat(r["Z_PK"], jid, r["ZPARTNERNAME"] or phone or jid, phone, r["ZUNREADCOUNT"] or 0,
                            from_core(r["ZLASTMESSAGEDATE"]), bool(r["archived"])))
        return out

    def members(self, chat_pk: int) -> list[dict]:
        with self._open("ChatStorage.sqlite") as con:
            cols = self._cols(con, "ZWAGROUPMEMBER")
            active = " AND IFNULL(ZISACTIVE,1)=1" if "ZISACTIVE" in cols else ""
            names = self._push_names(con)
            rows = con.execute(f"SELECT * FROM ZWAGROUPMEMBER WHERE ZCHATSESSION=?{active}", (chat_pk,)).fetchall()
            return [{"name": self._member_name(r, names), "admin": bool(r["ZISADMIN"]) if "ZISADMIN" in cols else False} for r in rows]

    def _push_names(self, con) -> dict[str, str]:
        if not {"ZJID", "ZPUSHNAME"} <= self._cols(con, "ZWAPROFILEPUSHNAME"):
            return {}
        return {r["ZJID"]: r["ZPUSHNAME"] for r in con.execute("SELECT ZJID, ZPUSHNAME FROM ZWAPROFILEPUSHNAME") if r["ZPUSHNAME"]}

    @staticmethod
    def _member_name(row, push: dict[str, str]) -> str:
        keys = row.keys()
        for col in ("ZCONTACTNAME", "ZFIRSTNAME"):
            if col in keys and row[col]:
                return row[col]
        jid = row["ZMEMBERJID"] or ""
        return push.get(jid) or phone_from(jid) or jid.split("@")[0] or "?"

    # --- messages

    def messages(self, chat_pks: list[int], *, limit: int, since=None, until=None, before_id: int | None = None,
                 query: str | None = None, kind: str | None = None, from_me: bool | None = None,
                 only_id: int | None = None) -> list[Message]:
        """Newest `limit` matching messages, returned oldest first."""
        if not chat_pks:
            return []
        with self._open("ChatStorage.sqlite") as con:
            mcols, dcols = self._cols(con, "ZWAMESSAGE"), self._cols(con, "ZWAMEDIAITEM")
            has_stanza = "ZSTANZAID" in mcols

            def media(col, alias):
                return f"d.{col} AS {alias}" if col in dcols else f"NULL AS {alias}"

            where, args = [f"m.ZCHATSESSION IN ({_marks(chat_pks)})"], list(chat_pks)

            def add(sql, *values):
                where.append(sql)
                args.extend(values)

            if since:
                add("m.ZMESSAGEDATE >= ?", to_core(since))
            if until:
                add("m.ZMESSAGEDATE < ?", to_core(until))
            if before_id is not None:
                add("(m.ZMESSAGEDATE, m.Z_PK) < (SELECT ZMESSAGEDATE, Z_PK FROM ZWAMESSAGE WHERE Z_PK=?)", before_id)
            if query:
                title = " OR d.ZTITLE LIKE ? ESCAPE '\\'" if "ZTITLE" in dcols else ""
                add(f"(m.ZTEXT LIKE ? ESCAPE '\\'{title})", *[_like(query)] * (2 if title else 1))
            if kind:
                add("m.ZMESSAGETYPE = ?", MEDIA_TYPES[kind])
            if from_me is not None:
                add("m.ZISFROMME = ?", int(from_me))
            if only_id is not None:
                add("m.Z_PK = ?", only_id)
            rows = con.execute(
                f"SELECT m.Z_PK, m.ZCHATSESSION, m.ZISFROMME, m.ZMESSAGEDATE, m.ZMESSAGETYPE, m.ZTEXT, m.ZGROUPMEMBER, "
                f"{media('ZMEDIALOCALPATH', 'path')}, {media('ZTITLE', 'title')}, {media('ZFILESIZE', 'size')}, "
                f"{media('ZMOVIEDURATION', 'duration')}, {media('ZMETADATA', 'meta')} "
                f"FROM ZWAMESSAGE m LEFT JOIN ZWAMEDIAITEM d ON d.Z_PK = m.ZMEDIAITEM "
                f"WHERE {' AND '.join(where)} ORDER BY m.ZMESSAGEDATE DESC, m.Z_PK DESC LIMIT ?", (*args, limit)).fetchall()

            member_ids = sorted({r["ZGROUPMEMBER"] for r in rows if r["ZGROUPMEMBER"]})
            names: dict[int, str] = {}
            if member_ids:
                push = self._push_names(con)
                for g in con.execute(f"SELECT * FROM ZWAGROUPMEMBER WHERE Z_PK IN ({_marks(member_ids)})", member_ids):
                    names[g["Z_PK"]] = self._member_name(g, push)

            out = []
            for r in rows:
                reply = None
                stanza = quoted_stanza(r["meta"]) if has_stanza else None
                if stanza:
                    hit = con.execute("SELECT Z_PK FROM ZWAMESSAGE WHERE ZCHATSESSION=? AND ZSTANZAID=?", (r["ZCHATSESSION"], stanza)).fetchone()
                    reply = hit["Z_PK"] if hit else None
                mtype = r["ZMESSAGETYPE"] or 0
                out.append(Message(
                    r["Z_PK"], r["ZCHATSESSION"], bool(r["ZISFROMME"]), from_core(r["ZMESSAGEDATE"]),
                    KINDS.get(mtype, f"type-{mtype}"), r["ZTEXT"] or "", names.get(r["ZGROUPMEMBER"], ""),
                    r["path"], r["title"] or "", int(r["size"] or 0), int(r["duration"] or 0), reply))
            return out[::-1]

    def media_file(self, msg: Message) -> Path:
        """Local file of a message, confined to WhatsApp's own Message folder."""
        if not msg.media_path:
            raise StoreError("no local file: open the message in WhatsApp once so it downloads to this Mac")
        base = (self.root / "Message").resolve()
        path = (base / msg.media_path.lstrip("/")).resolve()
        if not path.is_relative_to(base):
            raise StoreError("media path is outside WhatsApp's folder")
        if not path.is_file():
            raise StoreError("the file is not on this Mac: open the message in WhatsApp to download it")
        return path
