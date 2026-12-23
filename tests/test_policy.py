import datetime as dt
import importlib.util
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from wa_mcp import config as C
from wa_mcp.acl import Acl, ChatRef
from wa_mcp.holy_time import HolyTimeChecker
from wa_mcp.runtime import Runtime

REPO = Path(__file__).parent.parent
TZ = ZoneInfo("Asia/Jerusalem")
ALL = {C.READ, C.DRAFT}


@pytest.mark.parametrize("when,blocked", [
    ((2026, 12, 25, 12, 0), False),  # Friday midday
    ((2026, 12, 25, 16, 30), True),  # after candle lighting
    ((2026, 12, 26, 18, 0), False),  # Motzei Shabbat
    ((2027, 4, 22, 10, 0), True),  # Pesach day 1
    ((2027, 4, 25, 10, 0), False),  # Chol HaMoed
])
def test_holy_time(when, blocked):
    assert bool(HolyTimeChecker(C.ScheduleConfig())(dt.datetime(*when, tzinfo=TZ))) == blocked


def test_shabbat_is_blocked_where_the_sun_does_not_set():
    check = HolyTimeChecker(C.ScheduleConfig(timezone="Atlantic/Reykjavik", latitude=66.5, longitude=-21.9))
    tz = ZoneInfo("Atlantic/Reykjavik")
    assert check(dt.datetime(2027, 6, 18, 20, 0, tzinfo=tz)) and check(dt.datetime(2027, 6, 19, 23, 0, tzinfo=tz))
    assert not check(dt.datetime(2027, 6, 17, 12, 0, tzinfo=tz)) and not check(dt.datetime(2027, 6, 20, 12, 0, tzinfo=tz))


# --- config: a typo must never silently weaken a rule

@pytest.mark.parametrize("text,error", [
    ("acl:\n  default: [read, schedule]\n", "per chat"),
    ("acl:\n  default: [read, send]\n", "unknown permission"),
    ("acl:\n  default: read\n", "expected a list"),
    ("acl:\n  chat: []\n", "unknown setting"),
    ("acl:\n  chats:\n    - match: 'title:Mom'\n", "exactly 'match' and 'permissions'"),
    ("acl:\n  chats:\n    - {match: 'title:Mom', permission: []}\n", "exactly 'match' and 'permissions'"),
    ("acls: {}\n", "unknown setting"),
    ("limits:\n  nope: 1\n", "unknown setting"),
    ("limits:\n  max_messages: many\n", "expected int"),
    ("limits:\n  max_messages: true\n", "expected int"),
    ("media:\n  upload_dirs: ~/Documents/wa-out\n", "expected a list"),
    ("schedule:\n  block_shabbat_and_holidays: 'no'\n", "expected bool"),
    ("schedule:\n  timezone: Asia/Nowhere\n", "unknown time zone"),
    ("default_country_code: Israel\n", "1 to 3 digits"),
    ("acl:\n  chats:\n    - {match: 'title:Mom', permissions: []}\n  chats: []\n", "line 4: 'chats' appears twice"),
    ("acl: {default: []}\nacl: {default: [read]}\n", "appears twice"),
    ("- a\n- b\n", "expected settings"),
    ("acl: [\n", "can't read"),
])
def test_bad_config_is_refused(tmp_path, text, error):
    p = tmp_path / "c.yaml"
    p.write_text(text)
    with pytest.raises(C.ConfigError, match=error):
        C.load(p)


def test_missing_config_is_refused(tmp_path):
    with pytest.raises(C.ConfigError, match="no config"):
        C.load(tmp_path / "c.yaml")


def test_example_config_loads():
    cfg = C.load(REPO / "config.example.yaml")
    Acl(cfg.acl)
    assert cfg.acl.default == ALL and cfg.media.upload_dirs[0].is_absolute()


def test_config_edits_apply_without_a_restart(tmp_path):
    p = tmp_path / "c.yaml"
    p.write_text("acl: {default: [read]}\n")
    made = []
    rt = Runtime(p, make=lambda cfg: made.append(cfg) or cfg)
    assert rt.service() is rt.service() and len(made) == 1
    p.write_text("acl: {default: []}\n")
    assert rt.service().acl.default == set()
    p.write_text("acl: {defaults: []}\n")
    for _ in range(2):  # keeps refusing instead of falling back to the last good version
        with pytest.raises(C.ConfigError):
            rt.service()
    p.unlink()
    with pytest.raises(C.ConfigError, match="no config"):
        rt.service()
    p.write_text("acl: {default: [read]}\n")
    assert rt.service().acl.default == {C.READ}


# --- chat rules

def acl(*rules, default=ALL):
    return Acl(C.AclConfig(default=set(default), chats=[C.ChatRule(m, set(p)) for m, p in rules]))


