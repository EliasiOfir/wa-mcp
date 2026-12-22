import datetime as dt
import io
import json

import pytest

from wa_mcp import config as C
from wa_mcp.acl import AclError
from wa_mcp.queue import run_due
from wa_mcp.service import ToolError
from wa_mcp.store import StoreError

UTC = dt.timezone.utc
HIDE_MOM = [("+972502222222", [])]
GRANT = [("title:Dana Levi", [C.READ, C.DRAFT, C.SCHEDULE])]


def weekday_noon():
    """A moment 2 to 9 days ahead that is never Shabbat; tests using it switch the holiday check off."""
    when = dt.datetime.now(UTC).replace(hour=10, minute=0, second=0, microsecond=0) + dt.timedelta(days=2)
    while when.weekday() in (4, 5):
        when += dt.timedelta(days=1)
    return when


def test_messages_format(make):
    out = make().wa_messages("Dana Levi")
    assert "#10 Mon 21/12 09:00 Dana Levi: Lunch on Tuesday?" in out or "#10 09:00" in out or "#10 21/12/2026" in out
    assert "me ↩#10: Yes, 13:00" in out
    assert "[voice 1:05]" in out
    assert out.endswith("Older: before_id=10")


def test_budget_keeps_newest(make):
    s = make()
    s.cfg.limits.response_char_budget = 90
    out = s.wa_messages("Dana Levi")
    assert "#14" in out and "#10 " not in out


def test_ambiguous_title_lists_candidates(make):
    with pytest.raises(ToolError, match="2 chats match"):
        make().resolve("dana", C.READ)


def test_resolve_by_local_phone(make):
    assert make().resolve("050-111-1111", C.READ).title == "Dana Levi"


def test_hidden_chat_is_invisible_everywhere(make):
    s = make(HIDE_MOM)
    assert "Mom" not in s.wa_chats()
    assert "Private" not in s.wa_search("lunch")
    assert "Mom" not in s.wa_contacts("search", "mom")
    for name in ("Mom", "id:2", "+972502222222"):
        with pytest.raises(ToolError, match="no chat matches"):
            s.wa_messages(name)


def test_phone_rule_fails_closed_for_unknown_numbers(make):
    s = make(HIDE_MOM)  # Dana Cohen has only a private id, so she might be the hidden number
    assert "Dana Cohen" not in s.wa_chats(archived=True)
    assert "Dana Cohen" in make().wa_chats(archived=True)
    assert "Work Team" in s.wa_chats()


def test_title_and_read_permission(make):
    s = make([("title:work team", [C.DRAFT])])
    with pytest.raises(AclError):
        s.wa_messages("Work Team")
    assert "Deploy" not in s.wa_search("deploy") and "Work Team" not in s.wa_unread()


def test_unread(make):
    out = make().wa_unread()
    assert "Dana Levi (person, 2 unread)" in out and "Work Team (group, marked unread)" in out and "Status" not in out


def test_draft_prefills_person_and_copies_for_group(make):
    s = make()
    assert "Not sent" in s.wa_draft("Dana Levi", "hi", "deck.pdf")
    assert [c[0][1] for c in s.mac.calls] == ["-R", "-b"]
    s.mac.calls.clear()
    assert "paste" in s.wa_draft("Work Team", "shalom")
    assert s.mac.calls[0][1] == "shalom" and "whatsapp://" not in str(s.mac.calls)


def test_draft_needs_permission_and_safe_file(make, tmp_path):
    with pytest.raises(AclError):
        make(default=[C.READ]).wa_draft("Dana Levi", "hi")
    (tmp_path / "private.txt").write_text("x")
    for bad in ("../private.txt", str(tmp_path / "private.txt"), "nope.pdf"):
        s = make()
        with pytest.raises(ToolError, match="upload_dirs"):
            s.wa_draft("Dana Levi", "hi", bad)
        assert s.mac.calls == []


def test_media(make):
    from PIL import Image
    s = make()
    jpg = s.wa_media("view", "Dana Levi", 12)
    assert max(Image.open(io.BytesIO(jpg)).size) == 1024
    assert s.wa_media("path", "Dana Levi", 13).endswith("note.opus")
    with pytest.raises(StoreError, match="outside"):
        s.wa_media("path", "Dana Levi", 14)
    with pytest.raises(ToolError, match="not in"):
        s.wa_media("path", "Dana Levi", 20)  # another chat's message
    assert "#12" in s.wa_media("list", "Dana Levi", kind="photo")


