"""STL export of a set (R13): individual STL files, or one 3MF file with the items
arranged on print plates (Bambu Studio / Orca / PrusaSlicer read standard 3MF).

Exports run as background jobs: a whole set can take longer than the UI's 20 s request
limit (parametric generation, fetching missing LDraw models). The UI polls the job.
"""
from __future__ import annotations

import io
import logging
import re
import struct
import threading
import time
import uuid
import zipfile
from dataclasses import dataclass, field
from typing import Callable

import numpy as np
from pydantic import BaseModel, Field

from .activity import log

logger = logging.getLogger("lego.export")

MAX_PIECES = 2000  # sanity limit for one export


# ---------- request model ----------


class ExportItem(BaseModel):
    name: str = Field(..., max_length=200)
    kind: str = Field(..., pattern="^(parametric|stl)$")
    quantity: int = Field(1, ge=1, le=999)
    params: dict | None = None
    partId: str | None = Field(None, max_length=20)


class PlateOptions(BaseModel):
    bed_width: float = Field(256, gt=20, le=2000, description="Print bed X size, mm")
    bed_depth: float = Field(256, gt=20, le=2000, description="Print bed Y size, mm")
    spacing: float = Field(6, ge=0, le=100, description="Distance between items, mm")
    edge_margin: float = Field(5, ge=0, le=100, description="Free border along the bed edges, mm")
    allow_rotation: bool = Field(True, description="Turn items by 90 degrees for a better fit")
    order: str = Field("largest", pattern="^(largest|set)$", description="Arrange largest first, or in set order")
    center: bool = Field(True, description="Center the arrangement on each plate")
    multiple_plates: bool = Field(True, description="Use more plates when the items do not fit on one")
    instances: bool = Field(True, description="Copies of an item share one object (smaller file)")


class ExportRequest(BaseModel):
    format: str = Field(..., pattern="^(stl|3mf)$")
    name: str = Field("set", max_length=120)
    items: list[ExportItem] = Field(..., min_length=1, max_length=500)
    plate: PlateOptions = PlateOptions()


# ---------- meshes ----------


@dataclass
class Mesh:
    vertices: np.ndarray  # (n, 3) float, centered in x/y, z min = 0
    triangles: np.ndarray  # (m, 3) int
    size: tuple[float, float, float]


def parse_stl(data: bytes) -> np.ndarray:
    """Triangles of a binary or ASCII STL as an (m, 3, 3) float array."""
    if len(data) >= 84:
        n = struct.unpack("<I", data[80:84])[0]
        if 84 + 50 * n == len(data):
            rec = np.frombuffer(data, dtype=np.dtype([("n", "<3f4"), ("v", "<9f4"), ("a", "<u2")]), count=n, offset=84)
            return rec["v"].reshape(-1, 3, 3).astype(np.float64)
    text = data.decode("ascii", errors="ignore")
    nums = re.findall(r"vertex\s+(\S+)\s+(\S+)\s+(\S+)", text)
    if not nums or len(nums) % 3:
        raise ValueError("not a valid STL")
    return np.array(nums, dtype=np.float64).reshape(-1, 3, 3)


def to_mesh(stl: bytes) -> Mesh:
    tris = parse_stl(stl)
    if not len(tris):
        raise ValueError("empty STL")
    pts = tris.reshape(-1, 3)
    # shared vertices for the 3MF mesh (STL repeats them per triangle)
    uniq, inv = np.unique(np.round(pts, 5), axis=0, return_inverse=True)
    lo, hi = uniq.min(axis=0), uniq.max(axis=0)
    shift = np.array([(lo[0] + hi[0]) / 2, (lo[1] + hi[1]) / 2, lo[2]])  # center x/y, sit on z = 0
    faces = inv.reshape(-1, 3)
    faces = faces[(faces[:, 0] != faces[:, 1]) & (faces[:, 1] != faces[:, 2]) & (faces[:, 0] != faces[:, 2])]
    size = tuple(float(v) for v in (hi - lo))
    return Mesh(vertices=uniq - shift, triangles=faces, size=size)  # type: ignore[arg-type]


# ---------- plate layout (shelf packing) ----------


@dataclass
class Placement:
    piece: int  # index into the piece list
    plate: int
    x: float  # center on the plate, mm (bed origin = front-left corner)
    y: float
    rotated: bool
    w: float  # footprint after rotation
    d: float


