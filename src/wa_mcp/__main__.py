"""CLI: `wa-mcp serve`, `wa-mcp doctor`, `wa-mcp check`, `wa-mcp due`."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys

from . import config as C
from .acl import Acl
from .holy_time import HolyTimeChecker
from .mac import Mac
from .queue import Queue, run_due
from .service import Service
from .store import Store
from .util import Audit


def make_service(cfg: C.Config) -> Service:
    return Service(cfg, Store(cfg.whatsapp_dir), Acl(cfg.acl), Audit(cfg.audit_path),
                   HolyTimeChecker(cfg.schedule), Queue(cfg.queue_path), Mac())


def cmd_check(cfg: C.Config) -> None:
    print(f"capabilities: {sorted(cfg.acl.capabilities)}")
    print(f"default chat permissions: {sorted(cfg.acl.default)}")
    for r in cfg.acl.chats:
        print(f"  {r.match}: {sorted(r.permissions) or 'hidden'}")
    print(f"upload dirs: {[str(p) for p in cfg.media.upload_dirs] or 'none (attachments off)'}")
    print(f"schedule: lead {cfg.schedule.min_lead_minutes} min, max {cfg.schedule.max_days_ahead} days, "
          f"Shabbat/Yom Tov block {'on' if cfg.schedule.block_shabbat_and_holidays else 'OFF'}")


def main() -> None:
    p = argparse.ArgumentParser(prog="wa-mcp")
    p.add_argument("command", choices=["serve", "doctor", "check", "due"])
    p.add_argument("--config", default=None, help=f"default {C.DEFAULT_CONFIG_PATH}")
    a = p.parse_args()
    cfg = C.load(a.config)
    service = make_service(cfg)
    if a.command == "serve":
        from .server import build

        logging.basicConfig(level=logging.WARNING, stream=sys.stderr)  # stdout belongs to MCP
        asyncio.run(build({"service": service}).run_stdio_async())
    elif a.command == "doctor":
        status = service.wa_status()
        print(status)
        raise SystemExit(0 if status.startswith("OK") else 1)
    elif a.command == "check":
        cmd_check(cfg)
    elif a.command == "due":
        run_due(cfg, service.queue, service.acl, service.holy, service.mac, service.audit)


if __name__ == "__main__":
    main()
