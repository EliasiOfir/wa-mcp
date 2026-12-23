"""WhatsApp ids, phone numbers and names that other people control."""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import quote

MAX_LINK_TEXT = 1000  # a longer link is easy to break when it is passed on


def one_line(text: str | None) -> str:
    """Names are set by other people: keep them on one line so they can't imitate tool output."""
    return " ".join((text or "").split())


def jid_kind(jid: str) -> str:
    if jid.endswith("@g.us"):
        return "group"
    if jid.endswith("@newsletter"):
        return "channel"
    if jid.endswith(("@s.whatsapp.net", "@lid")):
        return "person"
    return "other"


def phone_from_jid(value: str | None) -> str | None:
    """'972501234567@s.whatsapp.net' or '972501234567' -> '+972501234567'; None for every other kind of id."""
    if not value:
        return None
    user, _, server = str(value).partition("@")
    if server not in ("", "s.whatsapp.net"):
        return None
    return _valid(re.sub(r"\D", "", user.split(":")[0]))


def lid_from(value) -> str | None:
    """WhatsApp's private id for a person, with or without its '@lid' ending -> '998@lid'."""
    user, _, server = str(value or "").partition("@")
    user = user.split(":")[0]
    return f"{user}@lid" if user.isdigit() and server in ("", "lid") else None


def international(value: str | None, country_code: str) -> str | None:
    """A number as typed in an address book -> '+<country><number>', or None when the country is unclear."""
    value = (value or "").strip()
    digits = re.sub(r"\D", "", value)
    if value.startswith("+"):
        return _valid(digits)
    if value.startswith("00"):
        return _valid(digits[2:])
    if digits.startswith("0"):
        return _valid(country_code + digits[1:])
    return None


def _valid(digits: str) -> str | None:
    return f"+{digits}" if 7 <= len(digits) <= 15 and digits[0] != "0" else None


def chat_link(phone: str, text: str) -> str | None:
    """WhatsApp's own click-to-chat link, or None when the text is too long for one.

    Letters outside ASCII stay as they are: percent-encoded Hebrew is six times longer and hard to pass on intact.
    """
    if len(text) > MAX_LINK_TEXT:
        return None
    keep = lambda ch: ch > "\x7f" and unicodedata.category(ch)[0] not in "CZ"  # not spaces, controls or direction marks
    body = "".join(ch if keep(ch) else quote(ch, safe="", errors="replace") for ch in text)
    if text[-1:] in tuple(".-_~"):  # apps leave these out when they turn a bare link at the end of a sentence into a tap target
        body = f"{body[:-1]}%{ord(text[-1]):02X}"
    return f"https://wa.me/{phone[1:]}?text={body}"
