"""In-memory log of backend progress steps, polled by the UI activity panel.

Every step is also written to the backend log file (logger "lego.activity").
"""
from __future__ import annotations

import itertools
import logging
import threading
import time
from collections import deque

_events: deque[dict] = deque(maxlen=500)
_ids = itertools.count(1)
_lock = threading.Lock()
_logger = logging.getLogger("lego.activity")
_LEVELS = {"info": logging.INFO, "ok": logging.INFO, "warn": logging.WARNING, "error": logging.ERROR}


def log(msg: str, level: str = "info") -> None:
    """level: info | ok | warn | error"""
    with _lock:
        _events.append({"id": next(_ids), "t": time.time(), "level": level, "msg": msg})
    _logger.log(_LEVELS.get(level, logging.INFO), msg)


def since(after: int) -> tuple[list[dict], int]:
    with _lock:
        last = _events[-1]["id"] if _events else 0
        return [e for e in _events if e["id"] > after], last
