import os
import sqlite3
import subprocess
import sys

import pytest
from conftest import DANA, LID, TEAM, add_contact_row

from wa_mcp.ids import international, phone_from_jid
from wa_mcp.store import Store, StoreError, quoted_stanza


def test_layout_ok_and_stats(root):
    s = Store(root)
    assert s.missing() == []
    assert s.stats()["messages"] == 11


def test_missing_column_is_reported(root):
    con = sqlite3.connect(root / "ChatStorage.sqlite")
    con.execute("ALTER TABLE ZWAMESSAGE RENAME COLUMN ZTEXT TO ZBODY")
    con.commit()
    con.close()
    assert Store(root).missing() == ["ZWAMESSAGE.ZTEXT"]


def test_optional_tables_and_columns_can_be_absent(root):
    (root / "ContactsV2.sqlite").unlink()
    con = sqlite3.connect(root / "ChatStorage.sqlite")
    con.executescript("DROP TABLE ZWAPROFILEPUSHNAME; ALTER TABLE ZWAMEDIAITEM DROP COLUMN ZMETADATA; ALTER TABLE ZWACHATSESSION DROP COLUMN ZARCHIVED;")
    con.close()
    s = Store(root)
    assert s.chats() and s.messages([DANA], limit=5)


def test_removed_and_status_chats_are_skipped(root):
    assert [c.title for c in Store(root).chats()] == ["Dana Levi", "Mom", "Work Team", "~Dana Cohen"]


def test_database_is_never_writable(root):
    with Store(root)._open("ChatStorage.sqlite") as con:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("DELETE FROM ZWAMESSAGE")


RUNNING_APP = """
import sqlite3, sys
con = sqlite3.connect(sys.argv[1])
con.execute("PRAGMA journal_mode=WAL")
con.execute("INSERT INTO ZWAMESSAGE SELECT 99, ZCHATSESSION, 0, ZMESSAGEDATE+999, 0, 'fresh', NULL, NULL, 'S99' FROM ZWAMESSAGE WHERE Z_PK=10")
con.commit()
print("ready", flush=True)
sys.stdin.read()
"""


def snapshot(root):
    return {p.name: (p.stat().st_size, p.stat().st_mtime_ns) for p in root.iterdir()}


@pytest.fixture
def running_app(root):
    """Another process holding the database open, as WhatsApp does, with its last write only in the log."""
    app = subprocess.Popen([sys.executable, "-c", RUNNING_APP, str(root / "ChatStorage.sqlite")], stdin=subprocess.PIPE, stdout=subprocess.PIPE)
    assert app.stdout.readline().strip() == b"ready"
    yield app
    app.stdin.close()
    app.wait(10)


def test_running_app_is_read_in_place_and_untouched(root, running_app, monkeypatch):
    monkeypatch.setattr("shutil.copyfile", lambda *a: pytest.fail("copied the whole database"))
    before = snapshot(root)
    assert "ChatStorage.sqlite-wal" in before
    assert Store(root).messages([DANA], limit=1)[0].text == "fresh"
    assert snapshot(root) == before


def test_closed_app_leaves_no_files_behind(root, running_app):
    running_app.stdin.close()
    running_app.wait(10)
    before = snapshot(root)
    assert "ChatStorage.sqlite-wal" not in before
    assert Store(root).messages([DANA], limit=1)[0].text == "fresh"
    assert snapshot(root) == before


def test_log_without_its_index_is_read_from_a_copy(root, running_app):
    running_app.kill()
    running_app.wait(10)
    os.unlink(root / "ChatStorage.sqlite-shm")
    before = snapshot(root)
    assert Store(root).messages([DANA], limit=1)[0].text == "fresh"
    assert snapshot(root) == before


def test_missing_app(tmp_path):
    with pytest.raises(StoreError, match="installed"):
        Store(tmp_path).chats()


def test_damaged_database_is_a_clear_error(root):
    (root / "ChatStorage.sqlite").write_bytes(b"not a database" * 100)
    with pytest.raises(StoreError, match="could not read"):
        Store(root).stats()


def test_reply_sender_and_unknown_type(root):
    s = Store(root)
    assert next(m for m in s.messages([DANA], limit=9) if m.pk == 11).reply_to == 10
    team = s.messages([TEAM], limit=9)
    assert [m.sender for m in team] == ["Yossi", "~Noa", "~Noa"]
    assert team[-1].kind == "type-77"  # and the later "joined" notice is left out
    assert [m["name"] for m in s.members(TEAM)] == ["Yossi", "~Noa"]


def test_paging(root):
    s = Store(root)
    assert [m.pk for m in s.messages([DANA], limit=2)] == [13, 14]
    assert [m.pk for m in s.messages([DANA], limit=2, before_id=13)] == [11, 12]
    assert [m.pk for m in s.messages([DANA], limit=2, after_id=10)] == [11, 12]
    assert {k: m.pk for k, m in s.last_messages([DANA, TEAM]).items()} == {DANA: 14, TEAM: 32}


