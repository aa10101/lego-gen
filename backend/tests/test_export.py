import io
import time
import xml.etree.ElementTree as ET
import zipfile

import pytest
from fastapi.testclient import TestClient

from app import export, main, store
from app.brick import BrickParams

NS = {"m": "http://schemas.microsoft.com/3dmanufacturing/core/2015/02"}


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "test.db")
    return TestClient(main.app)


def _item(name, qty=1, **params):
    return export.ExportItem(name=name, kind="parametric", quantity=qty, params=params)


def test_stl_file_names_have_number_suffix_and_never_clash():
    names = export.stl_file_names([_item("3460 Plate 1 x 8 (Black)", 3), _item("2x4 brick"), _item("2x4 brick", 2),
                                   _item('bad/name:*?')])
    assert [n for _, n in names] == [
        "3460 Plate 1 x 8 (Black)_1.stl", "3460 Plate 1 x 8 (Black)_2.stl", "3460 Plate 1 x 8 (Black)_3.stl",
        "2x4 brick_1.stl", "2x4 brick (2)_1.stl", "2x4 brick (2)_2.stl", "bad_name__1.stl"]


def _overlap(a, b):
    return abs(a.x - b.x) * 2 < a.w + b.w and abs(a.y - b.y) * 2 < a.d + b.d


def test_arrange_keeps_spacing_margin_and_uses_more_plates():
    opt = export.PlateOptions(bed_width=100, bed_depth=100, spacing=5, edge_margin=4)
    fps = [(31.8, 15.8)] * 12 + [(63.8, 7.8)] * 3  # 2x4-ish and 1x8-ish footprints
    pl, plates = export.arrange(fps, opt)
    assert len(pl) == 15 and plates >= 2
    for p in pl:  # inside the bed minus the margin
        assert p.x - p.w / 2 >= 4 - 1e-6 and p.x + p.w / 2 <= 96 + 1e-6
        assert p.y - p.d / 2 >= 4 - 1e-6 and p.y + p.d / 2 <= 96 + 1e-6
    for a in pl:  # no overlaps, at least `spacing` apart on the same plate
        for b in pl:
            if a is not b and a.plate == b.plate:
                assert not _overlap(a, b)
                gap_x = abs(a.x - b.x) - (a.w + b.w) / 2
                gap_y = abs(a.y - b.y) - (a.d + b.d) / 2
                assert max(gap_x, gap_y) >= 5 - 1e-6


def test_arrange_rotates_long_items_and_reports_items_that_do_not_fit():
    opt = export.PlateOptions(bed_width=60, bed_depth=120, spacing=2, edge_margin=2)
    (p,), _ = export.arrange([(20, 100)], opt)
    assert not p.rotated  # only fits as it is
    (p,), _ = export.arrange([(100, 20)], opt)
    assert p.rotated and p.w == 20 and p.d == 100  # turned to fit the narrow bed
    with pytest.raises(export.LayoutError, match="does not fit"):
        export.arrange([(150, 150)], opt)
    with pytest.raises(export.LayoutError, match="one plate"):
        export.arrange([(50, 50)] * 5, export.PlateOptions(bed_width=60, bed_depth=60, multiple_plates=False))


def _fake_template(printer="Bambu Lab X2D 0.4 nozzle", area=("0x0", "256x0", "256x256", "0x256")):
    import json
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        z.writestr("3D/3dmodel.model", '<model><metadata name="Application">BambuStudio-02.06.00.51</metadata></model>')
        z.writestr("Metadata/project_settings.config", json.dumps({
            "printer_settings_id": printer, "printer_model": "Bambu Lab X2D", "printable_area": list(area),
            "nozzle_diameter": ["0.4", "0.4"], "version": "02.06.00.51"}))
    return buf.getvalue()


def test_plate_grid_matches_bambu_studio():
    # measured with the Bambu Studio 2.8 CLI: 5 plates on a 200 mm bed -> 3 columns, stride 240 mm, rows go to -Y
    assert [export.plate_columns(n) for n in (1, 2, 3, 4, 5, 9, 10)] == [1, 2, 2, 2, 3, 3, 4]
    assert [export.plate_origin(i, 5, 200, 200) for i in range(5)] == [
        (0, 0), (240, 0), (480, 0), (0, -240), (240, -240)]


def _read_3mf(data):
    z = zipfile.ZipFile(io.BytesIO(data))
    root = ET.fromstring(z.read("3D/3dmodel.model"))
    cfg = ET.fromstring(z.read("Metadata/model_settings.config"))
    return z, root, cfg


