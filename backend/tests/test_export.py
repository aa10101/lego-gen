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


def test_3mf_has_one_object_per_item_and_one_build_item_per_copy():
    stl = main._stl_bytes(BrickParams(studs_x=2, studs_y=4))
    mesh = export.to_mesh(stl)
    assert abs(mesh.size[0] - 15.8) < 0.01 and abs(mesh.size[1] - 31.8) < 0.01 and mesh.vertices[:, 2].min() == 0
    opt = export.PlateOptions()
    pl, _ = export.arrange([mesh.size[:2]] * 3, opt)
    data = export.write_3mf([("2x4 brick", mesh)], [0, 0, 0], pl, opt, "test")
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        assert {"[Content_Types].xml", "_rels/.rels", "3D/3dmodel.model"} <= set(z.namelist())
        root = ET.fromstring(z.read("3D/3dmodel.model"))
    assert root.get("unit") == "millimeter"
    assert len(root.findall("m:resources/m:object", NS)) == 1
    items = root.findall("m:build/m:item", NS)
    assert len(items) == 3 and all(i.get("objectid") == "1" for i in items)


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
