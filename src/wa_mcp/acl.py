"""Per-chat permissions. First matching rule wins; otherwise `acl.default`."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .config import AclConfig


class AclError(PermissionError):
    pass


@dataclass(frozen=True)
class ChatRef:
    jid: str
    title: str
    phone: str | None = None  # "+972..." when known; always None for groups

    @property
    def is_person(self) -> bool:
        return self.jid.endswith(("@s.whatsapp.net", "@lid"))


def _digits(value: str) -> str:
    return re.sub(r"\D", "", value)


def _matches(rule: str, chat: ChatRef) -> bool:
    rule = rule.strip()
    if rule.startswith("+"):
        return bool(chat.phone) and _digits(chat.phone) == _digits(rule)
    if rule.startswith("jid:"):
        return chat.jid.casefold() == rule[4:].strip().casefold()
    if rule.startswith("title:"):
        return chat.title.strip().casefold() == rule[6:].strip().casefold()
    raise ValueError(f"bad acl match {rule!r}: use \"+<phone>\", jid:<jid> or title:<exact title>")


class Acl:
    def __init__(self, cfg: AclConfig):
        self.cfg = cfg
        for r in cfg.chats:
            _matches(r.match, ChatRef("", ""))  # validate syntax early

    def perms(self, chat: ChatRef) -> set[str]:
        ceiling = None
        for rule in self.cfg.chats:
            if _matches(rule.match, chat):
                got = set(rule.permissions)
                return got if ceiling is None else got & ceiling
            # WhatsApp may identify a person by a private id with no phone number. A phone rule
            # might be about them, so such a chat never gets more than that rule allows.
            if rule.match.strip().startswith("+") and chat.is_person and not chat.phone:
                ceiling = (set(self.cfg.default) if ceiling is None else ceiling) & rule.permissions
        return set(self.cfg.default) if ceiling is None else ceiling

    def can(self, chat: ChatRef, perm: str) -> bool:
        return perm in self.perms(chat)

    def require(self, chat: ChatRef, perm: str) -> None:
        if not self.can(chat, perm):
            raise AclError(f"'{chat.title}' does not allow '{perm}' (edit acl in config.yaml)")

    def require_cap(self, cap: str) -> None:
        if cap not in self.cfg.capabilities:
            raise AclError(f"capability '{cap}' is off (acl.capabilities in config.yaml)")
