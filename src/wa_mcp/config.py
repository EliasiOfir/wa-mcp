"""Config loading. Everything has a safe default."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

import yaml

# Per-chat permissions
READ = "read"
DRAFT = "draft"
SCHEDULE = "schedule"
CHAT_PERMS = {READ, DRAFT, SCHEDULE}

# Account-wide capabilities
CONTACTS_ADD = "contacts_add"
TRANSCRIBE = "transcribe"
GLOBAL_CAPS = {CONTACTS_ADD, TRANSCRIBE}

DEFAULT_CONFIG_PATH = Path("~/.config/wa-mcp/config.yaml").expanduser()
APP_DIR = Path("~/Library/Application Support/wa-mcp").expanduser()
WHATSAPP_DIR = Path("~/Library/Group Containers/group.net.whatsapp.WhatsApp.shared").expanduser()


def _p(value: str | os.PathLike) -> Path:
    return Path(os.path.expandvars(str(value))).expanduser()


@dataclass
class ChatRule:
    match: str  # "+972...", "jid:<jid>" or "title:<exact title>"
    permissions: set[str]


@dataclass
class AclConfig:
    default: set[str] = field(default_factory=lambda: {READ})
    chats: list[ChatRule] = field(default_factory=list)
    capabilities: set[str] = field(default_factory=lambda: set(GLOBAL_CAPS))


@dataclass
class Limits:
    max_messages: int = 100
    default_messages: int = 30
    max_chars_per_message: int = 800
    response_char_budget: int = 20_000


@dataclass
class MediaConfig:
    upload_dirs: list[Path] = field(default_factory=list)
    image_max_px: int = 1024
    max_file_mb: int = 50
    whisper_model: str = "large-v3-turbo"


@dataclass
class ScheduleConfig:
    min_lead_minutes: int = 10
    max_days_ahead: int = 30
    timezone: str = "Asia/Jerusalem"
    block_shabbat_and_holidays: bool = True
    israel: bool = True
    latitude: float = 31.778  # Jerusalem
    longitude: float = 35.235
    candle_lighting_minutes: int = 40
    havdalah_minutes: int = 42


@dataclass
class Config:
    whatsapp_dir: Path = WHATSAPP_DIR
    default_country_code: str = "972"
    acl: AclConfig = field(default_factory=AclConfig)
    limits: Limits = field(default_factory=Limits)
    media: MediaConfig = field(default_factory=MediaConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    audit_path: Path = APP_DIR / "audit.jsonl"
    queue_path: Path = APP_DIR / "scheduled.json"


def _perms(values, allowed: set[str], where: str) -> set[str]:
    got = set(values or [])
    bad = got - allowed
    if bad:
        raise ValueError(f"{where}: unknown permission(s) {sorted(bad)}; allowed: {sorted(allowed)}")
    return got


def _fill(target, values: dict, where: str) -> None:
    for key, val in (values or {}).items():
        if not hasattr(target, key):
            raise ValueError(f"{where}.{key}: unknown setting")
        setattr(target, key, val)


def load(path: str | os.PathLike | None = None) -> Config:
    path = _p(path) if path else DEFAULT_CONFIG_PATH
    raw = (yaml.safe_load(path.read_text()) or {}) if path.exists() else {}
    unknown = set(raw) - {"whatsapp_dir", "default_country_code", "acl", "limits", "media", "schedule", "audit_path", "queue_path"}
    if unknown:
        raise ValueError(f"unknown section(s) in config: {sorted(unknown)}")

    cfg = Config()
    for key in ("whatsapp_dir", "audit_path", "queue_path"):
        if key in raw:
            setattr(cfg, key, _p(raw[key]))
    cfg.default_country_code = str(raw.get("default_country_code", cfg.default_country_code)).lstrip("+")

    acl = raw.get("acl") or {}
    if "default" in acl:
        cfg.acl.default = _perms(acl["default"], CHAT_PERMS, "acl.default")
        if SCHEDULE in cfg.acl.default:
            raise ValueError("acl.default: grant 'schedule' per chat under acl.chats only")
    if "capabilities" in acl:
        cfg.acl.capabilities = _perms(acl["capabilities"], GLOBAL_CAPS, "acl.capabilities")
    for i, rule in enumerate(acl.get("chats") or []):
        cfg.acl.chats.append(
            ChatRule(match=str(rule["match"]), permissions=_perms(rule.get("permissions"), CHAT_PERMS, f"acl.chats[{i}]"))
        )

    _fill(cfg.limits, raw.get("limits"), "limits")
    _fill(cfg.media, raw.get("media"), "media")
    cfg.media.upload_dirs = [_p(d) for d in cfg.media.upload_dirs or []]
    _fill(cfg.schedule, raw.get("schedule"), "schedule")
    return cfg
