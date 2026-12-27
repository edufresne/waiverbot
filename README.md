# waiverbot

Watches Sleeper NFL depth charts and posts changes to Discord, so you can grab
the new starter off waivers before your league-mates notice.

## Run it

```sh
cp .env.example .env   # set ADMIN_PASSWORD
docker compose up -d --build
open http://localhost:8080   # then paste your Discord webhook URL into Settings
```

The admin page listens on `127.0.0.1` only, because basic auth over plain HTTP sends the
password in the clear. To reach it from another machine, put it behind HTTPS (for example
Caddy or Tailscale) rather than opening the port.

SQLite lives in the `data` volume at `/data/waiverbot.db`.

## How it works

- **cron** container calls `POST /api/run` on a schedule (`CRON_SCHEDULE`, UTC).
- **api** (FastAPI) pulls `https://api.sleeper.app/v1/players/nfl`, diffs each player's
  team / depth chart slot / depth order against the last snapshot in SQLite, records
  changes, and sends any un-sent changes to the Discord webhook.
  - The first run only saves a baseline snapshot.
  - Only alerts on promotions (pickup candidates) for the configured positions, landing within
    the top `max_depth` of their slot (e.g. RB2 → RB1, not RB1 → RB2 or WR5 → WR4).
  - If Discord is down, changes stay "pending" and are retried on the next run.
  - With a Sleeper username set, the bot finds that user's in-season leagues on every check, and
    only players free in at least one of them trigger an alert. Each alert shows the player's next game, his projection in your leagues' scoring
    formats, and the leagues where he's available.
  - With no webhook set, the bot is paused: it keeps its snapshot current but records no
    changes, so setting a webhook later doesn't flood Discord with stale alerts.
- Every check is logged with its time and result, shown under "Recent checks" in the admin UI.
  The UI can also send a test alert with made-up players and leagues, laid out like a real one.
- **proxy** (nginx) serves the admin UI from `ui/` and proxies `/api`, behind HTTP basic auth.
  It's the only service exposed to the host.

## Develop

### Docker

```sh
docker compose up -d --build api       # rebuild the API after code changes
docker compose logs -f api             # follow API logs (cron runs show up here too)
docker compose exec cron wget -qO- --post-data= http://api:8000/api/run   # trigger a run
```

`ui/` and `proxy/nginx.conf` are mounted into the proxy container, so UI edits only need a
browser refresh. After changing `nginx.conf`, run `docker compose restart proxy`.

### Local

```sh
uv sync
uv run pytest
uv run uvicorn waiverbot.main:app --reload   # API on :8000, DB at ./waiverbot.db
```

## API

Interactive API docs, listing every endpoint with request and response schemas, are
served at `/docs` on the API service. When running locally (see [Develop](#develop)),
open <http://localhost:8000/docs>. In the Docker setup the docs aren't routed through
the proxy.
