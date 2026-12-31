"""Maps LEGO part names (as listed on brickbaginventory.com) to parametric brick definitions."""
from __future__ import annotations

import re

_RECT = re.compile(r"^(Brick|Plate|Tile) (\d+) x (\d+)(?: x (\d+))?$")
_ROUND = re.compile(r"^(Brick|Plate|Tile), Round (\d+) x (\d+)$")
MAX_STUDS = 16


def params_for_part(name: str) -> dict | None:
    """Return BrickParams overrides for a supported part name, else None.

    Supported: plain Brick/Plate/Tile W x L (x H) and Round Brick/Plate/Tile N x N.
    Modified parts, slopes, Technic, windows etc. are not generated yet.
    """
    name = name.strip()
    m = _RECT.match(name)
    if m:
        kind, a, b, h = m.group(1), int(m.group(2)), int(m.group(3)), m.group(4)
        if max(a, b) > MAX_STUDS:
            return None
        plates = {"Brick": 3, "Plate": 1, "Tile": 1}[kind]
        if h and kind == "Brick":
            plates = 3 * int(h)
        elif h:
            return None
        return {"studs_x": a, "studs_y": b, "plates_high": plates, "studs": kind != "Tile"}
    m = _ROUND.match(name)
    if m and m.group(2) == m.group(3) and int(m.group(2)) <= MAX_STUDS:
        kind = m.group(1)
        return {
            "round": True,
            "studs_x": int(m.group(2)),
            "studs_y": int(m.group(2)),
            "plates_high": 3 if kind == "Brick" else 1,
            "studs": kind != "Tile",
        }
    return None
