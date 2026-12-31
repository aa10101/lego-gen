"""SQLite store for LEGO part info, product images and generated STL files.

Lookups read from here first; the sites are only scraped when a record is
missing or the caller asks for a refresh.
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path

logger = logging.getLogger("lego.store")

DB_PATH = Path(os.environ.get("LEGO_DB_PATH", Path(__file__).resolve().parent.parent / "data" / "lego.db"))

_SCHEMA = """
CREATE TABLE IF NOT EXISTS part_info (
    design_id  TEXT PRIMARY KEY,
    info_json  TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS part_image (
    design_id TEXT NOT NULL,
    name      TEXT NOT NULL,
    data      BLOB NOT NULL,
    PRIMARY KEY (design_id, name)
);
-- source: 'ldraw' | 'parametric'; variant: '' for ldraw, params hash for parametric
-- status: 'ok' (stl present) | 'missing' (e.g. part not in the LDraw library)
CREATE TABLE IF NOT EXISTS part_stl (
    design_id  TEXT NOT NULL,
    source     TEXT NOT NULL,
    variant    TEXT NOT NULL DEFAULT '',
    status     TEXT NOT NULL,
    stl        BLOB,
    meta_json  TEXT,
    updated_at TEXT NOT NULL,
    PRIMARY KEY (design_id, source, variant)
);
"""


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


@contextmanager
def _db():
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    con = sqlite3.connect(DB_PATH, timeout=10)
    con.row_factory = sqlite3.Row
    try:
        con.execute("PRAGMA journal_mode=WAL")
        con.executescript(_SCHEMA)
        yield con
        con.commit()
    finally:
        con.close()


# ---- part info + images ----


def get_info(design_id: str) -> dict | None:
    with _db() as con:
        row = con.execute("SELECT info_json, updated_at FROM part_info WHERE design_id = ?", (design_id,)).fetchone()
        if not row:
            logger.debug("part_info %s: miss", design_id)
            return None
        names = [r["name"] for r in con.execute(
            "SELECT name FROM part_image WHERE design_id = ? AND name NOT LIKE 'analysis\\_%' ESCAPE '\\' ORDER BY name",
            (design_id,))]
    return {"info": json.loads(row["info_json"]), "images": names, "updated_at": row["updated_at"]}


def put_info(design_id: str, info: dict, images: list[tuple[str, bytes]]) -> str:
    """Insert or replace the part info and its images. Returns the timestamp."""
    ts = _now()
    with _db() as con:
        con.execute(
            "INSERT OR REPLACE INTO part_info (design_id, info_json, updated_at) VALUES (?, ?, ?)",
            (design_id, json.dumps(info), ts),
        )
        # product photos are replaced; generated analysis images (analysis_*) are kept
        logger.info("part_info %s saved with %d image(s)", design_id, len(images))
        con.execute("DELETE FROM part_image WHERE design_id = ? AND name NOT LIKE 'analysis\\_%' ESCAPE '\\'", (design_id,))
        con.executemany(
            "INSERT INTO part_image (design_id, name, data) VALUES (?, ?, ?)",
            [(design_id, n, sqlite3.Binary(b)) for n, b in images],
        )
    return ts


def put_images(design_id: str, images: list[tuple[str, bytes]]) -> None:
    """Insert or replace individual images (e.g. edge-detection results)."""
    with _db() as con:
        con.executemany(
            "INSERT OR REPLACE INTO part_image (design_id, name, data) VALUES (?, ?, ?)",
            [(design_id, n, sqlite3.Binary(b)) for n, b in images],
        )


def get_image(design_id: str, name: str) -> bytes | None:
    with _db() as con:
        row = con.execute(
            "SELECT data FROM part_image WHERE design_id = ? AND name = ?", (design_id, name)
        ).fetchone()
    return bytes(row["data"]) if row else None


# ---- STL ----


def params_variant(params: dict) -> str:
    """Stable short hash of parametric settings, so different clearances are stored separately."""
    return hashlib.sha1(json.dumps(params, sort_keys=True).encode()).hexdigest()[:16]


def get_stl(design_id: str, source: str, variant: str = "") -> dict | None:
    with _db() as con:
        row = con.execute(
            "SELECT status, stl, meta_json, updated_at FROM part_stl WHERE design_id = ? AND source = ? AND variant = ?",
            (design_id, source, variant),
        ).fetchone()
    if not row:
        logger.debug("part_stl %s/%s/%s: miss", design_id, source, variant)
        return None
    return {
        "status": row["status"],
        "stl": bytes(row["stl"]) if row["stl"] is not None else None,
        "meta": json.loads(row["meta_json"]) if row["meta_json"] else None,
        "updated_at": row["updated_at"],
    }


def put_stl(design_id: str, source: str, stl: bytes | None, variant: str = "", meta: dict | None = None,
            status: str = "ok") -> str:
    ts = _now()
    with _db() as con:
        con.execute(
            "INSERT OR REPLACE INTO part_stl (design_id, source, variant, status, stl, meta_json, updated_at) "
            "VALUES (?, ?, ?, ?, ?, ?, ?)",
            (design_id, source, variant, status, sqlite3.Binary(stl) if stl is not None else None,
             json.dumps(meta) if meta is not None else None, ts),
        )
    logger.info("part_stl %s/%s%s saved: %s, %d bytes", design_id, source, f"/{variant}" if variant else "",
                status, len(stl) if stl else 0)
    return ts
