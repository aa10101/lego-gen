"""Image-based reconstruction of a LEGO part (fallback when there is no LDraw model).

Pipeline (requirement R7.4):
1. segment the part from the white product-photo background,
2. Canny edge detection,
3. find stud outlines as ellipses and classify them:
   - top studs: ellipse major axis ~horizontal (circles on the horizontal top face)
   - side studs: tilted ellipses (circles on a vertical face)
   - hollow vs solid: dark ellipse center
4. measure in millimetres using the stud pitch (8 mm) and stud diameter (4.8 mm)
   as the scale, then snap to standard LEGO values,
5. combine with the part name (stud counts, brick/plate/tile) into BrickParams.

lego.com shows one angled photo per element, so hidden features (underside,
tubes) follow the standard LEGO construction rules, not the image.
"""
from __future__ import annotations

import logging
import math
import re
import time
from dataclasses import dataclass, field

import cv2
import numpy as np

logger = logging.getLogger("lego.reconstruct")

PITCH = 8.0
PLATE = 3.2
STUD_D = 4.8
LDU = 0.4  # LDraw unit; LEGO geometry is designed on this grid
HOLLOW_STUD_HOLE_D = 3.2  # standard inner diameter of a hollow stud
STUD_LEN = 1.6  # how far a stud sticks out (LDraw: 4 LDU)


class ReconstructError(Exception):
    pass


@dataclass
class Ellipse:
    cx: float
    cy: float
    major: float
    minor: float
    major_angle: float  # degrees from image x axis, 0..180
    center_l: float = 0.0  # mean brightness at the center
    rim_l: float = 0.0  # mean brightness over the ellipse

    @property
    def ratio(self) -> float:
        return self.minor / self.major

    @property
    def horizontal(self) -> bool:
        a = self.major_angle % 180
        return a < 25 or a > 155

    part_l: float = 255.0  # median brightness of the whole part (set after detection)

    @property
    def hollow(self) -> bool:
        # A hole is a dark spot compared with the part's surface. (The detected outline may be
        # the hole itself, so comparing with the ellipse rim alone is not enough.)
        return self.center_l < 0.5 * self.part_l


@dataclass
class Analysis:
    params: dict
    features: dict
    measurements: dict
    notes: list[str] = field(default_factory=list)
    edges_png: bytes = b""
    detect_png: bytes = b""


# ---------- name parsing ----------

_DIMS = re.compile(r"(\d+)\s*[xX]\s*(\d+)(?:\s*[xX]\s*(\d+)(?:\s*/\s*3)?)?")


def parse_name(*names: str) -> dict:
    """Stud counts and part type from lego.com / brickbaginventory names."""
    out: dict = {}
    for n in names:
        if not n:
            continue
        low = n.lower()
        m = _DIMS.search(n)
        if m and "studs_x" not in out:
            a, b = int(m.group(1)), int(m.group(2))
            out["studs_x"], out["studs_y"] = max(a, b), min(a, b)  # length along X
        if "kind" not in out:
            for k in ("tile", "plate", "brick"):
                if re.search(rf"\b{k}", low):
                    out["kind"] = k
                    break
        if "side" in low or "knobs" in low or "studs on" in low:
            out["side_hint"] = True
    return out


# ---------- image analysis ----------


def _segment(bgr: np.ndarray) -> np.ndarray:
    h, w = bgr.shape[:2]
    near_white = (bgr.min(axis=2) > 235).astype(np.uint8) * 255
    ff = near_white.copy()
    m = np.zeros((h + 2, w + 2), np.uint8)
    for x, y in [(0, 0), (w - 1, 0), (0, h - 1), (w - 1, h - 1)]:
        if ff[y, x] == 255:
            cv2.floodFill(ff, m, (x, y), 128)
    mask = (ff != 128).astype(np.uint8) * 255
    if cv2.countNonZero(mask) < 0.02 * h * w:
        raise ReconstructError("Could not separate the part from the image background")
    return mask


def _find_ellipses(gray: np.ndarray, edges: np.ndarray, part_w: int) -> list[Ellipse]:
    cnts, _ = cv2.findContours(edges, cv2.RETR_LIST, cv2.CHAIN_APPROX_NONE)
    cands: list[Ellipse] = []
    for c in cnts:
        if len(c) < 25:
            continue
        (cx, cy), (a1, a2), ang = cv2.fitEllipse(c)
        major, minor = max(a1, a2), min(a1, a2)
        if not (0.06 * part_w < major < 0.3 * part_w) or minor < 8:
            continue
        poly = cv2.ellipse2Poly((int(cx), int(cy)), (int(a1 / 2), int(a2 / 2)), int(ang), 0, 360, 5)
        err = np.mean([abs(cv2.pointPolygonTest(poly, (float(p[0][0]), float(p[0][1])), True)) for p in c[::3]])
        cover = cv2.arcLength(c, False) / (math.pi * (a1 + a2) / 2)
        if err > 3 or cover < 0.5:
            continue
        # OpenCV angle belongs to the first axis (a1)
        major_angle = ang if a1 >= a2 else ang + 90
        cands.append(Ellipse(cx, cy, major, minor, major_angle % 180))
    # concentric outlines (stud rim, hole, logo) -> keep the largest per center
    cands.sort(key=lambda e: -e.major)
    studs: list[Ellipse] = []
    for e in cands:
        if all(math.hypot(e.cx - s.cx, e.cy - s.cy) > 0.25 * s.major for s in studs):
            studs.append(e)
    for s in studs:
        cx, cy, r = int(s.cx), int(s.cy), max(2, int(0.25 * s.minor))
        s.center_l = float(np.mean(gray[cy - r:cy + r + 1, cx - r:cx + r + 1]))
        fill = cv2.ellipse(np.zeros_like(gray), ((s.cx, s.cy), (s.major, s.minor), s.major_angle), 255, -1)
        s.rim_l = float(np.mean(gray[fill > 0]))
    return studs


