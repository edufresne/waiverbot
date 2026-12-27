# waiverbot

Watches Sleeper NFL depth charts and posts changes to Discord, so you can grab
the new starter off waivers before your league-mates notice.

## Run it

Needs Docker with Compose. This downloads `compose.yaml` into `./waiverbot`, pulls the
published image and starts it. Rerun it from the same folder to update:

```sh
curl -fsSL https://raw.githubusercontent.com/edufresne/waiverbot/main/deploy.sh | bash
```

Then open <http://localhost:8080> and paste your Discord webhook URL into Settings. The first
install generates a login and saves it in `waiverbot/.env`. To change it, edit that file and rerun.
From a checkout, `./deploy.sh` also runs the published image, not your local code (see [Develop](#develop)).

`compose.yaml` runs two containers: the app, and a scheduler that calls `/api/run` every 6 hours
(00:00, 06:00, 12:00 and 18:00 UTC). Don't make it more frequent: Sleeper asks that its player list
be pulled sparingly. To check now, use "Run now" on the admin page.

The port is published on `127.0.0.1` only, because basic auth over plain HTTP sends the
password in the clear. To reach it from another machine, put it behind HTTPS (for example
Caddy or Tailscale) rather than opening the port.

SQLite lives in the `waiverbot_data` volume at `/data/waiverbot.db`. Run only one app container at
a time against it. `docker compose down` keeps the volume; `docker compose down -v` deletes it, and
the database with it.

## How it works

- The app container (FastAPI on uvicorn) serves the admin page and API behind HTTP basic auth.
- Each `POST /api/run` pulls `https://api.sleeper.app/v1/players/nfl`, diffs each player's
  team / depth chart slot / depth order against the last snapshot in SQLite, records
  changes, and sends any un-sent changes to the Discord webhook.
  - The first run only saves a baseline snapshot.
  - Only alerts on promotions (pickup candidates) for the configured positions, landing within
    the top `max_depth` of their slot (e.g. RB2 → RB1, not RB1 → RB2 or WR5 → WR4).
  - If Discord is down, changes stay "pending" and are retried on the next run. Switching to a
    different webhook while alerts are pending asks before sending them to the new one.
  - With a Sleeper username set, the bot finds that user's in-season leagues on every check, and
    only players free in at least one of them trigger an alert. Each alert shows the player's next game, his projection in your leagues' scoring
    formats, and the leagues where he's available.
  - With no webhook set, the bot is paused: it keeps its snapshot current but records no
    changes, so setting a webhook later doesn't flood Discord with stale alerts.
- Every check is logged with its time and result, shown under "Recent checks" in the admin UI.
  The UI can also send a test alert with made-up players and leagues, laid out like a real one.

## Develop

### Docker

```sh
# build and run local code (needs a .env, see .env.example)
docker build --platform linux/amd64 -t ghcr.io/edufresne/waiverbot:latest . && docker compose up -d
docker compose logs -f      # follow logs
./deploy.sh                 # go back to the published image
```

Every push to `main` builds the image for Linux amd64 and publishes it to
`ghcr.io/edufresne/waiverbot:latest` (`.github/workflows/publish.yml`). Pushing a
semantic version git tag (`1.2.3` or `1.2.3-rc.1`, no `v` prefix) publishes an image with the same
tag, without moving `latest`:

```sh
git tag 0.1.0 && git push origin 0.1.0   # publishes ghcr.io/edufresne/waiverbot:0.1.0
```

### Local

```sh
uv sync
uv run pytest
ADMIN_PASSWORD=dev uv run uvicorn waiverbot.main:app --reload   # :8000, log in as admin / dev
```

## API

Interactive API docs, listing every endpoint with request and response schemas, are
served at `/docs`, behind the same login: <http://localhost:8080/docs> in Docker, or
<http://localhost:8000/docs> when running locally (see [Develop](#develop)).
