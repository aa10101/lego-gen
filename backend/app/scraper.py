"""Browser automation (Playwright, system Chrome/Edge) for the external sites:

- brickbaginventory.com: set -> bags -> parts
- lego.com Pick a Brick: official part info + product images
- crispstrobe.github.io/ldraw-stl: official LDraw geometry as STL

Functions here only fetch data; persistence lives in store.py.

Browser sessions: each site has ONE long-lived browser window (SiteSession) that is reused
for every lookup, keeping its cookies/consent. It is only (re)opened when it does not exist
yet or was closed (e.g. by the user). Playwright's sync API is bound to the thread that
started it, so each session owns a worker thread and runs lookups from a queue; lookups on
different sites run in parallel.

Time limit: every public function runs under one Deadline of WEB_TIMEOUT_S seconds
(default 15 s, below the UI's 20 s request limit). It covers waiting in the site's queue,
opening the window, page loads, waits and downloads; when it runs out, ScrapeTimeout is raised.
Every step goes to the activity log (UI panel + backend.log).
"""
from __future__ import annotations

import atexit
import json
import logging
import os
import queue
import re
import tempfile
import threading
import time
import urllib.request
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field
from pathlib import Path
from typing import Callable, TypeVar

from playwright.sync_api import Browser, BrowserContext, Page, sync_playwright
from playwright.sync_api import TimeoutError as PlaywrightTimeout

from .activity import log
from .background_window import BackgroundWindows

logger = logging.getLogger("lego.scraper")

BASE = "https://www.brickbaginventory.com"
LDRAW_SITE = "https://crispstrobe.github.io/ldraw-stl/"
WEB_TIMEOUT_S = float(os.environ.get("LEGO_WEB_TIMEOUT_S", "15"))
_cache: dict[str, tuple[float, object]] = {}  # short-lived cache for set/bag lists
CACHE_TTL = 3600
# Visible browser by default so you can watch it; set LEGO_SCRAPER_HEADLESS=1 to hide it.
HEADLESS = os.environ.get("LEGO_SCRAPER_HEADLESS", "0") == "1"
LDRAW_HEADLESS = os.environ.get("LEGO_LDRAW_HEADLESS", "1") == "1"
_SLOW_MO = 0 if HEADLESS else 50
_PROFILE_DIR = Path(__file__).resolve().parent.parent / ".cache"  # browser profiles only
_BROWSER_CHANNELS = ("chrome", "msedge")

T = TypeVar("T")


class ScrapeError(Exception):
    pass


class NotInLdraw(ScrapeError):
    pass


class ScrapeTimeout(ScrapeError):
    pass


class Deadline:
    """Shared time budget for one web operation."""

    def __init__(self, what: str, seconds: float = WEB_TIMEOUT_S):
        self.what, self.seconds = what, seconds
        self.start = time.monotonic()
        self.end = self.start + seconds

    def left(self) -> float:
        return self.end - time.monotonic()

    def ms(self) -> int:
        left = self.left()
        if left <= 0:
            raise self.expired()
        return int(left * 1000)

    def elapsed(self) -> float:
        return time.monotonic() - self.start

    def expired(self, step: str = "") -> ScrapeTimeout:
        return ScrapeTimeout(f"{self.what}: no result within {self.seconds:.0f} s" + (f" (at: {step})" if step else ""))


# ---- Popup handling (cookie banners, age gate, newsletter/sale modals) ----
# Order matters: prefer "necessary only" style answers over "accept all".
_POPUP_BUTTONS = [
    r"^(Reject all|Reject All|Necessary only|Only necessary|Just necessary|Use necessary cookies only|Decline)$",
    r"^(Continue|I am an adult|I'm an adult|Grown-?up)$",
    r"^(Accept all|Accept All|Accept all cookies|Accept All Cookies|Accept|Allow all|I agree|Agree|OK|Got it)$",
    r"^(No thanks|No, thanks|Not now|Maybe later|Close|Dismiss)$",
]
_POPUP_SCOPES = (
    "[role=dialog], [aria-modal=true], [id*=cookie i], [class*=cookie i], [class*=consent i], "
    "[id*=consent i], [class*=modal i], [class*=age-gate i], [data-test*=age-gate i]"
)