def test_like_wildcards_are_literal(root):
    s = Store(root)
    assert [m.pk for m in s.messages([DANA], limit=9, query="100%")] == [12]
    assert s.messages([DANA], limit=9, query="%") and not s.messages([DANA], limit=9, query="L_nch")


@pytest.mark.parametrize("value,phone", [
    ("972501234567@s.whatsapp.net", "+972501234567"), ("972501234567:12@s.whatsapp.net", "+972501234567"),
    ("99887766554@lid", None), ("123-456@g.us", None), (None, None), ("12", None), ("0501234567", None)])
def test_phone_from_jid(value, phone):
    assert phone_from_jid(value) == phone


@pytest.mark.parametrize("value,phone", [
    ("+972 50-123-4567", "+972501234567"), ("00972501234567", "+972501234567"), ("050-123-4567", "+972501234567"),
    ("501234567", None), ("", None), (None, None)])
def test_international(value, phone):
    assert international(value, "972") == phone


def test_private_id_gets_its_phone_from_a_local_number(root):
    add_contact_row(root, "Dana Cohen", "050-555-5555", lid="99887766@lid")
    chat = next(c for c in Store(root).chats() if c.pk == LID)
    assert (chat.phone, chat.lid) == ("+972505555555", "99887766@lid")


@pytest.mark.parametrize("identifier,number", [("99887766@lid", "972505555555"), ("99887766", "+972505555555"), ("99887766:0@lid", "972505555555@s.whatsapp.net")])
def test_private_id_gets_its_phone_from_the_lid_database(root, identifier, number):
    con = sqlite3.connect(root / "LID.sqlite")
    con.execute("CREATE TABLE ZWAZACCOUNT (Z_PK INTEGER PRIMARY KEY, ZIDENTIFIER, ZPHONENUMBER)")
    con.execute("INSERT INTO ZWAZACCOUNT VALUES (1, ?, ?)", (identifier, number))
    con.commit()
    con.close()
    assert next(c for c in Store(root).chats() if c.pk == LID).phone == "+972505555555"


def test_people_are_cached_until_the_file_changes(root, monkeypatch):
    s = Store(root)
    loads = []
    real = s._load_people
    monkeypatch.setattr(s, "_load_people", lambda: loads.append(1) or real())
    s.chats(), s.chats()
    assert len(loads) == 1
    add_contact_row(root, "New", "+972500000000")
    assert "New" in [c.name for c in s.people().contacts] and len(loads) == 2


def test_search_ignores_case_in_every_alphabet(root):
    con = sqlite3.connect(root / "ChatStorage.sqlite")
    con.execute("UPDATE ZWAMESSAGE SET ZTEXT='Привет, Élan' WHERE Z_PK=10")
    con.execute("UPDATE ZWAMESSAGE SET ZTEXT='פגישה מחר' WHERE Z_PK=11")
    con.commit()
    con.close()
    s = Store(root)
    for query, pk in (("привет", 10), ("ÉLAN", 10), ("פגישה", 11), ("TUESDAY", None)):
        assert [m.pk for m in s.messages([DANA], limit=9, query=query)] == ([pk] if pk else [])


def test_unsaved_people_are_marked(root):
    con = sqlite3.connect(root / "ChatStorage.sqlite")
    con.execute("UPDATE ZWACHATSESSION SET ZPARTNERNAME='+972 50-333-3333', ZREMOVED=0 WHERE Z_PK=5")
    con.commit()
    con.close()
    s = Store(root)
    assert [c.title for c in s.chats()][-2:] == ["~Dana Cohen", "+972 50-333-3333"]  # a bare number needs no mark
    add_contact_row(root, "Dana Cohen", "050-555-5555", lid="99887766@lid")
    assert "Dana Cohen" in [c.title for c in s.chats()]
    (root / "ContactsV2.sqlite").unlink()
    assert not any(c.title.startswith("~") for c in s.chats())  # without contacts there is nothing to compare with


def test_saved_name_wins_everywhere(root):
    add_contact_row(root, "Noa Bar", "050-666-6666", lid="555@lid")  # Noa in the group
    add_contact_row(root, "Dana C.", None, lid="99887766")
    s = Store(root)
    assert [m["name"] for m in s.members(TEAM)] == ["Yossi", "Noa Bar"]
    assert next(c for c in s.chats() if c.pk == LID).title == "Dana C."


def test_quoted_stanza_rejects_junk():
    assert quoted_stanza(b"\x2a\x05ab") is None
    assert quoted_stanza(b"\x0a\x02ab") is None
    assert quoted_stanza(None) is None
