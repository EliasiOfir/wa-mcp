import datetime as dt
from pathlib import Path
from zoneinfo import ZoneInfo

import pytest

from wa_mcp import config as C
from wa_mcp.acl import Acl
from wa_mcp.holy_time import HolyTimeChecker

TZ = ZoneInfo("Asia/Jerusalem")


@pytest.mark.parametrize("when,blocked", [
    ((2026, 12, 25, 12, 0), False),  # Friday midday
    ((2026, 12, 25, 16, 30), True),  # after candle lighting
    ((2026, 12, 26, 18, 0), False),  # Motzei Shabbat
    ((2027, 4, 22, 10, 0), True),  # Pesach day 1
    ((2027, 4, 25, 10, 0), False),  # Chol HaMoed
])
def test_holy_time(when, blocked):
    assert bool(HolyTimeChecker(C.ScheduleConfig())(dt.datetime(*when, tzinfo=TZ))) == blocked


@pytest.mark.parametrize("text,error", [
    ("acl:\n  default: [read, schedule]\n", "per chat"),
    ("acl:\n  default: [read, send]\n", "unknown"),
    ("acls: {}\n", "unknown section"),
    ("limits:\n  nope: 1\n", "unknown setting"),
])
def test_bad_config_is_refused(tmp_path, text, error):
    p = tmp_path / "c.yaml"
    p.write_text(text)
    with pytest.raises(ValueError, match=error):
        C.load(p)


def test_bad_rule_syntax():
    with pytest.raises(ValueError):
        Acl(C.AclConfig(chats=[C.ChatRule("Dana", {C.READ})]))


def test_example_config_loads():
    cfg = C.load(Path(__file__).parent.parent / "config.example.yaml")
    Acl(cfg.acl)
    assert cfg.acl.default == {C.READ, C.DRAFT} and cfg.media.upload_dirs[0].is_absolute()