def _popup_locators(page: Page):
    scope = page.locator(_POPUP_SCOPES)
    for pat in _POPUP_BUTTONS:
        rx = re.compile(pat, re.I)
        yield scope.get_by_role("button", name=rx).or_(scope.get_by_role("link", name=rx))
    yield scope.locator("button[aria-label*=close i]")  # icon-only close buttons


def close_popups(page: Page, rounds: int = 3) -> int:
    """Click away any visible popups. Returns the number of clicks made."""
    clicks = 0
    for _ in range(rounds):
        clicked = False
        for loc in _popup_locators(page):
            try:
                for i in range(min(loc.count(), 3)):
                    el = loc.nth(i)
                    if el.is_visible():
                        label = (el.inner_text(timeout=1000) or el.get_attribute("aria-label") or "close").strip()[:40]
                        el.click(timeout=2000, no_wait_after=True)
                        log(f"Closed popup: '{label}'")
                        clicks += 1
                        clicked = True
                        page.wait_for_timeout(300)
                        break
            except Exception as e:
                logger.debug("popup click skipped: %s", e)  # popup went away or detached mid-click
        if not clicked:
            break
    return clicks


def _install_popup_handlers(page: Page) -> None:
    """Once per page: auto-close popups that appear later and would block clicks."""

    def handler(loc):
        log("Closed a popup that blocked a click")
        loc.click(timeout=2000, no_wait_after=True)

    for loc in _popup_locators(page):
        try:
            page.add_locator_handler(loc.first, handler, no_wait_after=True)
        except Exception as e:
            logger.debug("locator handler not installed: %s", e)


def _goto(page: Page, url: str, dl: Deadline, wait_until: str = "networkidle") -> None:
    log(f"Opening {url}")
    t0 = time.monotonic()
    page.goto(url, wait_until=wait_until, timeout=dl.ms())
    logger.info("Loaded %s in %.1f s", url, time.monotonic() - t0)
    page.wait_for_timeout(min(800, dl.ms()))  # banners usually slide in shortly after load
    close_popups(page)


# ---- long-lived browser sessions ----

# A launcher opens the browser for a session: returns (context, browser or None for persistent contexts).
Launcher = Callable[[object, Deadline], tuple[BrowserContext, Browser | None]]


