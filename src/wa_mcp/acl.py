"""Per-chat permissions. First matching rule wins; otherwise `acl.default`."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Iterable

from .config import AclConfig, ConfigError
from .ids import jid_kind, one_line, phone_from_jid


class AclError(PermissionError):
    pass


# WhatsApp's own account: security notices and codes arrive here. Never readable, whatever the config says.
ALWAYS_HIDDEN_JIDS = {"0@s.whatsapp.net"}


@dataclass(frozen=True)
class ChatRef:
    jid: str
    title: str
    phone: str | None = None  # "+972..." when known; always None for groups
    lid: str | None = None  # WhatsApp's private id for a person, when known
    unsure_name: bool = False  # contacts couldn't be read, so the title may not be the saved name

    @property
    def is_person(self) -> bool:
        return jid_kind(self.jid) == "person"


def plain_title(title: str) -> str:
    """For comparing titles: ignores case, spacing and the ~ that marks an unsaved name."""
    return one_line(title).lstrip("~").strip().casefold()


def parse_rule(rule: str) -> tuple[str, str]:
    """Return (kind, value) with kind one of phone, lid, jid, title."""
    text = rule.strip()
    if text.startswith("+"):
        phone = "+" + re.sub(r"\D", "", text)
        if phone_from_jid(phone[1:]) == phone:
            return "phone", phone
    elif text.startswith("jid:"):
        jid = text[4:].strip().casefold()
        # WhatsApp is moving people from phone ids to private ids. Treating a phone id
        # as the phone number keeps the rule working after that move.
        phone = phone_from_jid(jid) if jid.endswith("@s.whatsapp.net") else None
        if phone:
            return "phone", phone
        if "@" in jid:
            return ("lid" if jid.endswith("@lid") else "jid"), jid
    elif text.startswith("title:") and plain_title(text[6:]):
        return "title", plain_title(text[6:])
    raise ConfigError(f'bad acl match {rule!r}: use "+<phone>" (in quotes), "jid:<jid>" or "title:<exact title>"')


def _matches(kind: str, value: str, chat: ChatRef) -> bool:
    if kind == "phone":
        return chat.phone == value
    if kind == "lid":
        return value in (chat.jid.casefold(), (chat.lid or "").casefold())
    if kind == "jid":
        return chat.jid.casefold() == value
    return plain_title(chat.title) == value


class Acl:
    def __init__(self, cfg: AclConfig):
        self.default = frozenset(cfg.default)
        self.capabilities = frozenset(cfg.capabilities)
        self.rules = [(r.match, *parse_rule(r.match), frozenset(r.permissions)) for r in cfg.chats]

    def perms(self, chat: ChatRef) -> frozenset[str]:
        return self._judge(chat)[0]

    def limited(self, chat: ChatRef) -> bool:
        """True when the chat gets less than it would if its phone number and private id were both known."""
        return self._judge(chat)[1]

    def _judge(self, chat: ChatRef) -> tuple[frozenset[str], bool]:
        if chat.jid in ALWAYS_HIDDEN_JIDS:
            return frozenset(), False
        ceiling = None
        for _, kind, value, permissions in self.rules:
            if _matches(kind, value, chat):
                got = permissions if ceiling is None else permissions & ceiling
                return got, got != permissions
            # A person whose phone number, private id or saved name is unknown might be the one this
            # rule is about, so such a chat never gets more than the rule allows.
            unknown = ((kind == "phone" and not chat.phone) or (kind == "lid" and not chat.lid)
                       or (kind == "title" and chat.unsure_name))
            if unknown and chat.is_person:
                ceiling = (self.default if ceiling is None else ceiling) & permissions
        return (self.default, False) if ceiling is None else (ceiling, ceiling != self.default)

    def can(self, chat: ChatRef, perm: str) -> bool:
        return perm in self.perms(chat)

    def require(self, chat: ChatRef, perm: str) -> None:
        if not self.can(chat, perm):
            raise AclError(f"'{chat.title}' does not allow '{perm}' (edit acl in config.yaml)")

    def require_cap(self, cap: str) -> None:
        if cap not in self.capabilities:
            raise AclError(f"capability '{cap}' is off (acl.capabilities in config.yaml)")

    def unused(self, chats: Iterable[ChatRef]) -> list[str]:
        """Rules that match no chat: usually a typo, which matters when the rule was meant to hide one."""
        chats = list(chats)
        return [raw for raw, kind, value, _ in self.rules if not any(_matches(kind, value, c) for c in chats)]
