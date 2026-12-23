import datetime as dt
import sqlite3

import pytest

from wa_mcp import config as C
from wa_mcp.acl import Acl
from wa_mcp.holy_time import HolyTimeChecker
from wa_mcp.mac import Mac
from wa_mcp.queue import Queue
from wa_mcp.service import Service
from wa_mcp.store import Store, to_core
from wa_mcp.util import Audit

UTC = dt.timezone.utc
T0 = dt.datetime(2026, 12, 21, 7, 0, tzinfo=UTC)  # Monday 09:00 in Jerusalem
STANZA = "3EB0ABCDEF1234567890"  # 20 characters
DANA, MOM, TEAM, LID, GONE, STATUS = 1, 2, 3, 4, 5, 6


def make_db(root):
    """A small copy of the WhatsApp Mac layout, with made-up data."""
    media = root / "Message" / "Media"
    media.mkdir(parents=True)
    from PIL import Image
    Image.new("RGB", (3000, 1500), "red").save(media / "pic.jpg")
    (media / "note.opus").write_bytes(b"opus")
    (root / "secret.txt").write_text("outside")

    con = sqlite3.connect(root / "ChatStorage.sqlite")
    con.executescript("""
      CREATE TABLE ZWACHATSESSION (Z_PK INTEGER PRIMARY KEY, ZCONTACTJID, ZPARTNERNAME, ZLASTMESSAGEDATE, ZUNREADCOUNT, ZARCHIVED, ZREMOVED, ZHIDDEN);
      CREATE TABLE ZWAMESSAGE (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION, ZISFROMME, ZMESSAGEDATE, ZMESSAGETYPE, ZTEXT, ZGROUPMEMBER, ZMEDIAITEM, ZSTANZAID);
      CREATE TABLE ZWAGROUPMEMBER (Z_PK INTEGER PRIMARY KEY, ZCHATSESSION, ZMEMBERJID, ZCONTACTNAME, ZFIRSTNAME, ZISADMIN, ZISACTIVE);
      CREATE TABLE ZWAMEDIAITEM (Z_PK INTEGER PRIMARY KEY, ZMEDIALOCALPATH, ZTITLE, ZFILESIZE, ZMOVIEDURATION, ZMETADATA BLOB);
      CREATE TABLE ZWAPROFILEPUSHNAME (Z_PK INTEGER PRIMARY KEY, ZJID, ZPUSHNAME);
    """)
    t = to_core(T0)
    con.executemany("INSERT INTO ZWACHATSESSION VALUES (?,?,?,?,?,?,?,?)", [
        (DANA, "972501111111@s.whatsapp.net", "Dana Levi", t + 500, 2, 0, 0, 0),
        (MOM, "972502222222@s.whatsapp.net", "Mom", t + 400, 0, 0, 0, 0),
        (TEAM, "123-456@g.us", "Work Team", t + 300, -1, 0, 0, 0),
        (LID, "99887766@lid", "Dana Cohen", t + 200, 0, 1, 0, 0),
        (GONE, "972503333333@s.whatsapp.net", "Removed", t, 0, 0, 1, 0),
        (STATUS, "status@broadcast", "Status", t, 5, 0, 0, 0),
    ])
    con.executemany("INSERT INTO ZWAGROUPMEMBER VALUES (?,?,?,?,?,?,?)", [
        (1, TEAM, "972504444444@s.whatsapp.net", "Yossi", None, 1, 1),
        (2, TEAM, "555@lid", None, None, 0, 1),
        (3, TEAM, "777@lid", "Left Already", None, 0, 0),
    ])
    con.execute("INSERT INTO ZWAPROFILEPUSHNAME VALUES (1,'555@lid','Noa')")
    con.executemany("INSERT INTO ZWAMEDIAITEM VALUES (?,?,?,?,?,?)", [
        (1, "Media/pic.jpg", "our 100% plan", 10, 0, None),
        (2, "Media/note.opus", None, 4, 65, None),
        (3, "../secret.txt", None, 4, 0, None),
        (4, None, None, 0, 0, bytes([0x2A, 20]) + STANZA.encode() + b"\x32\x01x"),
    ])
    con.executemany("INSERT INTO ZWAMESSAGE VALUES (?,?,?,?,?,?,?,?,?)", [
        (10, DANA, 0, t, 0, "Lunch on Tuesday?", None, None, STANZA),
        (11, DANA, 1, t + 60, 0, "Yes, 13:00", None, 4, "S11"),
        (12, DANA, 0, t + 120, 1, None, None, 1, "S12"),
        (13, DANA, 0, t + 180, 3, None, None, 2, "S13"),
        (14, DANA, 0, t + 240, 8, None, None, 3, "S14"),
        (20, MOM, 0, t + 100, 0, "Private lunch", None, None, "S20"),
        (30, TEAM, 0, t + 100, 0, "Deploy at noon", 1, None, "S30"),
        (31, TEAM, 0, t + 110, 0, "ok", 2, None, "S31"),
        (32, TEAM, 0, t + 120, 77, None, 2, None, "S32"),
        (33, TEAM, 0, t + 130, 6, "joined", 2, None, "S33"),
        (40, LID, 0, t + 10, 0, "Hello from a private id", None, None, "S40"),
    ])
    con.commit()
    con.close()

    con = sqlite3.connect(root / "ContactsV2.sqlite")
    con.execute("CREATE TABLE ZWAADDRESSBOOKCONTACT (Z_PK INTEGER PRIMARY KEY, ZFULLNAME, ZPHONENUMBER, ZWHATSAPPID, ZLID)")
    con.executemany("INSERT INTO ZWAADDRESSBOOKCONTACT VALUES (?,?,?,?,?)", [
        (1, "Dana Levi", "050-111-1111", "972501111111@s.whatsapp.net", None),
        (2, "Mom", "+972 50-222-2222", "972502222222@s.whatsapp.net", None)])
    con.commit()
    con.close()