BY_PHONE = ChatRef("972501111111@s.whatsapp.net", "Dana", "+972501111111", "998@lid")
BY_LID = ChatRef("998@lid", "Dana", "+972501111111", "998@lid")
NO_PHONE = ChatRef("998@lid", "Dana", None, "998@lid")
GROUP = ChatRef("123-456@g.us", "Work  Team")


@pytest.mark.parametrize("rule", ["+972 50-111-1111", "jid:972501111111@s.whatsapp.net", "jid:998@lid", "title:dana"])
def test_any_known_id_hides_a_person_under_either_kind_of_chat(rule):
    a = acl((rule, []))
    for chat in (BY_PHONE, BY_LID, NO_PHONE):
        assert not a.perms(chat)
    assert a.perms(GROUP) == ALL


def test_group_rules_ignore_spacing():
    assert not acl(("jid:123-456@g.us", [])).perms(GROUP)
    assert not acl(("title:work team", [])).perms(GROUP)


def test_unknown_number_never_gets_more_than_a_phone_rule_allows():
    granted = acl(("+972509999999", [C.READ, C.DRAFT, C.SCHEDULE]))
    assert granted.perms(NO_PHONE) == ALL  # a grant to someone else neither helps nor hurts
    assert acl(("+972509999999", [C.READ])).perms(NO_PHONE) == {C.READ}
    assert acl(("+972509999999", []), ("title:Dana", ALL)).perms(NO_PHONE) == set()
    assert acl(("title:Dana", ALL), ("+972509999999", [])).perms(NO_PHONE) == ALL  # first match wins


def test_unknown_private_id_never_gets_more_than_a_lid_rule_allows():
    a, no_lid = acl(("jid:998@lid", [])), ChatRef("972501111111@s.whatsapp.net", "Dana", "+972501111111", None)
    assert not a.perms(no_lid) and a.limited(no_lid)
    other = ChatRef("972502222222@s.whatsapp.net", "Gil", "+972502222222", "997@lid")
    assert a.perms(other) == ALL and not a.limited(other) and a.perms(GROUP) == ALL


def test_title_rule_ignores_the_unsaved_mark():
    assert not acl(("title:Dana", [])).perms(ChatRef("998@lid", "~Dana", "+972501111111", "998@lid"))


def test_whatsapps_own_account_is_always_hidden():
    official = ChatRef("0@s.whatsapp.net", "WhatsApp")
    assert not acl(("title:WhatsApp", ALL)).perms(official) and not acl().perms(official)


def test_first_match_wins():
    assert acl(("+972501111111", [C.READ]), ("title:Dana", [])).perms(BY_PHONE) == {C.READ}


@pytest.mark.parametrize("rule", ["Dana", "972501234567", "+12", "jid:123", "title:", "id:4"])
def test_bad_rule_syntax(rule):
    with pytest.raises(C.ConfigError, match="bad acl match"):
        acl((rule, []))


def test_unused_rules_are_listed():
    assert acl(("title:Dnaa", []), ("title:Dana", [])).unused([BY_PHONE, GROUP]) == ["title:Dnaa"]


# --- Claude desktop's config

def test_installer_changes_only_its_own_entry():
    spec = importlib.util.spec_from_file_location("claude_config", REPO / "scripts" / "claude_config.py")
    script = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(script)
    other = {"command": "/opt/other", "args": ["x"]}
    data = {"mcpServers": {"whatsapp": other}, "theme": "dark"}
    assert script.updated(data, "add", "/r/.venv/bin/wa-mcp") and not script.updated(data, "add", "/r/.venv/bin/wa-mcp")
    assert data["mcpServers"]["whatsapp"] == other and data["theme"] == "dark"
    assert script.updated(data, "remove") and not script.updated(data, "remove")
    assert data == {"mcpServers": {"whatsapp": other}, "theme": "dark"}
    with pytest.raises(SystemExit, match="another server"):
        script.updated({"mcpServers": {"wa-mcp": other}}, "remove")


def test_link_keeps_letters_and_encodes_everything_that_could_break_it():
    from urllib.parse import parse_qs, urlsplit

    from wa_mcp.ids import chat_link
    text = "היי 👨‍👩‍👧 é &phone=1#x\n\u202e(ok) 100%+1"
    link = chat_link("+972501111111", text)
    assert parse_qs(urlsplit(link).query) == {"text": [text]} and urlsplit(link).fragment == ""
    assert not set(" \n()&\u202e\u200d") & set(link)
    for end, code in ((".", "%2E"), ("...", "..%2E"), ("_", "%5F")):  # a bare link loses these at its end when tapped
        assert chat_link("+972501111111", "ok" + end).endswith("ok" + code)
