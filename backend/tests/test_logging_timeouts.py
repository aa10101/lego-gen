import logging
import threading
import time
from logging.handlers import RotatingFileHandler

import pytest
from fastapi.testclient import TestClient

from app import logging_setup, main, scraper, store


@pytest.fixture
def client(tmp_path, monkeypatch):
    monkeypatch.setattr(store, "DB_PATH", tmp_path / "test.db")
    return TestClient(main.app)


def _flush():
    for name in ("lego", "lego.access", "lego.frontend"):
        for h in logging.getLogger(name).handlers:
            h.flush()


def test_log_files_rotate_below_1gb():
    handlers = [h for n in ("lego", "lego.access", "lego.frontend")
                for h in logging.getLogger(n).handlers if isinstance(h, RotatingFileHandler)]
    names = {h.baseFilename.rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for h in handlers}
    assert {"backend.log", "access.log", "frontend.log", "errors.log"} <= names
    assert all(0 < h.maxBytes < 1024 ** 3 for h in handlers)
    assert logging_setup.MAX_BYTES <= logging_setup.HARD_CAP_BYTES < 1024 ** 3


def test_access_and_frontend_logs_are_written(client):
    client.get("/api/defaults")
    r = client.post("/api/client-log", json={"entries": [
        {"level": "error", "message": "STL failed: test", "context": {"part": "3062"}}]})
    assert r.status_code == 204
    _flush()
    log_dir = logging_setup.LOG_DIR
    assert "GET /api/defaults -> 200" in (log_dir / "access.log").read_text(encoding="utf-8")
    assert "STL failed: test" in (log_dir / "frontend.log").read_text(encoding="utf-8")
    assert "STL failed: test" in (log_dir / "errors.log").read_text(encoding="utf-8")


def test_client_log_rejects_oversized_batches(client):
    too_many = {"entries": [{"level": "info", "message": "x"}] * 51}
    assert client.post("/api/client-log", json=too_many).status_code == 422


def test_deadline_expires():
    dl = scraper.Deadline("test", seconds=0.01)
    time.sleep(0.1)  # Windows' monotonic clock ticks every ~15.6 ms: keep a wide margin
    with pytest.raises(scraper.ScrapeTimeout):
        dl.ms()


def _session(name: str) -> scraper.SiteSession:
    # launcher is never called: the test jobs do not ask for a page
    return scraper.SiteSession(name, launcher=lambda pw, dl: (_ for _ in ()).throw(AssertionError("no launch")),
                               visible=False)


def test_busy_site_browser_times_out_instead_of_waiting():
    s = _session("test-busy")
    release = threading.Event()
    started = threading.Event()

    def slow(sess, dl):
        started.set()
        release.wait(2)
        return "slow done"

    t = threading.Thread(target=lambda: s.run(slow, scraper.Deadline("slow", 5)))
    t.start()
    started.wait(2)
    try:
        t0 = time.monotonic()
        with pytest.raises(scraper.ScrapeTimeout, match="busy"):
            s.run(lambda sess, dl: "never", scraper.Deadline("queued", seconds=0.2))
        assert time.monotonic() - t0 < 1
    finally:
        release.set()
        t.join()
        s.close()


def test_session_reuses_one_worker_thread_and_never_relaunches():
    """All jobs of a site run on the same thread (the one owning the browser)."""
    s = _session("test-reuse")
    try:
        names = {s.run(lambda sess, dl: threading.current_thread().name, scraper.Deadline("j", 2)) for _ in range(5)}
        assert names == {"browser-test-reuse"}
        assert s.opened == 0  # no job asked for a page -> no browser was launched
    finally:
        s.close()


def test_sites_run_in_parallel():
    """A slow LDraw export must not block a lego.com lookup."""
    ldraw, lego = _session("test-ldraw"), _session("test-lego")
    release = threading.Event()
    started = threading.Event()

    def hold(sess, dl):
        started.set()
        release.wait(2)

    t = threading.Thread(target=lambda: ldraw.run(hold, scraper.Deadline("hold", 5)))
    t.start()
    started.wait(2)
    try:
        assert lego.run(lambda sess, dl: "ok", scraper.Deadline("lego", 0.5)) == "ok"
    finally:
        release.set()
        t.join()
        ldraw.close()
        lego.close()


def test_timeout_maps_to_504(client, monkeypatch):
    def slow(pid):
        raise scraper.ScrapeTimeout(f"lego.com lookup of {pid}: no result within 18 s")

    monkeypatch.setattr(scraper, "lookup_lego_part", slow)
    r = client.get("/api/lego-parts/11458")
    assert r.status_code == 504 and "18 s" in r.json()["detail"]