class SiteSession:
    """One reusable browser window for a site, owned by its own worker thread.

    - run(job, dl): queue a job; it gets (session, deadline) and calls session.page(dl).
    - page(dl): the session's tab; (re)opens the browser only when it is missing or was closed.
    """

    def __init__(self, name: str, launcher: Launcher, visible: bool):
        self.name = name
        self._launcher = launcher
        self._visible = visible
        self._jobs: queue.Queue = queue.Queue()
        self._thread: threading.Thread | None = None
        self._start_lock = threading.Lock()
        self._pw = None
        self._ctx: BrowserContext | None = None
        self._browser: Browser | None = None
        self._page: Page | None = None
        self.opened = 0  # how many times a window was opened (for logs/tests)

    # -- called from request threads --

    def run(self, job: Callable[["SiteSession", Deadline], T], dl: Deadline) -> T:
        self._ensure_thread()
        fut: Future = Future()
        queued = time.monotonic()
        self._jobs.put((job, dl, fut, queued))
        try:
            return fut.result(timeout=max(0.0, dl.left()))
        except FutureTimeout:
            if fut.cancel():  # still waiting in the queue
                logger.warning("%s session busy for %.1f s; giving up", self.name, time.monotonic() - queued)
                raise ScrapeTimeout(f"{dl.what}: the {self.name} browser is busy with another lookup; try again")
            raise dl.expired("still running")

    def close(self, timeout: float = 5) -> None:
        if self._thread and self._thread.is_alive():
            self._jobs.put(None)
            self._thread.join(timeout)

    # -- worker thread --

    def _ensure_thread(self) -> None:
        with self._start_lock:
            if self._thread is None or not self._thread.is_alive():
                self._thread = threading.Thread(target=self._loop, name=f"browser-{self.name}", daemon=True)
                self._thread.start()

    def _loop(self) -> None:
        try:
            while True:
                item = self._jobs.get()
                if item is None:
                    break
                job, dl, fut, queued = item
                if not fut.set_running_or_notify_cancel():
                    continue  # the caller already gave up
                waited = time.monotonic() - queued
                if waited > 1:
                    log(f"Waited {waited:.1f} s for the {self.name} browser")
                try:
                    fut.set_result(job(self, dl))
                except PlaywrightTimeout as e:
                    first = str(e).splitlines()[0][:120]
                    logger.warning("%s timed out after %.1f s: %s", dl.what, dl.elapsed(), first)
                    fut.set_exception(dl.expired(first))
                except BaseException as e:  # noqa: BLE001 - handed to the waiting request
                    fut.set_exception(e)
        finally:
            self._shutdown()

    def page(self, dl: Deadline) -> Page:
        """The session's tab, ready for this job (deadline applied to all its waits)."""
        if not self._alive():
            self._open(dl)
        page = self._page
        assert page is not None
        page.set_default_timeout(dl.ms())
        page.set_default_navigation_timeout(dl.ms())
        return page

    def _alive(self) -> bool:
        if self._page is None:
            return False
        try:
            self._page.evaluate("1")  # round trip: fails at once if the window/browser was closed
            return True
        except Exception as e:
            logger.info("%s browser window is gone (%s)", self.name, str(e).splitlines()[0][:80])
        # the tab may be closed while the browser still runs: try a new tab first
        try:
            if self._ctx is not None:
                self._page = self._ctx.new_page()
                _install_popup_handlers(self._page)
                log(f"Opened a new tab in the {self.name} browser")
                return True
        except Exception:
            pass
        self._page = None
        return False

    def _open(self, dl: Deadline) -> None:
        if self._pw is None:
            self._pw = sync_playwright().start()
        self._dispose()
        reopen = self.opened > 0
        bg = BackgroundWindows() if self._visible else None
        self._ctx, self._browser = self._launcher(self._pw, dl)
        self._page = self._ctx.pages[0] if self._ctx.pages else self._ctx.new_page()
        _install_popup_handlers(self._page)
        self.opened += 1
        if bg is not None:
            n = bg.push()
            if n:
                logger.info("Moved %d %s browser window(s) to the background", n, self.name)
        log(f"{'Reopened' if reopen else 'Opened'} the {self.name} browser "
            f"({'visible, in the background' if self._visible else 'hidden'}); it stays open for the next lookups")

    def _dispose(self) -> None:
        for closer in (self._ctx, self._browser):
            try:
                if closer is not None:
                    closer.close()
            except Exception:
                pass
        self._ctx = self._browser = self._page = None

    def _shutdown(self) -> None:
        self._dispose()
        try:
            if self._pw is not None:
                self._pw.stop()
        except Exception:
            pass
        self._pw = None


def _persistent_launcher(profile: str, headless: bool, **kw) -> Launcher:
    def launch(pw, dl: Deadline):
        last: Exception | None = None
        for channel in _BROWSER_CHANNELS:
            try:
                ctx = pw.chromium.launch_persistent_context(
                    str(_PROFILE_DIR / profile), channel=channel, headless=headless, timeout=dl.ms(), **kw)
                logger.info("Launched %s with profile %s", channel, profile)
                return ctx, None
            except Exception as e:
                logger.info("Could not launch %s with %s: %s", channel, profile, e)
                last = e
        raise ScrapeError(f"No Chrome/Edge available for Playwright: {last}")
    return launch


def _ldraw_launcher(pw, dl: Deadline):
    """No persistent profile: its offline cache of the ldraw-stl web app went stale ("Failed to fetch").
    Software WebGL because the app renders the part in 3D."""
    last: Exception | None = None
    for channel in _BROWSER_CHANNELS:
        try:
            b = pw.chromium.launch(channel=channel, headless=LDRAW_HEADLESS, timeout=dl.ms(),
                                   args=["--use-angle=swiftshader", "--enable-unsafe-swiftshader"])
            logger.info("Launched %s for the LDraw site", channel)
            return b.new_context(accept_downloads=True), b
        except Exception as e:
            logger.info("Could not launch %s: %s", channel, e)
            last = e
    raise ScrapeError(f"No Chrome/Edge available for Playwright: {last}")