class LayoutError(Exception):
    pass


def arrange(footprints: list[tuple[float, float]], opt: PlateOptions) -> tuple[list[Placement], int]:
    """Shelf packing (first-fit decreasing by depth) of item footprints onto plates.

    Returns the placements and the number of plates used.
    """
    usable_w = opt.bed_width - 2 * opt.edge_margin
    usable_d = opt.bed_depth - 2 * opt.edge_margin
    if usable_w <= 0 or usable_d <= 0:
        raise LayoutError("The edge margin leaves no space on the bed")

    # orientation: long side along X when rotation is allowed (shallower shelves)
    oriented: list[tuple[int, float, float, bool]] = []
    for i, (w, d) in enumerate(footprints):
        fits = w <= usable_w and d <= usable_d
        fits_rot = d <= usable_w and w <= usable_d
        if opt.allow_rotation and fits_rot and (d > w or not fits):
            oriented.append((i, d, w, True))
        elif fits:
            oriented.append((i, w, d, False))
        else:
            raise LayoutError(f"Item {i + 1} ({w:.1f} x {d:.1f} mm) does not fit on the "
                              f"{opt.bed_width:.0f} x {opt.bed_depth:.0f} mm bed with {opt.edge_margin:.0f} mm margin")
    if opt.order == "largest":
        oriented.sort(key=lambda t: (-t[2], -t[1]))

    placements: list[Placement] = []
    # per plate: list of shelves [y, height, x_cursor]
    plates: list[list[list[float]]] = [[]]
    for idx, w, d, rot in oriented:
        placed = False
        for pi, shelves in enumerate(plates):
            for shelf in shelves:
                y, h, x = shelf
                if x + w <= usable_w + 1e-9 and d <= h + 1e-9:
                    placements.append(Placement(idx, pi, x + w / 2, y + d / 2, rot, w, d))
                    shelf[2] = x + w + opt.spacing
                    placed = True
                    break
            if placed:
                break
            y_next = (shelves[-1][0] + shelves[-1][1] + opt.spacing) if shelves else 0.0
            if y_next + d <= usable_d + 1e-9:
                shelves.append([y_next, d, w + opt.spacing])
                placements.append(Placement(idx, pi, w / 2, y_next + d / 2, rot, w, d))
                placed = True
                break
        if not placed:
            if not opt.multiple_plates:
                raise LayoutError("The items do not fit on one plate (enable more plates or use a bigger bed)")
            plates.append([[0.0, d, w + opt.spacing]])
            placements.append(Placement(idx, len(plates) - 1, w / 2, d / 2, rot, w, d))

    # from usable-area coordinates to bed coordinates (+ optional centering per plate)
    for pi in range(len(plates)):
        ps = [p for p in placements if p.plate == pi]
        if not ps:
            continue
        dx = dy = 0.0
        if opt.center:
            min_x = min(p.x - p.w / 2 for p in ps)
            max_x = max(p.x + p.w / 2 for p in ps)
            min_y = min(p.y - p.d / 2 for p in ps)
            max_y = max(p.y + p.d / 2 for p in ps)
            dx = (usable_w - (max_x - min_x)) / 2 - min_x
            dy = (usable_d - (max_y - min_y)) / 2 - min_y
        for p in ps:
            p.x += opt.edge_margin + dx
            p.y += opt.edge_margin + dy
    placements.sort(key=lambda p: p.piece)
    return placements, len(plates)


# ---------- writers ----------

_CONTENT_TYPES = """<?xml version="1.0" encoding="UTF-8"?>
<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">
 <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>
 <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>
</Types>"""
_RELS = """<?xml version="1.0" encoding="UTF-8"?>
<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">
 <Relationship Target="/3D/3dmodel.model" Id="rel0" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>
</Relationships>"""
PLATE_GAP = 0.2  # further plates are placed beside the first one, 20 % of the bed width apart