def test_3mf_is_a_bambu_project_with_plates():
    stl = main._stl_bytes(BrickParams(studs_x=2, studs_y=4))
    mesh = export.to_mesh(stl)
    assert abs(mesh.size[0] - 15.8) < 0.01 and abs(mesh.size[1] - 31.8) < 0.01 and mesh.vertices[:, 2].min() == 0
    opt = export.PlateOptions(bed_width=60, bed_depth=60)
    pl, plates = export.arrange([mesh.size[:2]] * 5, opt)
    assert plates == 3  # 2 bricks fit per 60 mm plate with 6 mm spacing
    data = export.write_3mf([("2x4 brick", mesh)], [0] * 5, pl, opt, "test", plates=plates)
    z, root, cfg = _read_3mf(data)
    assert root.get("requiredextensions") == "p"
    objs = root.findall("m:resources/m:object", NS)
    assert len(objs) == 5 and all(o.find("m:components/m:component", NS) is not None for o in objs)
    assert [n for n in z.namelist() if n.startswith("3D/Objects/")] == ["3D/Objects/object_1.model"]  # shared mesh
    items = root.findall("m:build/m:item", NS)
    assert len(items) == 5
    plate_of = {}
    for plate in cfg.findall("plate"):
        pid = int(plate.find("metadata[@key='plater_id']").get("value"))
        for inst in plate.findall("model_instance"):
            plate_of[inst.find("metadata[@key='object_id']").get("value")] = pid
    assert sorted(set(plate_of.values())) == [1, 2, 3] and len(plate_of) == 5
    for it in items:  # every piece lies inside the area of its own plate
        x, y = (float(v) for v in it.get("transform").split()[9:11])
        ox, oy = export.plate_origin(plate_of[it.get("objectid")] - 1, plates, 60, 60)
        assert ox <= x <= ox + 60 and oy <= y <= oy + 60
    assert "Metadata/project_settings.config" not in z.namelist()  # no template given


def test_template_gives_bed_size_and_project_settings(client):
    r = client.put("/api/bambu-template?filename=x2d.3mf", content=_fake_template())
    assert r.status_code == 200 and r.json()["template"]["bed"] == [256, 256]
    assert client.get("/api/bambu-template").json()["template"]["printer_settings_id"] == "Bambu Lab X2D 0.4 nozzle"
    items = [{"name": "2x2 plate", "kind": "parametric", "quantity": 2, "params": {"studs_x": 2, "studs_y": 2, "plates_high": 1}}]
    s = _wait(client, client.post("/api/export", json={"format": "3mf", "items": items,
                                                        "plate": {"bed_width": 100, "bed_depth": 100}}).json()["id"])
    assert s["state"] == "done" and s["bed"] == [256, 256] and "X2D" in s["template"]
    z, root, _ = _read_3mf(client.get(f"/api/export/{s['id']}/download").content)
    assert "Metadata/project_settings.config" in z.namelist()
    assert root.find("m:metadata[@name='Application']", NS).text == "BambuStudio-02.06.00.51"
    bad = client.put("/api/bambu-template", content=b"not a zip")
    assert bad.status_code == 422
    assert client.delete("/api/bambu-template").status_code == 204
    assert client.get("/api/bambu-template").json()["template"] is None

def _wait(client, job_id):
    for _ in range(200):
        s = client.get(f"/api/export/{job_id}").json()
        if s["state"] != "running":
            return s
        time.sleep(0.1)
    raise AssertionError("export did not finish")


def test_export_jobs_end_to_end(client):
    items = [{"name": "2x2 plate", "kind": "parametric", "quantity": 2, "params": {"studs_x": 2, "studs_y": 2, "plates_high": 1}},
             {"name": "ldraw part", "kind": "stl", "quantity": 1, "partId": "99999"}]
    store.put_stl("99999", "ldraw", main._stl_bytes(BrickParams(studs_x=1, studs_y=1)))
    s = _wait(client, client.post("/api/export", json={"format": "stl", "name": "My set", "items": items}).json()["id"])
    assert s["state"] == "done" and s["files"] == ["2x2 plate_1.stl", "2x2 plate_2.stl", "ldraw part_1.stl"]
    assert client.get(f"/api/export/{s['id']}/files/2").content[:5] != b""
    with zipfile.ZipFile(io.BytesIO(client.get(f"/api/export/{s['id']}/download").content)) as z:
        assert sorted(z.namelist()) == sorted(s["files"])

    s = _wait(client, client.post("/api/export", json={"format": "3mf", "name": "My set", "items": items,
                                                        "plate": {"spacing": 10}}).json()["id"])
    assert s["state"] == "done" and s["plates"] == 1 and len(s["layout"]) == 3 and s["result_name"] == "My set.3mf"
    r = client.get(f"/api/export/{s['id']}/download")
    assert r.headers["content-type"].startswith("model/3mf") and zipfile.is_zipfile(io.BytesIO(r.content))


def test_export_reports_items_it_cannot_build(client, monkeypatch):
    from app import scraper
    monkeypatch.setattr(scraper, "get_ldraw_stl", lambda pid: (_ for _ in ()).throw(scraper.NotInLdraw("no")))
    items = [{"name": "ok", "kind": "parametric", "params": {}}, {"name": "missing", "kind": "stl", "partId": "88888"}]
    s = _wait(client, client.post("/api/export", json={"format": "3mf", "items": items}).json()["id"])
    assert s["state"] == "done" and len(s["layout"]) == 1 and s["errors"][0].startswith("missing:")