def _row_pitch_px(row: list[Ellipse]) -> tuple[float, np.ndarray]:
    """Mean distance between neighbouring stud centers and the row direction."""
    pts = np.array([[e.cx, e.cy] for e in row])
    if len(pts) < 2:
        return 0.0, np.array([1.0, 0.0])
    d = pts[-1] - pts[0]
    u = d / (np.linalg.norm(d) or 1)
    order = np.argsort(pts @ u)
    pts = pts[order]
    steps = np.linalg.norm(np.diff(pts, axis=0), axis=1)
    return float(np.median(steps)), u


def _snap(v: float, step: float) -> float:
    return round(round(v / step) * step, 2)


def analyze(png: bytes, *names: str) -> Analysis:
    t0 = time.perf_counter()
    bgr = cv2.imdecode(np.frombuffer(png, np.uint8), cv2.IMREAD_COLOR)
    if bgr is None:
        raise ReconstructError("Image could not be decoded")
    notes: list[str] = []
    hint = parse_name(*names)

    mask = _segment(bgr)
    x0, y0, bw, bh = cv2.boundingRect(mask)
    gray = cv2.cvtColor(bgr, cv2.COLOR_BGR2GRAY)
    edges = cv2.Canny(cv2.GaussianBlur(gray, (5, 5), 1.2), 30, 90)
    inner_edges = edges.copy()
    inner_edges[cv2.erode(mask, np.ones((5, 5), np.uint8)) == 0] = 0  # ignore the silhouette for studs

    studs = _find_ellipses(gray, inner_edges, bw)
    part_l = float(np.median(gray[mask > 0]))
    for s in studs:
        s.part_l = part_l
    top = sorted([s for s in studs if s.horizontal], key=lambda s: s.cx)
    side = sorted([s for s in studs if not s.horizontal], key=lambda s: s.cx)

    # ---- scale ----
    meas: dict = {"part_bbox_px": [x0, y0, bw, bh]}
    pitch_px, u = _row_pitch_px(top if len(top) >= 2 else side)
    if top:
        # major axis of a top-stud ellipse is not foreshortened -> true scale
        px_per_mm = float(np.median([s.major for s in top])) / STUD_D
        elev = math.degrees(math.asin(min(1.0, float(np.median([s.ratio for s in top])))))
    elif pitch_px:
        px_per_mm = pitch_px / PITCH
        elev = 30.0
        notes.append("No top studs found; scale taken from the side-stud spacing")
    else:
        raise ReconstructError("No studs found in the image")
    z_px_per_mm = px_per_mm * math.cos(math.radians(elev))  # vertical axis projects with cos(elevation)
    meas.update(px_per_mm=round(px_per_mm, 2), camera_elevation_deg=round(elev, 1),
                stud_pitch_px=round(pitch_px, 1))

    # ---- stud counts ----
    studs_x = hint.get("studs_x") or max(len(top), len(side), 1)
    studs_y = hint.get("studs_y") or 1
    if top and len(top) != studs_x * (1 if studs_y == 1 else studs_y):
        notes.append(f"Image shows {len(top)} top stud(s), name says {studs_x}x{studs_y}; using the name")
    if not hint.get("studs_x"):
        notes.append("No size in the part name; stud count taken from the image")

    # ---- height from the front-left vertical silhouette edge ----
    cols = np.where(mask.any(axis=0))[0]
    left_x = int(cols[0]) + 3
    col = np.where(mask[:, left_x] > 0)[0]
    left_edge_px = float(col[-1] - col[0]) if len(col) else 0.0
    height_mm = left_edge_px / z_px_per_mm if z_px_per_mm else 0.0
    plates = max(1, round(height_mm / PLATE))
    meas.update(left_edge_px=round(left_edge_px, 1), height_mm=round(height_mm, 2))
    kind = hint.get("kind")
    if kind == "brick" and plates < 3:
        notes.append(f"Measured {plates} plate(s) but name says brick; using 3")
        plates = 3
    if kind in ("plate", "tile") and plates != 1:
        notes.append(f"Measured {plates} plates but name says {kind}; using 1")
        plates = 1

    params: dict = {"studs_x": studs_x, "studs_y": studs_y, "plates_high": plates,
                    "studs": kind != "tile" and (bool(top) or kind is None)}
    if top:
        params["stud_hole_diameter"] = HOLLOW_STUD_HOLE_D if all(s.hollow for s in top) else 0.0

    # ---- side studs ----
    if side:
        params["side_studs"] = True
        bottoms = []
        for s in side:
            colm = np.where(mask[:, int(s.cx)] > 0)[0]
            if len(colm):
                bottoms.append((colm[-1] - s.cy) / z_px_per_mm)
        # Height above the face's bottom edge = vertical px / vertical scale. The detected circle is
        # the stud *tip* (rim or hole), which sticks out STUD_LEN towards the camera; seen from above
        # it projects lower by STUD_LEN * cos(azimuth) * tan(elevation), so add that back.
        # Azimuth of the length axis follows from the top-stud row slope: slope = tan(az) * sin(elev).
        z_face = float(np.median(bottoms)) if bottoms else plates * PLATE / 2
        slope = abs(float(u[1] / u[0])) if abs(u[0]) > 1e-6 else 0.0
        az = math.atan(slope / max(math.sin(math.radians(elev)), 1e-3))
        tip_shift = STUD_LEN * math.cos(az) * math.tan(math.radians(elev))
        z_mm = z_face + tip_shift
        center_mm = plates * PLATE - z_mm
        params["side_stud_z"] = _snap(z_mm, LDU)
        meas.update(camera_azimuth_deg=round(math.degrees(az), 1), side_stud_tip_shift_mm=round(tip_shift, 2))
        hollow = sum(s.hollow for s in side) > len(side) / 2
        params["side_stud_hole_diameter"] = HOLLOW_STUD_HOLE_D if hollow else 0.0
        meas.update(side_stud_center_from_bottom_mm=round(z_mm, 2), side_stud_center_from_top_mm=round(center_mm, 2))
        if hollow:
            # the detected outline of a hollow side stud is usually its hole
            meas["side_stud_hole_measured_mm"] = round(float(np.median([s.major for s in side])) / px_per_mm, 2)
        if len(side) != studs_x:
            notes.append(f"Found {len(side)} side stud(s) for a length of {studs_x}")
        along = abs(float(np.dot(_row_pitch_px(side)[1], u))) if len(side) >= 2 else 1.0
        if along < 0.8:
            notes.append("Side studs are not parallel to the length; placed on the long face anyway")
    elif hint.get("side_hint"):
        notes.append("Name mentions side studs but none were detected in the image")

    features = {
        "top_studs": len(top),
        "top_studs_hollow": bool(top) and all(s.hollow for s in top),
        "side_studs": len(side),
        "side_studs_hollow": bool(side) and sum(s.hollow for s in side) > len(side) / 2,
        "ellipses": [
            {"cx": round(s.cx), "cy": round(s.cy), "major": round(s.major), "minor": round(s.minor),
             "angle": round(s.major_angle), "type": "top" if s.horizontal else "side", "hollow": s.hollow}
            for s in studs
        ],
    }

    # ---- debug images ----
    edges_vis = cv2.cvtColor(255 - edges, cv2.COLOR_GRAY2BGR)
    vis = bgr.copy()
    for s in studs:
        color = (60, 180, 60) if s.horizontal else (0, 140, 255)
        cv2.ellipse(vis, ((s.cx, s.cy), (s.major, s.minor), s.major_angle), color, 3)
        cv2.ellipse(edges_vis, ((s.cx, s.cy), (s.major, s.minor), s.major_angle), color, 2)
        label = ("top" if s.horizontal else "side") + (" hollow" if s.hollow else "")
        cv2.putText(vis, label, (int(s.cx - 30), int(s.cy - s.minor / 2 - 6)), cv2.FONT_HERSHEY_SIMPLEX, 0.5, color, 2)
    cv2.line(vis, (left_x, int(col[0])), (left_x, int(col[-1])), (255, 0, 0), 3)
    cv2.putText(vis, f"{height_mm:.1f} mm", (left_x + 6, int((col[0] + col[-1]) / 2)), cv2.FONT_HERSHEY_SIMPLEX, 0.6, (255, 0, 0), 2)
    ok1, e_png = cv2.imencode(".png", edges_vis)
    ok2, d_png = cv2.imencode(".png", vis)

    logger.info("analyze %s: %d ellipse(s), top=%d side=%d -> %s; %s; notes=%s (%.0f ms)",
                names[0] if names else "?", len(studs), len(top), len(side), params, meas, notes,
                (time.perf_counter() - t0) * 1000)
    return Analysis(params=params, features=features, measurements=meas, notes=notes,
                    edges_png=e_png.tobytes() if ok1 else b"", detect_png=d_png.tobytes() if ok2 else b"")
