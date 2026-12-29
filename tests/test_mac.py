import re
import subprocess
import sys
from pathlib import Path

import pytest
from conftest import FakeMac

from wa_mcp import config as C
from wa_mcp import mac as M
from wa_mcp.server import build

SRC = Path(M.__file__).parent
FORBIDDEN = ("send", "forward", "delete", "edit", "leave", "block", "react")


def test_nothing_can_press_send():
    """No UI scripting anywhere, and only mac.py may start programs or reach the network."""
    for path in SRC.glob("*.py"):
        code = path.read_text()
        assert not re.search(r"System Events|keystroke \"|key code|CGEvent|pyautogui|shell=True|os\.system", code), path.name
        assert not re.search(r"^\s*(import|from) (socket|http|urllib\.request|requests|httpx)\b", code, re.M), path.name
        if path.name != "mac.py":
            assert "subprocess" not in code, path.name


def test_prefill_encodes_text_as_data():
    mac = FakeMac()
    mac.prefill("+972501111111", 'שלום & bye?phone=1 #x"; rm')
    (args, _), = mac.calls
    assert args[:3] == ["/usr/bin/open", "-b", "net.whatsapp.WhatsApp"]
    assert args[3].startswith("whatsapp://send?phone=972501111111&text=%D7%A9")
    assert args[3].count("&") == 1 and args[3].count("phone=") == 1 and " " not in args[3]


@pytest.mark.parametrize("phone", ["972501111111", "+97250&text=x", "", "+1"])
def test_prefill_rejects_bad_numbers(phone):
    with pytest.raises(M.MacError):
        FakeMac().prefill(phone, "hi")


def test_script_text_is_an_argument_not_code():
    mac = FakeMac()
    evil = '" & (do shell script "id") & "'
    mac.add_contact(evil, "", "+972501111111")
    args, _ = mac.calls[0]
    assert args[2] == M.ADD_CONTACT_SCRIPT and args[3] == evil


@pytest.mark.skipif(sys.platform != "darwin", reason="needs macOS")
@pytest.mark.parametrize("script", [M.ASK_SCRIPT, M.ADD_CONTACT_SCRIPT])
def test_scripts_compile(script, tmp_path):
    subprocess.run(["/usr/bin/osacompile", "-o", str(tmp_path / "x.scpt"), "-e", script], check=True, capture_output=True)


async def test_tool_surface():
    mcp = build(lambda: None)
    names = sorted(t.name for t in await mcp.list_tools())
    assert names == sorted(["wa_status", "wa_chats", "wa_lists", "wa_unread", "wa_messages", "wa_search", "wa_chat_info",
                            "wa_draft", "wa_scheduled", "wa_media", "wa_transcribe", "wa_contacts"])
    assert not [n for n in names if any(w in n for w in FORBIDDEN)]


async def test_config_errors_do_not_name_the_chat_being_hidden():
    def broken():
        raise C.ConfigError("bad acl match 'Secret Person'")
    with pytest.raises(Exception, match="wa-mcp check") as exc:
        await build(broken).call_tool("wa_chats", {})
    assert "Secret" not in str(exc.value)


async def test_errors_and_results_go_through_mcp(make):
    service = make()
    mcp = build(lambda: service)
    assert "Dana Levi" in str(await mcp.call_tool("wa_chats", {}))
    with pytest.raises(Exception, match="no chat matches"):
        await mcp.call_tool("wa_messages", {"chat": "nobody"})
