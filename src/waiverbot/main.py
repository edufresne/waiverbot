import os
import secrets
import threading
from base64 import b64encode
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import FileResponse
from sqlalchemy import select

from waiverbot import jobs
from waiverbot.db import Change, Run, connect, init_db

_run_lock = threading.Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    if not os.getenv("ADMIN_PASSWORD"):
        raise RuntimeError("Set ADMIN_PASSWORD; it protects the admin page and API")
    init_db()
    yield


app = FastAPI(title="waiverbot", lifespan=lifespan)


# Middleware rather than a route dependency, so it also covers /docs and /openapi.json.
@app.middleware("http")
async def require_login(request: Request, call_next):
    login = f"{os.getenv('ADMIN_USER', 'admin')}:{os.environ['ADMIN_PASSWORD']}"
    expected = b"Basic " + b64encode(login.encode())
    given = request.headers.get("authorization", "").encode()
    if not secrets.compare_digest(given, expected):
        challenge = 'Basic realm="waiverbot", charset="UTF-8"'
        return Response(status_code=401, headers={"WWW-Authenticate": challenge})
    return await call_next(request)


@app.get("/", include_in_schema=False)
def admin_page():
    return FileResponse(Path(__file__).with_name("index.html"))


@app.post("/api/run")
def run_now():
    # A scheduled run and the "Run now" button can collide; one run at a time.
    if not _run_lock.acquire(blocking=False):
        raise HTTPException(409, "A run is already in progress")
    try:
        result = jobs.run()
    except Exception as e:
        _log_run(ok=False, error=str(e) or type(e).__name__)
        raise
    finally:
        _run_lock.release()
    _log_run(ok=True, **result)
    return result


def _log_run(**fields) -> None:
    with connect() as s:
        s.add(Run(**fields))


def _recent(model: type[Change] | type[Run], limit: int) -> list[dict]:
    with connect() as s:
        rows = s.execute(
            select(model.__table__).order_by(model.id.desc()).limit(limit)
        ).mappings()
        return [dict(r) for r in rows]


@app.get("/api/changes")
def list_changes(limit: int = Query(100, ge=1, le=1000)):
    return _recent(Change, limit)


@app.get("/api/runs")
def list_runs(limit: int = Query(50, ge=1, le=1000)):
    return _recent(Run, limit)


@app.post("/api/test-webhook")
def test_webhook(s: jobs.Settings):
    # Takes the form's settings so an unsaved URL can be tried; the model still validates it.
    if not s.discord_webhook_url:
        raise HTTPException(400, "Add a Discord webhook URL first.")
    try:
        jobs.send_test_alert(s.discord_webhook_url)
    except Exception as e:
        raise HTTPException(502, str(e)) from e
    return {"ok": True}


@app.get("/api/settings")
def read_settings() -> jobs.Settings:
    return jobs.get_settings()


@app.put("/api/settings")
def update_settings(s: jobs.Settings, move_pending: bool = False) -> jobs.Settings:
    # Unsent alerts can name private leagues, so don't silently send them to a new channel.
    if not move_pending and (n := jobs.pending_for_other_webhook(s)):
        raise HTTPException(
            409, f"Alerts not sent yet that would go to the new webhook: {n}"
        )
    jobs.save_settings(s)
    return s
