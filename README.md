# waiverbot

Watches Sleeper NFL depth charts and posts changes to Discord, so you can grab
the new starter off waivers before your league-mates notice.

## Run it

```sh
cp .env.example .env   # set ADMIN_PASSWORD
docker build -t waiverbot .
docker run -d --name waiverbot --env-file .env -p 127.0.0.1:8080:8000 -v waiverbot_data:/data waiverbot
open http://localhost:8080   # then paste your Discord webhook URL into Settings
```

The command publishes the port on `127.0.0.1` only, because basic auth over plain HTTP sends the
password in the clear. To reach it from another machine, put it behind HTTPS (for example
Caddy or Tailscale) rather than opening the port.

SQLite lives in the `waiverbot_data` volume at `/data/waiverbot.db`. Run only one container at
a time against it.

The image doesn't schedule anything itself. Have a scheduler (cron, a Kubernetes CronJob) call:

```sh
curl -fsS -u "$ADMIN_USER:$ADMIN_PASSWORD" -X POST http://localhost:8080/api/run
```

Every 6 hours is plenty: Sleeper asks that its player list be pulled sparingly.

## Deploy to Kubernetes

Needs `git`, `docker`, `kubectl` and a running [kind](https://kind.sigs.k8s.io) cluster
(`kind create cluster` makes one and points `kubectl` at it). This clones the repo into
`./waiverbot`, builds the image locally, loads it into kind and deploys it; no registry needed.
Rerun it from the same folder to update:

```sh
curl -fsSL https://raw.githubusercontent.com/edufresne/waiverbot/main/k8s/deploy.sh | bash
```

The first install generates a login and saves it in `waiverbot/.env`. To change it, edit that file
and rerun. From a checkout, `k8s/deploy.sh` deploys the code as it is there.

```sh
kubectl port-forward svc/waiverbot 8080:8000      # then open http://localhost:8080
kubectl create job --from=cronjob/waiverbot-run waiverbot-run-now   # trigger a check now
```

`k8s/config.yaml` holds one pod with a volume for SQLite, a cluster-internal service, and a CronJob
that calls `/api/run` every 6 hours. The login is stored as a Secret made from `.env`.
`kubectl delete -f k8s/config.yaml` also deletes the volume, and the database with it.

## How it works

- One container (FastAPI on uvicorn) serves the admin page and API behind HTTP basic auth.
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
docker rm -f waiverbot      # then build and run again (see above) after code or UI changes
docker logs -f waiverbot    # follow logs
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
