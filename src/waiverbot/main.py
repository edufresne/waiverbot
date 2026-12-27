import threading
from contextlib import asynccontextmanager

from fastapi import FastAPI, HTTPException, Query
from sqlalchemy import select

from waiverbot import jobs
from waiverbot.db import Change, Run, connect, init_db

_run_lock = threading.Lock()


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    yield


app = FastAPI(title="waiverbot", lifespan=lifespan)


@app.post("/api/run")
def run_now():
    # Cron and the "Run now" button can collide; one run at a time.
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
def update_settings(s: jobs.Settings) -> jobs.Settings:
    jobs.save_settings(s)
    return s
