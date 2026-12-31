"""File logging for the whole app (backend, scraper, DB, reconstruction, frontend reports).

Files in LOG_DIR (default: <project>/logs):
  backend.log   app + scraper + DB + reconstruction (INFO and up; DEBUG with LEGO_LOG_LEVEL=DEBUG)
  access.log    one line per API request: method, path, status, duration (activity polling excluded)
  frontend.log  errors / failed calls reported by the browser (POST /api/client-log)
  errors.log    WARNING and up from all loggers

Every file rotates at LEGO_LOG_MAX_MB (default 50 MB, hard cap 1000 MB) and keeps
LEGO_LOG_BACKUPS old copies (default 5), so no log file can grow past 1 GB.
"""
from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

LOG_DIR = Path(os.environ.get("LEGO_LOG_DIR", Path(__file__).resolve().parents[2] / "logs"))
HARD_CAP_BYTES = 1000 * 1024 * 1024  # < 1 GB
MAX_BYTES = min(int(float(os.environ.get("LEGO_LOG_MAX_MB", "50")) * 1024 * 1024), HARD_CAP_BYTES)
BACKUPS = max(1, int(os.environ.get("LEGO_LOG_BACKUPS", "5")))
LEVEL = os.environ.get("LEGO_LOG_LEVEL", "INFO").upper()

_FORMAT = "%(asctime)s.%(msecs)03d %(levelname)-7s %(name)s [%(threadName)s] %(message)s"
_DATEFMT = "%Y-%m-%d %H:%M:%S"
_configured = False


def _handler(name: str, level: int) -> RotatingFileHandler:
    h = RotatingFileHandler(LOG_DIR / name, maxBytes=MAX_BYTES, backupCount=BACKUPS, encoding="utf-8", delay=True)
    h.setLevel(level)
    h.setFormatter(logging.Formatter(_FORMAT, _DATEFMT))
    return h


def setup_logging() -> None:
    """Idempotent; called when the API module is imported (also under uvicorn --reload)."""
    global _configured
    if _configured:
        return
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    level = getattr(logging, LEVEL, logging.INFO)

    app_log = logging.getLogger("lego")
    app_log.setLevel(level)
    app_log.propagate = False
    app_log.addHandler(_handler("backend.log", level))
    app_log.addHandler(_handler("errors.log", logging.WARNING))
    console = logging.StreamHandler()
    console.setLevel(logging.INFO)
    console.setFormatter(logging.Formatter("%(levelname)-7s %(name)s: %(message)s"))
    app_log.addHandler(console)

    access = logging.getLogger("lego.access")
    access.propagate = False
    access.setLevel(logging.INFO)
    access.addHandler(_handler("access.log", logging.INFO))
    access.addHandler(_handler("errors.log", logging.WARNING))

    frontend = logging.getLogger("lego.frontend")
    frontend.propagate = False
    frontend.setLevel(logging.INFO)
    frontend.addHandler(_handler("frontend.log", logging.INFO))
    frontend.addHandler(_handler("errors.log", logging.WARNING))

    # third-party warnings (uvicorn errors, playwright) also end up in errors.log
    root = logging.getLogger()
    root.addHandler(_handler("errors.log", logging.WARNING))

    _configured = True
    app_log.info("Logging to %s (rotate at %d MB, %d backups, level %s)",
                 LOG_DIR, MAX_BYTES // (1024 * 1024), BACKUPS, LEVEL)
