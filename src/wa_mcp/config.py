"""Config loading. A typo is an error, never a silently ignored privacy rule."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from zoneinfo import ZoneInfo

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


class ConfigError(ValueError):
    """A problem in config.yaml, worded for the user."""


class _StrictLoader(yaml.SafeLoader):
    """YAML keeps only the last of two equal keys, which could silently drop a section with hide rules."""

    def construct_mapping(self, node, deep=False):
        seen = set()
        for key_node, _ in node.value:
            key = self.construct_object(key_node, deep=True)
            if key in seen:
                raise ConfigError(f"line {key_node.start_mark.line + 1}: '{key}' appears twice in the same section")
            seen.add(key)
        return super().construct_mapping(node, deep)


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
    max_transcribe_minutes: int = 20

    def upload(self, path: str | os.PathLike) -> Path | None:
        """The real path of a file inside an upload folder, or None. Symlinks out of the folder don't count."""
        given = Path(path).expanduser()
        dirs = [d.resolve() for d in self.upload_dirs]
        for option in [given] if given.is_absolute() else [d / given for d in dirs]:
            real = option.resolve()
            if real.is_file() and any(real.is_relative_to(d) for d in dirs):
                return real
        return None


@dataclass
class DraftConfig:
    open_on_this_mac: bool = True  # False: only return a link, for a Mac nobody sits at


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
    drafts: DraftConfig = field(default_factory=DraftConfig)
    schedule: ScheduleConfig = field(default_factory=ScheduleConfig)
    audit_path: Path = APP_DIR / "audit.jsonl"
    queue_path: Path = APP_DIR / "scheduled.json"


def _section(raw: dict, name: str) -> dict:
    value = raw.get(name)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{name}: expected a section with settings under it")
    return value


def _known(values: dict, allowed: set[str], where: str) -> None:
    unknown = set(values) - allowed
    if unknown:
        raise ConfigError(f"{where}: unknown setting(s) {sorted(map(str, unknown))}; allowed: {sorted(allowed)}")


def _list(value, where: str) -> list:
    if value is None:
        return []
    if not isinstance(value, list):
        raise ConfigError(f"{where}: expected a list, for example [a, b]")
    return value


def _perms(value, allowed: set[str], where: str) -> set[str]:
    got = set(map(str, _list(value, where)))
    if got - allowed:
        raise ConfigError(f"{where}: unknown permission(s) {sorted(got - allowed)}; allowed: {sorted(allowed)}")
    return got


def _fill(target, values: dict, where: str) -> None:
    _known(values, set(vars(target)), where)
    for key, value in values.items():
        want = type(getattr(target, key))
        if want is float and type(value) is int:
            value = float(value)
        if type(value) is not want:
            raise ConfigError(f"{where}.{key}: expected {want.__name__}, got {value!r}")
        if want is int and value < 0:
            raise ConfigError(f"{where}.{key}: can't be negative")
        setattr(target, key, value)


def load(path: str | os.PathLike | None = None) -> Config:
    path = _p(path) if path else DEFAULT_CONFIG_PATH
    try:
        raw = yaml.load(path.read_text(encoding="utf-8"), _StrictLoader) or {}  # a SafeLoader
    except FileNotFoundError:
        # Without the file, chats the user has hidden would become readable. Refuse instead.
        raise ConfigError(f"no config at {path}. Run scripts/install.sh, or copy config.example.yaml there.") from None
    except (OSError, UnicodeDecodeError, TypeError, yaml.YAMLError) as exc:
        raise ConfigError(f"can't read {path}: {one_problem(exc)}") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path}: expected settings, not {type(raw).__name__}")

    cfg = Config()
    _known(raw, set(vars(cfg)), "config")
    for key in ("whatsapp_dir", "audit_path", "queue_path"):
        if key in raw:
            setattr(cfg, key, _p(raw[key]))
    code = str(raw.get("default_country_code", cfg.default_country_code)).lstrip("+")
    if not code.isdigit() or not 1 <= len(code) <= 3:
        raise ConfigError(f"default_country_code: expected 1 to 3 digits, got {code!r}")
    cfg.default_country_code = code

    acl = _section(raw, "acl")
    _known(acl, {"default", "chats", "capabilities"}, "acl")
    if "default" in acl:
        cfg.acl.default = _perms(acl["default"], CHAT_PERMS, "acl.default")
        if SCHEDULE in cfg.acl.default:
            raise ConfigError("acl.default: grant 'schedule' per chat under acl.chats only")
    if "capabilities" in acl:
        cfg.acl.capabilities = _perms(acl["capabilities"], GLOBAL_CAPS, "acl.capabilities")
    for i, rule in enumerate(_list(acl.get("chats"), "acl.chats")):
        where = f"acl.chats[{i}]"
        if not isinstance(rule, dict) or set(rule) != {"match", "permissions"}:
            raise ConfigError(f"{where}: expected exactly 'match' and 'permissions'")
        cfg.acl.chats.append(ChatRule(str(rule["match"]), _perms(rule["permissions"], CHAT_PERMS, f"{where}.permissions")))

    _fill(cfg.limits, _section(raw, "limits"), "limits")
    media = dict(_section(raw, "media"))
    media["upload_dirs"] = [_p(d) for d in _list(media.get("upload_dirs"), "media.upload_dirs")]
    _fill(cfg.media, media, "media")
    _fill(cfg.drafts, _section(raw, "drafts"), "drafts")
    _fill(cfg.schedule, _section(raw, "schedule"), "schedule")
    try:
        ZoneInfo(cfg.schedule.timezone)
    except (KeyError, ValueError, OSError):
        raise ConfigError(f"schedule.timezone: unknown time zone {cfg.schedule.timezone!r}") from None
    return cfg


def one_problem(exc: Exception) -> str:
    return " ".join(str(exc).split())[:300] or type(exc).__name__
