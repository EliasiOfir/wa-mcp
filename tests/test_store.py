import sqlite3

import pytest
from conftest import DANA, TEAM

from wa_mcp.store import Store, StoreError, phone_from, quoted_stanza


def test_layout_ok_and_stats(root):
    s = Store(root)
    assert s.missing() == []
    assert s.stats()["messages"] == 9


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
    assert [c.title for c in Store(root).chats()] == ["Dana Levi", "Mom", "Work Team", "Dana Cohen"]


def test_database_is_never_writable(root):
    with Store(root)._open("ChatStorage.sqlite") as con:
        with pytest.raises(sqlite3.OperationalError):
            con.execute("DELETE FROM ZWAMESSAGE")


def test_reads_uncommitted_wal_of_a_running_app(root):
    app = sqlite3.connect(root / "ChatStorage.sqlite")
    app.execute("PRAGMA journal_mode=WAL")
    app.execute("INSERT INTO ZWAMESSAGE SELECT 99, ZCHATSESSION, 0, ZMESSAGEDATE+999, 0, 'fresh', NULL, NULL, 'S99' FROM ZWAMESSAGE WHERE Z_PK=10")
    app.commit()
    assert Store(root).messages([DANA], limit=1)[0].text == "fresh"
    app.close()


def test_falls_back_to_a_copy_when_live_open_fails(root, monkeypatch):
    real = Store._connect
    seen = []

    def flaky(path, mode="ro"):
        seen.append(mode)
        if mode == "ro":
            raise sqlite3.OperationalError("unable to open database file")
        return real(path, mode)

    monkeypatch.setattr(Store, "_connect", staticmethod(flaky))
    assert Store(root).stats()["messages"] == 9
    assert seen == ["ro", "rw"]


def test_missing_app(tmp_path):
    with pytest.raises(StoreError, match="installed"):
        Store(tmp_path).chats()


def test_reply_sender_and_unknown_type(root):
    s = Store(root)
    assert next(m for m in s.messages([DANA], limit=9) if m.pk == 11).reply_to == 10
    team = s.messages([TEAM], limit=9)
    assert [m.sender for m in team] == ["Yossi", "Noa", "Noa"]
    assert team[-1].kind == "type-77"
    assert [m["name"] for m in s.members(TEAM)] == ["Yossi", "Noa"]


def test_paging(root):
    s = Store(root)
    assert [m.pk for m in s.messages([DANA], limit=2)] == [13, 14]
    assert [m.pk for m in s.messages([DANA], limit=2, before_id=13)] == [11, 12]


def test_like_wildcards_are_literal(root):
    s = Store(root)
    assert [m.pk for m in s.messages([DANA], limit=9, query="100%")] == [12]
    assert s.messages([DANA], limit=9, query="%") and not s.messages([DANA], limit=9, query="L_nch")


@pytest.mark.parametrize("value,phone", [
    ("972501234567@s.whatsapp.net", "+972501234567"), ("+972 50-123-4567", "+972501234567"),
    ("99887766554@lid", None), ("123-456@g.us", None), (None, None), ("12", None)])
def test_phone_from(value, phone):
    assert phone_from(value) == phone


def test_quoted_stanza_rejects_junk():
    assert quoted_stanza(b"\x2a\x05ab") is None
    assert quoted_stanza(b"\x0a\x02ab") is None
    assert quoted_stanza(None) is None