_SESSIONS: dict[str, SiteSession] = {
    "brickbaginventory": SiteSession(
        "brickbaginventory",
        _persistent_launcher("bbi-profile", HEADLESS, slow_mo=_SLOW_MO, viewport={"width": 1400, "height": 1000}),
        visible=not HEADLESS),
    "lego": SiteSession(
        "lego",
        _persistent_launcher("lego-profile", HEADLESS, slow_mo=_SLOW_MO, viewport={"width": 1400, "height": 1000}),
        visible=not HEADLESS),
    "ldraw": SiteSession("ldraw", _ldraw_launcher, visible=not LDRAW_HEADLESS),
}


def close_sessions() -> None:
    for s in _SESSIONS.values():
        s.close()


atexit.register(close_sessions)


# ---- brickbaginventory.com ----


@dataclass
class Bag:
    id: str
    label: str
    parts: int


@dataclass
class LegoSetInfo:
    number: str
    url: str
    name: str
    bags: list[Bag] = field(default_factory=list)


def _find_set(page: Page, number: str, dl: Deadline) -> str:
    """Type the set number into the home page search and return the set URL."""
    _goto(page, BASE, dl)
    log(f"Typing set number {number} into the search box")
    box = page.locator("#search")
    box.fill("")  # the reused tab may still hold an earlier search
    box.press_sequentially(number, delay=60)
    link = page.locator(f'a[href*="/sets/{number}-"]')
    try:
        link.first.wait_for(timeout=dl.ms())
    except PlaywrightTimeout:
        raise ScrapeError(f"Set {number} not found")
    hrefs = {link.nth(i).get_attribute("href") for i in range(link.count())}
    if len(hrefs) != 1:
        raise ScrapeError(f"Expected one match for {number}, found {len(hrefs)}")
    href = hrefs.pop()
    log(f"Found set page {href}", "ok")
    return href


def _bags(page: Page) -> list[Bag]:
    out = []
    for el in page.locator("[wire\\:click^=\"setActiveBag('\"]").all():
        m = re.search(r"setActiveBag\('(\w+)'\)", el.get_attribute("wire:click") or "")
        if not m or m.group(1) == "all":
            continue
        txt = el.inner_text().split()
        # "Bag 12 106" -> label "12", parts 106
        if len(txt) >= 3 and txt[0] == "Bag":
            out.append(Bag(id=m.group(1), label=txt[1], parts=int(txt[2].replace(",", ""))))
    return out


def get_set(number: str, dl: Deadline | None = None) -> LegoSetInfo:
    if not re.fullmatch(r"\d{3,8}", number):
        raise ScrapeError("Set number must be digits")
    key = f"set:{number}"
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        log(f"Set {number}: using cached bag list", "ok")
        return hit[1]  # type: ignore[return-value]
    dl = dl or Deadline(f"Set {number} lookup")
    log(f"Looking up set {number} on brickbaginventory.com")

    def job(s: SiteSession, dl: Deadline) -> LegoSetInfo:
        page = s.page(dl)
        url = _find_set(page, number, dl)
        _goto(page, url, dl)
        title = page.title().split("—")[0].replace("Bag Inventory", "").strip()
        title = title.removeprefix(number).strip()
        log("Reading the bag list")
        return LegoSetInfo(number=number, url=url, name=title, bags=_bags(page))

    info = _SESSIONS["brickbaginventory"].run(job, dl)
    if not info.bags:
        raise ScrapeError(f"No bags found for set {number}")
    log(f"Set {number} {info.name}: {len(info.bags)} bags ({dl.elapsed():.1f} s)", "ok")
    _cache[key] = (time.time(), info)
    return info


