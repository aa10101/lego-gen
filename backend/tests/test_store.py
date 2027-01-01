import pytest
from fastapi.testclient import TestClient

from app import main, scraper, store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "test.db")
    return TestClient(main.app)


def test_part_info_saved_then_served_from_db(client, monkeypatch):
    calls = []

    def fake_lookup(pid):
        calls.append(pid)
        return {"design_id": pid, "element_id": "111", "name": "PLATE 1X8", "category": "Plates",
                "subcategory": "Plates", "url": "u"}, [("111_1.png", b"\x89PNG fake")]

    monkeypatch.setattr(scraper, "lookup_lego_part", fake_lookup)

    first = client.get("/api/lego-parts/3460").json()
    assert first["source"] == "live" and first["saved_at"]
    assert first["image_url"] == "/api/lego-parts/3460/images/111_1.png"

    second = client.get("/api/lego-parts/3460").json()
    assert second["source"] == "db" and second["name"] == "PLATE 1X8"
    assert calls == ["3460"]  # second call did not scrape

    img = client.get(second["image_url"])
    assert img.status_code == 200 and img.content == b"\x89PNG fake"

    refreshed = client.get("/api/lego-parts/3460?refresh=true").json()
    assert refreshed["source"] == "live" and calls == ["3460", "3460"]


def test_ldraw_stl_cached_and_missing_parts_remembered(client, monkeypatch):
    calls = []

    def fake_ldraw(pid):
        calls.append(pid)
        if pid == "99999":
            raise scraper.NotInLdraw("Part 99999 is not in the LDraw library")
        return b"solid fake"

    monkeypatch.setattr(scraper, "get_ldraw_stl", fake_ldraw)
    monkeypatch.setattr(scraper, "ldraw_has_part", lambda pid: pid != "99999")

    r1 = client.get("/api/ldraw/3460.stl")
    r2 = client.get("/api/ldraw/3460.stl")
    assert r1.headers["x-source"] == "live" and r2.headers["x-source"] == "db"
    assert r2.content == b"solid fake"

    m1 = client.get("/api/ldraw/99999.stl")
    m2 = client.get("/api/ldraw/99999.stl")
    assert m1.status_code == 404 and m2.status_code == 404
    assert "from DB" in m2.json()["detail"]
    assert calls == ["3460", "99999"]

    assert client.get("/api/ldraw/99999.stl?refresh=true").status_code == 404
    assert calls == ["3460", "99999", "99999"]


def test_parametric_stl_saved_per_part_and_settings(client):
    body = {"studs_x": 1, "studs_y": 2, "plates_high": 1}
    a = client.post("/api/brick.stl?part_id=3023", json=body)
    b = client.post("/api/brick.stl?part_id=3023", json=body)
    c = client.post("/api/brick.stl?part_id=3023", json={**body, "clearance": 0.2})
    assert a.headers["x-source"] == "live"
    assert b.headers["x-source"] == "db" and b.content == a.content
    assert c.headers["x-source"] == "live"  # different settings -> new record
    # no part_id -> plain generation, never stored
    assert client.post("/api/brick.stl", json=body).headers["x-source"] == "live"


def test_false_missing_record_is_rechecked(client, monkeypatch):
    """An old 'missing' record (e.g. from a page timeout) is ignored when the LDraw index lists the part."""
    store.put_stl("30414", "ldraw", None, status="missing")
    monkeypatch.setattr(scraper, "ldraw_has_part", lambda pid: True)
    monkeypatch.setattr(scraper, "get_ldraw_stl", lambda pid: b"solid 30414")
    r = client.get("/api/ldraw/30414.stl")
    assert r.status_code == 200 and r.headers["x-source"] == "live" and r.content == b"solid 30414"


def test_ldraw_timeout_is_temporary_not_missing(client, monkeypatch):
    def slow(pid):
        raise scraper.ScrapeError("LDraw page did not show part in time")

    monkeypatch.setattr(scraper, "get_ldraw_stl", slow)
    assert client.get("/api/ldraw/3001.stl").status_code == 503
    assert store.get_stl("3001", "ldraw") is None  # nothing recorded


def test_cached_only_never_scrapes(client, monkeypatch):
    """Thumbnails ask with cached_only=true: served from the DB, otherwise 404 without scraping."""
    def boom(pid):
        raise AssertionError("must not scrape")

    monkeypatch.setattr(scraper, "lookup_lego_part", boom)
    monkeypatch.setattr(scraper, "get_ldraw_stl", boom)
    assert client.get("/api/lego-parts/3460?cached_only=true").status_code == 404
    assert client.get("/api/ldraw/3460.stl?cached_only=true").status_code == 404
    store.put_stl("3460", "ldraw", b"solid x")
    store.put_info("3460", {"design_id": "3460", "element_id": "1", "name": "PLATE 1X8", "category": None,
                            "subcategory": None, "url": "u"}, [("1_1.png", b"\x89PNG")])
    assert client.get("/api/ldraw/3460.stl?cached_only=true").content == b"solid x"
    assert client.get("/api/lego-parts/3460?cached_only=true").json()["image_url"].endswith("1_1.png")
