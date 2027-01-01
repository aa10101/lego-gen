import logging
import os
import re
import tempfile
import time

from fastapi import FastAPI, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import Response
from pydantic import BaseModel, Field

from .logging_setup import setup_logging

setup_logging()

from . import activity, export, reconstruct, scraper, store  # noqa: E402  (after logging is configured)
from .brick import BrickParams, brick_to_stl  # noqa: E402
from .parts import params_for_part  # noqa: E402

logger = logging.getLogger("lego.api")
access_log = logging.getLogger("lego.access")
frontend_log = logging.getLogger("lego.frontend")

app = FastAPI(title="Lego Brick Generator")


@app.middleware("http")
async def _access_log(request: Request, call_next):
    """One access-log line per API call (the activity polling is too chatty and is skipped)."""
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        logger.exception("Unhandled error in %s %s", request.method, request.url.path)
        raise
    ms = (time.perf_counter() - t0) * 1000
    if request.url.path != "/api/activity":
        level = logging.WARNING if response.status_code >= 500 else logging.INFO
        access_log.log(level, "%s %s%s -> %d in %.0f ms", request.method, request.url.path,
                       f"?{request.url.query}" if request.url.query else "", response.status_code, ms)
    return response
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:4200"],
    allow_methods=["*"],
    allow_headers=["*"],
    expose_headers=["X-Source", "X-Saved-At", "Content-Disposition"],
)

_PART_ID = re.compile(r"[\w-]{2,20}")


def _fail(code: int, msg: str, exc: BaseException | None = None) -> HTTPException:
    """Report an error to the UI activity panel and the logs (with stack trace for unexpected ones)."""
    activity.log(msg, "error")
    if exc is not None and not isinstance(exc, scraper.ScrapeError):
        logger.error("%s", msg, exc_info=exc)
    return HTTPException(code, msg)


def _scrape_fail(e: Exception, what: str) -> HTTPException:
    """Map scraper exceptions to HTTP errors: timeout 504, known problem 404, anything else 502."""
    if isinstance(e, scraper.ScrapeTimeout):
        return _fail(504, str(e))
    if isinstance(e, scraper.ScrapeError):
        return _fail(404, str(e))
    return _fail(502, f"{what} failed: {e}", e)


class ClientLogEntry(BaseModel):
    level: str = Field("info", pattern="^(debug|info|warn|error)$")
    message: str = Field(..., max_length=2000)
    context: dict | None = None


class ClientLogBatch(BaseModel):
    entries: list[ClientLogEntry] = Field(..., max_length=50)


@app.post("/api/client-log", status_code=204)
def client_log(batch: ClientLogBatch) -> Response:
    """Errors and failed calls reported by the browser, written to frontend.log."""
    levels = {"debug": logging.DEBUG, "info": logging.INFO, "warn": logging.WARNING, "error": logging.ERROR}
    for e in batch.entries:
        ctx = ""
        if e.context:
            ctx = " " + str({k: v for k, v in list(e.context.items())[:10]})[:1000]
        frontend_log.log(levels[e.level], "%s%s", e.message, ctx)
    return Response(status_code=204)


def _check_part_id(part_id: str) -> None:
    if not _PART_ID.fullmatch(part_id):
        raise _fail(422, "Invalid part id")


def _stl_response(data: bytes, filename: str, source: str, saved_at: str | None) -> Response:
    headers = {"Content-Disposition": f'attachment; filename="{filename}"', "X-Source": source}
    if saved_at:
        headers["X-Saved-At"] = saved_at
    return Response(data, media_type="model/stl", headers=headers)


def _stl_bytes(p: BrickParams) -> bytes:
    fd, path = tempfile.mkstemp(suffix=".stl")
    os.close(fd)
    try:
        brick_to_stl(p, path)
        with open(path, "rb") as f:
            return f.read()
    except ValueError as e:
        raise _fail(422, str(e))
    finally:
        os.remove(path)


@app.get("/api/activity")
def activity_events(after: int = 0) -> dict:
    """Backend progress steps newer than `after` (event id)."""
    events, last = activity.since(after)
    return {"events": events, "last": last}


@app.get("/api/defaults")
def defaults() -> dict:
    return BrickParams().model_dump()