def get_bag_parts(number: str, bag_label: str) -> list[dict]:
    key = f"bag:{number}:{bag_label}"
    hit = _cache.get(key)
    if hit and time.time() - hit[0] < CACHE_TTL:
        log(f"Bag {bag_label}: using cached part list", "ok")
        return hit[1]  # type: ignore[return-value]
    dl = Deadline(f"Bag {bag_label} of set {number}")
    info = get_set(number, dl)
    bag = next((b for b in info.bags if b.label == bag_label), None)
    if not bag:
        raise ScrapeError(f"Bag {bag_label} not found in set {number}")
    log(f"Loading bag {bag_label} of set {number}")

    def job(s: SiteSession, dl: Deadline) -> list[dict]:
        page = s.page(dl)
        _goto(page, info.url, dl)
        log(f"Selecting Bag {bag_label}")
        page.locator(f"[wire\\:click=\"setActiveBag('{bag.id}')\"]").first.click(timeout=dl.ms())
        log("Waiting for the bag's part list")
        page.wait_for_function(
            "(id) => document.querySelector(`[wire\\\\:key^=\"check-${id}-\"]`) !== null", arg=bag.id,
            timeout=dl.ms(),
        )
        page.wait_for_timeout(min(500, dl.ms()))
        cards = page.evaluate(
            """(id) => [...document.querySelectorAll(`[wire\\\\:key^="check-${id}-"]`)].map(c => ({
                key: c.getAttribute('wire:key'),
                alt: c.querySelector('img')?.alt ?? '',
                text: c.innerText
            }))""",
            bag.id,
        )
        log(f"Read {len(cards)} part cards")
        return cards

    cards = _SESSIONS["brickbaginventory"].run(job, dl)
    parts = []
    for c in cards:
        m = re.search(r"-P-([^-]+)-(\d+)$", c["key"])
        if not m:
            logger.debug("unparsed part card key %r", c["key"])
            continue
        name, _, color = c["alt"].rpartition(" in ")
        q = re.findall(r"(\d+)\s*$", c["text"].strip())
        qty = int(q[0]) if q else 1
        parts.append(
            {"part_id": m.group(1), "color_id": int(m.group(2)), "color": color, "name": name, "quantity": qty}
        )
    if not parts:
        raise ScrapeError(f"No parts parsed for bag {bag_label}")
    log(f"Bag {bag_label}: {len(parts)} lots, {sum(p['quantity'] for p in parts)} pieces ({dl.elapsed():.1f} s)", "ok")
    _cache[key] = (time.time(), parts)
    return parts


# ---- lego.com Pick a Brick ----

_PLACEHOLDER_MAX_BYTES = 10_000  # lego.com returns a ~7.5 KB placeholder for missing views


def _download_images(page: Page, element_id: str, dl: Deadline, max_views: int = 6) -> list[tuple[str, bytes]]:
    """Download the element's product images through the browser session."""
    images = []
    for n in range(1, max_views + 1):
        url = f"https://www.lego.com/cdn/element-images/photoreal/{element_id}/{n}?width=800&format=png"
        r = page.request.get(url, timeout=dl.ms())
        body = r.body() if r.ok else b""
        if len(body) <= _PLACEHOLDER_MAX_BYTES:
            log(f"No image view {n} (placeholder); {len(images)} image(s) total")
            break  # views are numbered 1..N; first placeholder ends the list
        images.append((f"{element_id}_{n}.png", body))
        log(f"Downloaded image view {n} ({len(body) // 1024} KB)", "ok")
    return images


def lookup_lego_part(design_id: str) -> tuple[dict, list[tuple[str, bytes]]]:
    """Look a part up on lego.com Pick a Brick by design ID.

    Returns (info, images) where images are (file name, PNG bytes) downloaded
    in the same browser session.
    """
    if not re.fullmatch(r"\w{2,12}", design_id):
        raise ScrapeError("Invalid part id")
    dl = Deadline(f"lego.com lookup of {design_id}")
    log(f"Looking up part {design_id} on lego.com Pick a Brick")
    url = f"https://www.lego.com/en-us/pick-and-build/pick-a-brick?query={design_id}"

    def job(s: SiteSession, dl: Deadline):
        page = s.page(dl)
        log(f"Opening {url}")
        with page.expect_response(lambda r: "PickABrickQuery" in r.url, timeout=dl.ms()) as resp:
            page.goto(url, wait_until="domcontentloaded", timeout=dl.ms())
        data = resp.value.json()
        log("Received Pick a Brick search results")
        page.wait_for_timeout(min(800, dl.ms()))
        close_popups(page)
        results = [r for r in data["data"]["searchElements"]["results"] if r.get("designId") == design_id]
        if not results:
            raise ScrapeError(f"Part {design_id} not found on lego.com Pick a Brick")
        r = results[0]
        log(f"Matched {r['name']} (element {r['id']})", "ok")
        return r, _download_images(page, r["id"], dl)

    r, images = _SESSIONS["lego"].run(job, dl)
    f = r.get("facets") or {}
    info = {
        "design_id": design_id,
        "element_id": r["id"],
        "name": r["name"],
        "category": (f.get("category") or {}).get("name"),
        "subcategory": (f.get("subcategory") or {}).get("name"),
        "url": url,
    }
    logger.info("lego.com lookup of %s done in %.1f s", design_id, dl.elapsed())
    return info, images