def _xml_attr(s: str) -> str:
    return (s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;"))


def write_3mf(meshes: list[tuple[str, Mesh]], pieces: list[int], placements: list[Placement],
              opt: PlateOptions, title: str) -> bytes:
    """meshes: (name, mesh) per set item; pieces[i] = item index of printed piece i."""
    out = io.StringIO()
    out.write('<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" '
              'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02">\n')
    out.write(f' <metadata name="Title">{_xml_attr(title)}</metadata>\n')
    out.write(' <metadata name="Application">Lego Generator for 3d printing</metadata>\n <resources>\n')

    def write_object(obj_id: int, name: str, mesh: Mesh) -> None:
        out.write(f'  <object id="{obj_id}" type="model" name="{_xml_attr(name)}">\n   <mesh>\n    <vertices>\n')
        out.write("".join(f'     <vertex x="{x:.5f}" y="{y:.5f}" z="{z:.5f}"/>\n' for x, y, z in mesh.vertices))
        out.write("    </vertices>\n    <triangles>\n")
        out.write("".join(f'     <triangle v1="{a}" v2="{b}" v3="{c}"/>\n' for a, b, c in mesh.triangles))
        out.write("    </triangles>\n   </mesh>\n  </object>\n")

    # object per set item (shared by its copies), or per piece when instances are off
    build: list[tuple[int, Placement]] = []
    if opt.instances:
        for item_idx, (name, mesh) in enumerate(meshes):
            if item_idx in pieces:
                write_object(item_idx + 1, name, mesh)
        build = [(pieces[p.piece] + 1, p) for p in placements]
    else:
        for p in placements:
            name, mesh = meshes[pieces[p.piece]]
            write_object(p.piece + 1, f"{name} #{p.piece + 1}", mesh)
            build.append((p.piece + 1, p))
    out.write(" </resources>\n <build>\n")
    for obj_id, p in build:
        tx = p.x + p.plate * opt.bed_width * (1 + PLATE_GAP)
        # 3MF transform "m00 m01 m02 m10 m11 m12 m20 m21 m22 m30 m31 m32" (row vectors)
        m = "0 1 0 -1 0 0 0 0 1" if p.rotated else "1 0 0 0 1 0 0 0 1"
        out.write(f'  <item objectid="{obj_id}" transform="{m} {tx:.4f} {p.y:.4f} 0" printable="1"/>\n')
    out.write(" </build>\n</model>\n")

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", _CONTENT_TYPES)
        z.writestr("_rels/.rels", _RELS)
        z.writestr("3D/3dmodel.model", out.getvalue())
    return buf.getvalue()


_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')


def safe_name(name: str) -> str:
    n = _BAD.sub("_", name).strip(" .") or "item"
    return n[:120]


def stl_file_names(items: list[ExportItem]) -> list[tuple[int, str]]:
    """(item index, file name) per printed piece: "<name>_<n>.stl", n = 1..quantity.
    Items with the same name get " (2)", " (3)" ... so no file is overwritten."""
    seen: dict[str, int] = {}
    out = []
    for i, it in enumerate(items):
        base = safe_name(it.name)
        k = seen.get(base.lower(), 0) + 1
        seen[base.lower()] = k
        if k > 1:
            base = f"{base} ({k})"
        out += [(i, f"{base}_{n}.stl") for n in range(1, it.quantity + 1)]
    return out


# ---------- jobs ----------


@dataclass
class Job:
    id: str
    request: ExportRequest
    state: str = "running"  # running | done | error
    progress: str = "starting"
    done_items: int = 0
    total_items: int = 0
    errors: list[str] = field(default_factory=list)
    files: list[tuple[str, int]] = field(default_factory=list)  # (file name, item index) for STL export
    stl: dict[int, bytes] = field(default_factory=dict)  # item index -> STL
    result: bytes | None = None
    result_name: str = ""
    result_type: str = ""
    plates: int = 0
    layout: list[dict] = field(default_factory=list)
    started: float = field(default_factory=time.time)
    finished: float | None = None


_jobs: dict[str, Job] = {}
_jobs_lock = threading.Lock()
MAX_JOBS = 5

Resolver = Callable[[ExportItem], bytes]


def start(req: ExportRequest, resolve: Resolver) -> Job:
    pieces = sum(i.quantity for i in req.items)
    if pieces > MAX_PIECES:
        raise ValueError(f"{pieces} pieces is more than the limit of {MAX_PIECES} per export")
    job = Job(id=uuid.uuid4().hex[:12], request=req, total_items=len(req.items))
    with _jobs_lock:
        _jobs[job.id] = job
        for old in sorted(_jobs.values(), key=lambda j: j.started)[:-MAX_JOBS]:
            _jobs.pop(old.id, None)  # keep memory bounded
    threading.Thread(target=_run, args=(job, resolve), name=f"export-{job.id}", daemon=True).start()
    return job


def get(job_id: str) -> Job | None:
    with _jobs_lock:
        return _jobs.get(job_id)


def _run(job: Job, resolve: Resolver) -> None:
    req = job.request
    fmt = "3MF plate file" if req.format == "3mf" else "individual STL files"
    log(f"Export '{req.name}': {len(req.items)} item(s), {sum(i.quantity for i in req.items)} piece(s) as {fmt}")
    try:
        for i, it in enumerate(req.items):
            job.progress = f"Getting model {i + 1}/{len(req.items)}: {it.name}"
            try:
                job.stl[i] = resolve(it)
            except Exception as e:  # noqa: BLE001 - reported per item
                msg = f"{it.name}: {e}"
                job.errors.append(msg)
                log(f"Export: skipped {msg}", "warn")
            job.done_items = i + 1
        if not job.stl:
            raise RuntimeError("no item could be exported")
        if req.format == "stl":
            _finish_stl(job)
        else:
            _finish_3mf(job)
        job.state = "done"
        log(f"Export '{req.name}' ready: {job.result_name}"
            + (f" ({len(job.errors)} item(s) skipped)" if job.errors else ""), "ok" if not job.errors else "warn")
    except Exception as e:  # noqa: BLE001
        job.state = "error"
        job.errors.append(str(e))
        logger.exception("export %s failed", job.id)
        log(f"Export '{req.name}' failed: {e}", "error")
    finally:
        job.finished = time.time()
        job.progress = job.state


def _finish_stl(job: Job) -> None:
    req = job.request
    job.progress = "Writing STL files"
    job.files = [(name, i) for i, name in stl_file_names(req.items) if i in job.stl]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, i in job.files:
            z.writestr(name, job.stl[i])
    job.result = buf.getvalue()
    job.result_name = f"{safe_name(req.name)}_stl.zip"
    job.result_type = "application/zip"
    log(f"Export: {len(job.files)} STL file(s) for {len(job.stl)} item(s)")


def _finish_3mf(job: Job) -> None:
    req = job.request
    job.progress = "Arranging items on the plate"
    meshes: list[tuple[str, Mesh]] = []
    for i, it in enumerate(req.items):
        if i in job.stl:
            try:
                meshes.append((it.name, to_mesh(job.stl[i])))
                continue
            except ValueError as e:
                job.errors.append(f"{it.name}: {e}")
        meshes.append((it.name, None))  # type: ignore[arg-type]
    pieces = [i for i, it in enumerate(req.items) for _ in range(it.quantity) if meshes[i][1] is not None]
    footprints = [(meshes[i][1].size[0], meshes[i][1].size[1]) for i in pieces]
    placements, plates = arrange(footprints, req.plate)
    job.plates = plates
    job.layout = [{"item": pieces[p.piece], "name": req.items[pieces[p.piece]].name, "plate": p.plate,
                   "x": round(p.x, 2), "y": round(p.y, 2), "w": round(p.w, 2), "d": round(p.d, 2),
                   "rotated": p.rotated} for p in placements]
    log(f"Export: {len(pieces)} piece(s) arranged on {plates} plate(s) "
        f"({req.plate.bed_width:.0f} x {req.plate.bed_depth:.0f} mm, spacing {req.plate.spacing:g} mm)")
    job.progress = "Writing the 3MF file"
    job.result = write_3mf(meshes, pieces, placements, req.plate, req.name)
    job.result_name = f"{safe_name(req.name)}.3mf"
    job.result_type = "model/3mf"


def status(job: Job) -> dict:
    return {
        "id": job.id,
        "state": job.state,
        "format": job.request.format,
        "progress": job.progress,
        "done_items": job.done_items,
        "total_items": job.total_items,
        "errors": job.errors,
        "files": [name for name, _ in job.files],
        "plates": job.plates,
        "layout": job.layout,
        "bed": [job.request.plate.bed_width, job.request.plate.bed_depth],
        "result_name": job.result_name,
        "result_size": len(job.result) if job.result else 0,
        "seconds": round((job.finished or time.time()) - job.started, 1),
    }


def file_bytes(job: Job, index: int) -> tuple[str, bytes]:
    name, item = job.files[index]
    return name, job.stl[item]