def add_contact_row(root, name, phone=None, jid=None, lid=None):
    con = sqlite3.connect(root / "ContactsV2.sqlite")
    con.execute("INSERT INTO ZWAADDRESSBOOKCONTACT (ZFULLNAME, ZPHONENUMBER, ZWHATSAPPID, ZLID) VALUES (?,?,?,?)", (name, phone, jid, lid))
    con.commit()
    con.close()


class FakeMac(Mac):
    """Real argument building; records commands instead of running them."""

    def __init__(self, answer="Open draft"):
        self.calls, self.answer = [], answer
        super().__init__(run=None)

    def _exec(self, args, *, stdin=None, timeout=30):
        self.calls.append((args, stdin))
        if "display dialog" not in " ".join(args):
            return ""
        if isinstance(self.answer, Exception):
            raise self.answer
        return self.answer


@pytest.fixture
def root(tmp_path):
    d = tmp_path / "wa"
    d.mkdir()
    make_db(d)
    return d


@pytest.fixture
def make(tmp_path, root):
    def _make(rules=(), default=(C.READ, C.DRAFT), **kw):
        cfg = C.Config(whatsapp_dir=root, queue_path=tmp_path / "q" / "scheduled.json", audit_path=tmp_path / "audit.jsonl")
        cfg.acl = C.AclConfig(default=set(default), chats=[C.ChatRule(m, set(p)) for m, p in rules])
        out = tmp_path / "out"
        out.mkdir(exist_ok=True)
        (out / "deck.pdf").write_text("x")
        cfg.media.upload_dirs = [out]
        return Service(cfg, Store(root, cfg.default_country_code), Acl(cfg.acl), Audit(cfg.audit_path), HolyTimeChecker(cfg.schedule),
                       Queue(cfg.queue_path), FakeMac(), **kw)
    return _make
