"""WhatsApp ids, phone numbers and names that other people control."""

from __future__ import annotations

import re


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