def _parametric(p: BrickParams, part_id: str | None, refresh: bool = False) -> tuple[bytes, str, str | None]:
    """Parametric STL (data, source 'db'|'live', saved_at). With part_id it is cached in the DB
    per part and per set of parameters."""
    variant = store.params_variant(p.model_dump())
    if part_id and not refresh:
        row = store.get_stl(part_id, "parametric", variant)
        if row and row["status"] == "ok":
            activity.log(f"Parametric STL for {part_id} loaded from DB (saved {row['updated_at']})", "ok")
            return row["stl"], "db", row["updated_at"]
    activity.log(f"Generating parametric STL {p.studs_x}x{p.studs_y}, {p.plates_high} plate(s) high")
    data = _stl_bytes(p)
    activity.log(f"Parametric STL ready ({len(data) // 1024} KB)", "ok")
    saved = None
    if part_id:
        saved = store.put_stl(part_id, "parametric", data, variant, meta=p.model_dump())
        activity.log(f"Saved parametric STL for {part_id} to DB", "ok")
    return data, "live", saved


@app.post("/api/brick.stl")
def brick_stl(p: BrickParams, part_id: str | None = None, refresh: bool = False) -> Response:
    """Parametric STL. With part_id the result is stored in / served from the DB."""
    name = f"{part_id + '_' if part_id else ''}brick_{p.studs_x}x{p.studs_y}_{p.plates_high}p.stl"
    if part_id:
        _check_part_id(part_id)
    data, source, saved = _parametric(p, part_id, refresh)
    return _stl_response(data, name, source, saved)


@app.get("/api/lego-sets/{number}")
def lego_set(number: str) -> dict:
    """Look up a LEGO set on brickbaginventory.com and list its bags."""
    try:
        s = scraper.get_set(number)
    except Exception as e:
        raise _scrape_fail(e, "Site lookup")
    return {
        "number": s.number,
        "name": s.name,
        "url": s.url,
        "bags": [{"id": b.id, "label": b.label, "parts": b.parts} for b in s.bags],
    }


@app.get("/api/lego-sets/{number}/bags/{label}")
def lego_bag(number: str, label: str) -> dict:
    """Parts (LEGO part ID, color, quantity) of one bag."""
    try:
        parts = scraper.get_bag_parts(number, label)
    except Exception as e:
        raise _scrape_fail(e, "Site lookup")
    parts = [{**p, "params": params_for_part(p["name"])} for p in parts]
    return {"set": number, "bag": label, "parts": parts}


def _info_response(design_id: str, info: dict, images: list[str], source: str, saved_at: str) -> dict:
    urls = [f"/api/lego-parts/{design_id}/images/{n}" for n in images]
    return {**info, "image_url": urls[0] if urls else None, "images": urls, "source": source, "saved_at": saved_at}


@app.get("/api/lego-parts/{design_id}")
def lego_part(design_id: str, refresh: bool = False, cached_only: bool = False) -> dict:
    """Official lego.com Pick a Brick info (name, category, images) for a part ID.

    Served from the DB when present, unless refresh=true. cached_only=true never scrapes
    (404 when the part is not in the DB); used for thumbnails.
    """
    _check_part_id(design_id)
    if not refresh:
        row = store.get_info(design_id)
        if row:
            if not cached_only:
                activity.log(f"Part {design_id} info loaded from DB (saved {row['updated_at']})", "ok")
            return _info_response(design_id, row["info"], row["images"], "db", row["updated_at"])
    if cached_only:
        raise HTTPException(404, f"Part {design_id} info is not in the DB")
    try:
        info, images = scraper.lookup_lego_part(design_id)
    except Exception as e:
        raise _scrape_fail(e, "lego.com lookup")
    saved = store.put_info(design_id, info, images)
    activity.log(f"Saved part {design_id} info and {len(images)} image(s) to DB", "ok")
    return _info_response(design_id, info, [n for n, _ in images], "live", saved)


@app.get("/api/lego-parts/{design_id}/images/{name}")
def lego_part_image(design_id: str, name: str) -> Response:
    """A lego.com product image stored in the DB."""
    data = store.get_image(design_id, name)
    if data is None:
        raise HTTPException(404, "Image not found")
    return Response(data, media_type="image/png", headers={"Cache-Control": "max-age=86400"})


