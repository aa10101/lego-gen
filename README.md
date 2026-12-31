# Lego brick generator

Python (FastAPI + CadQuery) backend, Angular + three.js frontend.

## Run
Backend (http://localhost:8000):
    cd backend
    .venv\Scripts\python -m uvicorn app.main:app --reload

Frontend (http://localhost:4200):
    cd frontend
    npm.cmd start

## Setup from scratch
    cd backend; python -m venv .venv; .venv\Scripts\pip install -r requirements.txt
    cd frontend; npm.cmd install

## Tests
    cd backend; .venv\Scripts\python -m pytest

## Local data
- `backend/data/lego.db` (SQLite): lego.com part info, product images, LDraw and parametric STL files,
  and parts known to be missing from LDraw. Lookups are served from here; tick
  "Refresh from websites" in the UI to re-scrape and update a record.
- `backend/.cache/`: Playwright browser profiles (lego.com session, LDraw library download).
- Env vars: `LEGO_SCRAPER_HEADLESS=1` hides the scraping browser, `LEGO_DB_PATH` moves the DB.

## Logs
`logs/` (project root, `LEGO_LOG_DIR` moves it):
- `backend.log` API, scraper, DB, reconstruction steps
- `access.log` one line per API call (method, path, status, duration)
- `frontend.log` errors and failed calls reported by the browser
- `errors.log` all warnings and errors, with stack traces

Each file rotates at `LEGO_LOG_MAX_MB` (default 50, capped at 1000) with `LEGO_LOG_BACKUPS` copies (default 5).
`LEGO_LOG_LEVEL=DEBUG` adds detail. External-site work is limited to `LEGO_WEB_TIMEOUT_S` (default 15 s);
the UI ends any API call after 20 s.
