"""Keeps the running server in step with config.yaml.

An edit applies to the next tool call, so hiding a chat needs no restart. While
the file is missing or invalid every tool refuses, because the last good
version may not hide what the user has just asked to hide.
"""

from __future__ import annotations

import threading
from pathlib import Path

from . import config as C
from .acl import Acl
from .holy_time import HolyTimeChecker
from .mac import Mac
from .queue import Queue
from .service import Service
from .store import Store
from .util import Audit


def make_service(cfg: C.Config) -> Service:
    return Service(cfg, Store(cfg.whatsapp_dir, cfg.default_country_code), Acl(cfg.acl), Audit(cfg.audit_path),
                   HolyTimeChecker(cfg.schedule), Queue(cfg.queue_path), Mac())


class Runtime:
    def __init__(self, path: Path | str | None = None, make=make_service):
        self.path = Path(path or C.DEFAULT_CONFIG_PATH).expanduser()
        self._make, self._lock = make, threading.Lock()
        self._stamp = self._service = None

    def service(self) -> Service:
        with self._lock:
            try:
                st = self.path.stat()
                stamp = (st.st_mtime_ns, st.st_size, st.st_ino)
            except OSError:
                stamp = None
            if stamp is None or stamp != self._stamp:
                self._stamp = self._service = None
                self._service = self._make(C.load(self.path))
                self._stamp = stamp
            return self._service