# ---- LDraw STL via crispstrobe.github.io/ldraw-stl ----

_ldraw_index: tuple[float, set[str]] | None = None


def ldraw_has_part(part_id: str, dl: Deadline | None = None) -> bool:
    """Definitive membership check against the site's library file list (files.json).

    Used instead of "the page did not show the part in time", which also happens while
    the app is still downloading its library and produced false "not in LDraw" records.
    """
    global _ldraw_index
    if _ldraw_index is None or time.time() - _ldraw_index[0] > 24 * 3600:
        dl = dl or Deadline("LDraw library index")
        log("Loading the LDraw library index (files.json)")
        try:
            with urllib.request.urlopen(f"{LDRAW_SITE}library/files.json", timeout=max(1.0, dl.left())) as r:
                names = {k.lower() for k in json.loads(r.read())}
        except TimeoutError as e:
            raise dl.expired("files.json") from e
        _ldraw_index = (time.time(), names)
        log(f"LDraw index loaded: {len(names)} files", "ok")
    return f"parts/{part_id.lower()}.dat" in _ldraw_index[1]


def get_ldraw_stl(part_id: str) -> bytes:
    """Official LDraw model of a part as STL, by driving the ldraw-stl web app.

    Raises NotInLdraw only when the library index does not list the part; a slow
    page raises ScrapeTimeout and a site error ScrapeError (both temporary, not stored).
    """
    if not re.fullmatch(r"[\w-]{2,20}", part_id):
        raise ScrapeError("Invalid part id")
    dl = Deadline(f"LDraw STL of {part_id}")
    if not ldraw_has_part(part_id, dl):
        raise NotInLdraw(f"Part {part_id} is not in the LDraw library")
    log(f"Fetching LDraw model for part {part_id}")

    def job(s: SiteSession, dl: Deadline) -> bytes:
        page = s.page(dl)
        # The app reads the part from the URL hash on load: leave the previous part first so
        # every export is a full page load (the browser's HTTP cache keeps it fast).
        if page.url != "about:blank":
            page.goto("about:blank", timeout=dl.ms())
        _goto(page, f"{LDRAW_SITE}#part={part_id}", dl, wait_until="domcontentloaded")
        # Wait on the model title element itself ("3062: ..."), or stop at once when the app
        # reports an error in #status (e.g. "Failed to fetch"). Searching the whole page for the
        # text could match a hidden element and wait until the timeout.
        page.wait_for_function(
            """(id) => {
                const t = (document.querySelector('#model-title')?.textContent || '').trim().toLowerCase();
                const s = (document.querySelector('#status')?.textContent || '').toLowerCase();
                return t.startsWith(id.toLowerCase() + ':') || /failed|error|not found/.test(s);
            }""",
            arg=part_id, timeout=dl.ms(),
        )
        status = (page.locator("#status").inner_text() or "").strip()
        title = (page.locator("#model-title").inner_text() or "").strip()
        if not title.lower().startswith(part_id.lower() + ":"):
            logger.warning("LDraw app error for %s: status=%r title=%r", part_id, status, title)
            raise ScrapeError(f"LDraw site could not load part {part_id}: {status or 'unknown error'}")
        if title.rstrip().endswith(":"):
            log(f"LDraw title for {part_id} has no description (alias or moved part?)", "warn")
        log(f"LDraw shows '{title}' ({status}), exporting STL")
        page.wait_for_timeout(min(1000, dl.ms()))
        with page.expect_download(timeout=dl.ms()) as download:
            page.get_by_role("button", name="STL only").click(timeout=dl.ms())
        fd, tmp = tempfile.mkstemp(suffix=".stl")
        os.close(fd)
        try:
            download.value.save_as(tmp)
            return Path(tmp).read_bytes()
        finally:
            os.remove(tmp)

    data = _SESSIONS["ldraw"].run(job, dl)
    log(f"LDraw STL for {part_id} downloaded ({len(data) // 1024} KB, {dl.elapsed():.1f} s)", "ok")
    return data