@app.get("/api/ldraw/{part_id}.stl")
def ldraw_stl(part_id: str, refresh: bool = False, cached_only: bool = False) -> Response:
    """Official LDraw geometry of a part as STL. Served from the DB unless refresh=true.

    A part that is not in the LDraw library is remembered too (404 from DB).
    cached_only=true never scrapes (404 when the STL is not in the DB); used for thumbnails.
    """
    _check_part_id(part_id)
    if cached_only:
        row = store.get_stl(part_id, "ldraw")
        if row and row["status"] == "ok":
            return _stl_response(row["stl"], f"{part_id}_ldraw.stl", "db", row["updated_at"])
        raise HTTPException(404, f"LDraw STL for {part_id} is not in the DB")
    if not refresh:
        row = store.get_stl(part_id, "ldraw")
        if row:
            if row["status"] == "ok":
                activity.log(f"LDraw STL for {part_id} loaded from DB (saved {row['updated_at']})", "ok")
                return _stl_response(row["stl"], f"{part_id}_ldraw.stl", "db", row["updated_at"])
            # older 'missing' records could be false negatives (page timeout) -> re-check the index
            try:
                listed = scraper.ldraw_has_part(part_id)
            except Exception as e:
                logger.warning("LDraw index check for %s failed: %s", part_id, e)
                listed = False
            if not listed:
                raise _fail(404, f"Part {part_id} is not in the LDraw library (from DB, checked {row['updated_at']})")
            activity.log(f"DB said {part_id} has no LDraw model, but the library lists it; fetching", "warn")
    try:
        data = scraper.get_ldraw_stl(part_id)
    except scraper.NotInLdraw as e:
        store.put_stl(part_id, "ldraw", None, status="missing")
        activity.log(f"Recorded in DB: {part_id} has no LDraw model", "warn")
        raise _fail(404, str(e))
    except scraper.ScrapeTimeout as e:
        raise _fail(504, str(e))  # temporary (slow page); not stored as missing
    except scraper.ScrapeError as e:
        raise _fail(503, str(e))  # temporary; not stored as missing
    except Exception as e:
        raise _fail(502, f"LDraw STL failed: {e}", e)
    saved = store.put_stl(part_id, "ldraw", data)
    activity.log(f"Saved LDraw STL for {part_id} to DB", "ok")
    return _stl_response(data, f"{part_id}_ldraw.stl", "live", saved)


# ---- Image-based reconstruction (fallback when there is no LDraw model, R7.4) ----


@app.get("/api/image-model/{part_id}.stl")
def image_model_stl(part_id: str) -> Response:
    """STL of the image-based reconstruction (run GET /api/image-model/{part_id} first)."""
    _check_part_id(part_id)
    row = store.get_stl(part_id, "image")
    if not row or row["status"] != "ok":
        raise _fail(404, f"No image-based model for {part_id} yet")
    return _stl_response(row["stl"], f"{part_id}_image.stl", "db", row["updated_at"])


@app.get("/api/image-model/{part_id}")
def image_model(part_id: str, name: str = "", refresh: bool = False) -> dict:
    """Reconstruct a part from its lego.com photo: edge detection -> features -> parametric STL.

    `name` is an optional extra part name (e.g. from brickbaginventory) used for stud counts.
    Served from the DB unless refresh=true (which re-runs the analysis).
    """
    _check_part_id(part_id)
    if not refresh:
        row = store.get_stl(part_id, "image")
        if row and row["status"] == "ok":
            activity.log(f"Image-based model for {part_id} loaded from DB (saved {row['updated_at']})", "ok")
            return {**row["meta"], "source": "db", "saved_at": row["updated_at"]}

    activity.log(f"Image-based reconstruction of part {part_id}")
    info = lego_part(part_id)  # from DB, or scraped and stored if missing
    if not info["images"]:
        raise _fail(404, f"No lego.com image for part {part_id}")
    img_name = info["images"][0].rsplit("/", 1)[-1]
    png = store.get_image(part_id, img_name)
    if png is None:
        raise _fail(404, f"Image {img_name} missing in DB")
    activity.log(f"Running edge detection (Canny) on {img_name}")
    try:
        a = reconstruct.analyze(png, info["name"], name)
    except reconstruct.ReconstructError as e:
        raise _fail(422, f"Reconstruction failed: {e}")
    except Exception as e:
        raise _fail(500, f"Reconstruction crashed: {e}", e)
    f = a.features
    activity.log(
        f"Detected {f['top_studs']} top stud(s){' (hollow)' if f['top_studs_hollow'] else ''}, "
        f"{f['side_studs']} side stud(s){' (hollow)' if f['side_studs_hollow'] else ''}", "ok")
    p = a.params
    activity.log(
        f"Shape: {p['studs_x']}x{p['studs_y']}, {p['plates_high']} plate(s) high"
        + (f", side studs at {p['side_stud_z']} mm" if p.get("side_studs") else ""), "ok")
    for n in a.notes:
        activity.log(n, "warn")

    params = BrickParams(**a.params)
    activity.log("Generating STL from the reconstructed parameters")
    data = _stl_bytes(params)
    store.put_images(part_id, [("analysis_edges.png", a.edges_png), ("analysis_detect.png", a.detect_png)])
    meta = {
        "part_id": part_id,
        "lego_name": info["name"],
        "name": name,
        "detected": a.params,
        "params": params.model_dump(),
        "features": a.features,
        "measurements": a.measurements,
        "notes": a.notes,
        "edges_image": f"/api/lego-parts/{part_id}/images/analysis_edges.png",
        "detect_image": f"/api/lego-parts/{part_id}/images/analysis_detect.png",
        "photo": info["images"][0],
        "stl_url": f"/api/image-model/{part_id}.stl",
    }
    saved = store.put_stl(part_id, "image", data, meta=meta)
    activity.log(f"Saved image-based model for {part_id} to DB ({len(data) // 1024} KB STL)", "ok")
    return {**meta, "source": "live", "saved_at": saved}