def test_transcribe(make):
    s = make(transcriber=lambda path, model, lang: (path.name, "he"))
    assert s.wa_transcribe("Dana Levi", 13) == "[he] note.opus"
    s.acl.cfg.capabilities = set()
    with pytest.raises(AclError):
        s.wa_transcribe("Dana Levi", 13)


def test_contacts(make):
    s = make(HIDE_MOM)
    with pytest.raises(ToolError, match="already saved as Dana Levi"):
        s.wa_contacts("add", phone="0501111111", first_name="D")
    with pytest.raises(ToolError) as exc:
        s.wa_contacts("add", phone="0502222222", first_name="D")
    assert "Mom" not in str(exc.value)
    s.wa_contacts("add", phone="0509999999", first_name="New", last_name="Person")
    assert s.mac.calls[-1][0][-3:] == ["New", "Person", "+972509999999"]


def schedule(s, when, chat="Dana Levi"):
    return s.wa_scheduled("schedule", chat=chat, text="see you", at=when.astimezone(s.tz).strftime("%Y-%m-%dT%H:%M"))


def test_schedule_rules(make):
    with pytest.raises(AclError):
        schedule(make(), weekday_noon())
    s = make(GRANT)
    now = dt.datetime.now(UTC)
    with pytest.raises(ToolError, match="minutes ahead"):
        schedule(s, now)
    with pytest.raises(ToolError, match="within 30 days"):
        schedule(s, now + dt.timedelta(days=40))
    saturday = now + dt.timedelta(days=(5 - now.weekday()) % 7 or 7)
    with pytest.raises(ToolError, match="falls on"):
        schedule(s, saturday.replace(hour=9))
    assert s.queue.items() == []


def test_schedule_list_cancel(make):
    s = make(GRANT)
    s.cfg.schedule.block_shabbat_and_holidays = False
    assert "NOT send" in schedule(s, weekday_noon())
    assert "Dana Levi: see you" in s.wa_scheduled("list")
    assert s.queue.path.stat().st_mode & 0o777 == 0o600
    s.wa_scheduled("cancel", id=1)
    assert s.wa_scheduled("list") == "No scheduled drafts."


def due(s, now):
    run_due(s.cfg, s.queue, s.acl, s.holy, s.mac, s.audit, now=lambda: now)


@pytest.fixture
def queued(make):
    s = make(GRANT)
    s.cfg.schedule.block_shabbat_and_holidays = False
    when = weekday_noon()
    schedule(s, when)
    return s, when


def test_due_waits_then_opens_once(queued):
    s, when = queued
    due(s, when - dt.timedelta(minutes=1))
    assert s.mac.calls == []
    due(s, when)
    assert "whatsapp://send?phone=972501111111&text=see%20you" in s.mac.calls[-1][0]
    n = len(s.mac.calls)
    due(s, when)
    assert len(s.mac.calls) == n


@pytest.mark.parametrize("answer,left", [("Snooze", 1), ("", 1), ("Skip", 0)])
def test_due_snooze_and_skip_open_nothing(queued, answer, left):
    s, when = queued
    s.mac.answer = answer
    due(s, when)
    assert "whatsapp://" not in str(s.mac.calls)
    assert len(s.queue.items()) == left


def test_due_holds_through_shabbat(queued):
    s, _ = queued
    s.cfg.schedule.block_shabbat_and_holidays = True
    item = s.queue.items()[0]
    s.queue.postpone(item["id"], dt.datetime(2026, 12, 25, 10, 0, tzinfo=UTC))
    due(s, dt.datetime(2026, 12, 26, 8, 0, tzinfo=UTC))  # Shabbat morning
    assert s.mac.calls == [] and len(s.queue.items()) == 1
    due(s, dt.datetime(2026, 12, 26, 18, 0, tzinfo=UTC))  # Saturday night
    assert s.queue.items() == []


def test_due_drops_item_when_permission_is_removed(queued):
    s, when = queued
    s.acl.cfg.chats = []
    due(s, when)
    assert s.mac.calls == [] and s.queue.items() == []


def test_audit_never_holds_text(make):
    s = make()
    s.wa_draft("Dana Levi", "topsecret")
    s.wa_search("lunch")
    log = s.cfg.audit_path.read_text()
    assert "topsecret" not in log and "lunch" not in log.lower()
    assert all(json.loads(line)["ok"] for line in log.splitlines())
