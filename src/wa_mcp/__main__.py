"""CLI: `wa-mcp check`, `wa-mcp doctor`, `wa-mcp model`, and for Claude and launchd `serve` and `due`."""

from __future__ import annotations

import argparse
import logging
import sys

from . import config as C
from .queue import Queue, run_due, utcnow
from .runtime import Runtime
from .service import ref
from .store import StoreError
from .transcribe import TranscribeError, download


def cmd_serve(runtime: Runtime) -> int:
    import asyncio

    from .server import build

    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)  # stdout belongs to MCP
    asyncio.run(build(runtime.service).run_stdio_async())
    return 0


def cmd_check(runtime: Runtime) -> int:
    """Validate and print the settings, without touching WhatsApp's data."""
    s = runtime.service()
    cfg, acl = s.cfg, s.acl
    print(f"Default chat permissions: {', '.join(sorted(acl.default)) or 'none (every chat hidden)'}")
    for raw, _, _, permissions in acl.rules:
        print(f"  {raw}: {', '.join(sorted(permissions)) or 'hidden'}")
    print(f"Capabilities: {', '.join(sorted(acl.capabilities)) or 'none'}")
    print(f"Upload folders: {', '.join(map(str, cfg.media.upload_dirs)) or 'none (attachments off)'}")
    print(f"Drafts: {'open in WhatsApp on this Mac, plus a link' if cfg.drafts.open_on_this_mac else 'links only, nothing opens on this Mac'}")
    print(f"Scheduling: {'reminder on this Mac' if cfg.drafts.open_on_this_mac else 'calendar event with a link'}, {cfg.schedule.min_lead_minutes} minutes to {cfg.schedule.max_days_ahead} days ahead, "
          f"Shabbat and Yom Tov {'blocked' if cfg.schedule.block_shabbat_and_holidays else 'NOT blocked'}")
    return 0


def cmd_doctor(runtime: Runtime) -> int:
    """Settings plus access to WhatsApp's data. For the user's own terminal: unlike wa_status, it may name hidden chats."""
    cmd_check(runtime)
    s = runtime.service()
    status = s.wa_status()
    print(status)
    if not status.startswith("OK"):
        return 1
    chats = s.store.chats()
    for raw in s.acl.unused([ref(c) for c in chats]):
        print(f"Rule matches no chat: {raw}")
    unknown = [c.title for c in chats if c.kind == "person" and not c.phone]
    if unknown:
        print(f"{len(unknown)} people have no known phone number, so a phone rule can't find them: {', '.join(unknown[:20])}")
    limited = [c.title for c in chats if s.acl.limited(ref(c))]
    if limited:
        print(f"{len(limited)} chats are hidden or limited to be safe, because a rule might be about them: {', '.join(limited[:20])}")
    return 0


def cmd_due(runtime: Runtime) -> int:
    """Run by launchd, where nobody sees output, so the result is stored for wa_status."""
    queue, error = Queue(C.Config().queue_path), None
    try:
        s = runtime.service()
        queue = s.queue
        queue.report(None, utcnow())
        run_due(s.cfg, queue, s.acl, s.holy, s.mac, s.audit)
    except Exception as exc:  # anything at all: a silent failure here means missed drafts
        error = f"{type(exc).__name__}: {C.one_problem(exc)}"
    queue.report(error, utcnow())
    return 1 if error else 0


def cmd_model(runtime: Runtime) -> int:
    name = runtime.service().cfg.media.whisper_model
    print(f"Downloading speech model '{name}' from Hugging Face...")
    print(f"Ready: {download(name)}")
    return 0


COMMANDS = {"serve": cmd_serve, "check": cmd_check, "doctor": cmd_doctor, "model": cmd_model, "due": cmd_due}


def main() -> None:
    p = argparse.ArgumentParser(prog="wa-mcp")
    p.add_argument("command", choices=list(COMMANDS))
    p.add_argument("--config", default=None, help=f"default {C.DEFAULT_CONFIG_PATH}")
    a = p.parse_args()
    try:
        raise SystemExit(COMMANDS[a.command](Runtime(a.config)))
    except (C.ConfigError, StoreError, TranscribeError) as exc:
        raise SystemExit(f"wa-mcp: {exc}") from None


if __name__ == "__main__":
    main()
