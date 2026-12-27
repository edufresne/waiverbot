# waiverbot

Polls Sleeper's NFL player list, diffs depth charts against the last snapshot, and posts
changes to a Discord webhook. See README.md for the user-facing overview.

## Commands

```sh
uv sync
uv run pytest
uv run ruff check --fix . && uv run ruff format .   # import sorting is enabled (ruff "I")
uv run ty check
ADMIN_PASSWORD=dev uv run uvicorn waiverbot.main:app --reload   # :8000, DB at ./waiverbot.db
./deploy.sh                                          # run the published image with Docker Compose, :8080
```

ruff, ruff format and ty must all pass before work is done.

## Layout

- `src/waiverbot/db.py`: SQLAlchemy models (`Player`, `Change`, `Setting`), `connect()`, `init_db()`.
- `src/waiverbot/jobs.py`: `Settings` model, Sleeper fetch, `detect_changes`, Discord send, `run()`.
- `src/waiverbot/main.py`: basic auth, the admin page at `/`, and HTTP endpoints under `/api`
  (run, changes, runs, settings, test-webhook).
  Every `/api/run` is logged to the `runs` table, success or failure.
- `src/waiverbot/index.html`: single-file admin page, served by FastAPI.
- `Dockerfile`: the app image. It doesn't schedule anything itself.
- `.github/workflows/publish.yml`: on push to `main`, publishes the image (linux/amd64 only) to
  `ghcr.io/edufresne/waiverbot:latest`; on a semver git tag push (`1.2.3`, no `v`),
  to the same name with that tag instead of `latest`.
- `.github/workflows/checks.yml`: on pull requests, runs ruff check, ruff format --check, ty and pytest.
- `compose.yaml`: the app (published image, port, `/data` volume) and a `scheduler` container that POSTs `/api/run`
  with the admin login every 6 hours. The volume must stay named `waiverbot_data`: it holds the database.
- `deploy.sh`: runs `docker compose up --pull always`, generating a login in `.env` if there is none.
  It also runs standalone (`curl | bash`), downloading only `compose.yaml` into `./waiverbot`, so it can't rely on `$0` or stdin.
- `tests/test_jobs.py`: the `db` fixture points `DB_PATH` at a temp file and runs `init_db()`.

## Database

- SQLite at `DB_PATH` (default `./waiverbot.db`; `/data/waiverbot.db` in Docker).
- `with connect() as s:` yields a session that commits on success, rolls back on error, and
  closes. Sessions use `expire_on_commit=False` so rows can be read after the block.
- Engines are cached per `DB_PATH`, so tests can switch paths with `monkeypatch.setenv`.
- No migration tool: `init_db()` runs `create_all` (creates missing tables only), then adds
  columns newer than the first release with `ALTER TABLE` if they're missing (currently
  `changes.details`). A new column needs the same treatment and a test like
  `test_init_db_adds_details_column_to_existing_db`.
- `settings` is a key/value table of strings. `Settings` (pydantic) coerces types on load.

## Behaviour to preserve

- The first run (empty `players` table) only saves a baseline and sends no alerts.
- `fetch_players` rejects responses with fewer than 1000 players. A truncated response would
  overwrite the snapshot and hide real changes.
- Alerts only on promotions (depth order improved, or newly listed) for configured positions,
  landing within the top `max_depth` of their slot. Demotions and same-depth team moves are skipped.
- Changes are stored with `notified=False` first and marked sent only after Discord accepts
  them, so failed sends retry on the next run. Alerts are packed into messages of at most
  2000 characters (Discord's limit), and `alert_text` truncates any single alert to fit.
- Saving a different webhook while alerts are unsent returns 409 unless `?move_pending=true`;
  the admin page asks first. Pending alerts must not silently go to another channel.
- When a run finds moves, `enrich` looks up `sleeper_username`'s leagues for the current
  season, keeps only `in_season`/`post_season` ones (pre-draft rosters are empty, so everyone
  would look free), and drops players rostered in every one of them. Username set but no
  active leagues = no alerts; no username = nothing dropped. An unknown username fails the
  run with a clear message (Sleeper returns 200 + `null` for it, not 404). Next game and projections come from Sleeper's
  undocumented `/schedule` and `/projections` endpoints; if those fail, alerts still go out
  without them. The result is stored in `changes.details` so retries send the same text.
- `sleeper_username` must be ASCII letters, digits or underscores (it goes into a URL path).
- Real alerts and the test alert share `alert_text`; keep `SAMPLE_CHANGES` in the same shape.
- The webhook URL is set only in the admin UI (stored in `settings`), never via env. No webhook
  = paused: the snapshot still refreshes but no changes are recorded.
- Discord errors must never include the webhook URL (it's the secret): `send_discord`
  raises its own message instead of `raise_for_status()`.
- `discord_webhook_url` must match a Discord webhook URL (SSRF guard: the server POSTs to it).
- `/api/run` is guarded by a non-blocking lock and returns 409 if a run is already going.
- Sleeper asks that `/players/nfl` be pulled sparingly, so don't schedule runs more often
  than every few hours.
- Every request needs basic auth (`ADMIN_USER`/`ADMIN_PASSWORD`), including the scheduler's and `/docs`.
  It's middleware so new routes are covered, and the app refuses to start without a password.
- Publish the port on `127.0.0.1` only (or put HTTPS in front), because basic auth over HTTP is plain text.

## Local environment gotcha

The repo lives on an iCloud-synced Desktop. macOS sets the hidden flag on the venv's `.pth`
files, which Python 3.13 skips, so `import waiverbot` fails after `uv sync`/`uv add`. Fix:

```sh
chflags nohidden .venv/lib/python3.13/site-packages/*.pth
```