# ---- STL export: individual STL files or one 3MF plate file (R13) ----


def _export_stl_for(item: export.ExportItem) -> bytes:
    """The STL of one set item, as the viewer would show it.

    Parametric items: generated (cached in the DB per part + parameters). Read-only items: the LDraw
    model from the DB, fetched if missing; parts without an LDraw model use the image-based model.
    """
    if item.kind == "parametric":
        if item.partId:
            _check_part_id(item.partId)
        try:
            p = BrickParams(**{**BrickParams().model_dump(), **(item.params or {})})
        except ValueError as e:
            raise ValueError(f"invalid parameters: {e}") from e
        data, _, _ = _parametric(p, item.partId)
        return data
    if not item.partId:
        raise ValueError("read-only item without part id")
    _check_part_id(item.partId)
    row = store.get_stl(item.partId, "ldraw")
    if row and row["status"] == "ok":
        return row["stl"]
    if not (row and row["status"] == "missing"):
        try:
            data = scraper.get_ldraw_stl(item.partId)
            store.put_stl(item.partId, "ldraw", data)
            return data
        except scraper.NotInLdraw:
            store.put_stl(item.partId, "ldraw", None, status="missing")
    img = store.get_stl(item.partId, "image")
    if img and img["status"] == "ok":
        activity.log(f"Export: {item.partId} has no LDraw model, using the image-based model", "warn")
        return img["stl"]
    raise ValueError("no LDraw model and no image-based model yet (open it once with 'From image')")


@app.post("/api/export")
def export_start(req: export.ExportRequest) -> dict:
    """Start an export job; poll GET /api/export/{id} for progress and the result."""
    try:
        job = export.start(req, _export_stl_for)
    except ValueError as e:
        raise _fail(422, str(e))
    return export.status(job)


def _job(job_id: str) -> export.Job:
    job = export.get(job_id)
    if job is None:
        raise HTTPException(404, "Export job not found (it may have expired)")
    return job


@app.get("/api/export/{job_id}")
def export_status(job_id: str) -> dict:
    return export.status(_job(job_id))


@app.get("/api/export/{job_id}/download")
def export_download(job_id: str) -> Response:
    """The finished export: a ZIP of STL files, or the 3MF file."""
    job = _job(job_id)
    if job.state != "done" or job.result is None:
        raise HTTPException(409, f"Export is {job.state}")
    return Response(job.result, media_type=job.result_type,
                    headers={"Content-Disposition": f'attachment; filename="{job.result_name}"'})


@app.get("/api/export/{job_id}/files/{index}")
def export_file(job_id: str, index: int) -> Response:
    """One STL file of a finished STL export (the UI writes them into the chosen folder)."""
    job = _job(job_id)
    if job.state != "done" or not 0 <= index < len(job.files):
        raise HTTPException(404, "File not found")
    name, data = export.file_bytes(job, index)
    return Response(data, media_type="model/stl", headers={"Content-Disposition": f'attachment; filename="{name}"'})

# ---- Bambu Studio printer template for 3MF exports (R13.4.8) ----

MAX_TEMPLATE_BYTES = 100 * 1024 * 1024


@app.get("/api/bambu-template")
def bambu_template_get() -> dict:
    """The stored printer template (printer, bed size, Bambu Studio version), or {"template": null}."""
    return {"template": export.template_info(export.load_template())}


@app.put("/api/bambu-template")
async def bambu_template_put(request: Request, filename: str = "template.3mf") -> dict:
    """Store a Bambu Studio project (.3mf) as printer template; the raw file is the request body."""
    data = await request.body()
    if not data:
        raise _fail(422, "Empty file")
    if len(data) > MAX_TEMPLATE_BYTES:
        raise _fail(413, "Template file is larger than 100 MB")
    try:
        tpl = await run_in_threadpool(export.save_template, data, filename[:200])
    except export.TemplateError as e:
        raise _fail(422, f"Not usable as Bambu printer template: {e}")
    return {"template": export.template_info(tpl)}


@app.delete("/api/bambu-template", status_code=204)
def bambu_template_delete() -> Response:
    export.delete_template()
    activity.log("Bambu printer template removed")
    return Response(status_code=204)
