"""Fetch Sleeper players, diff depth charts against the last snapshot, alert Discord."""

import re
import time
from datetime import date

import httpx
from pydantic import BaseModel, Field, field_validator
from sqlalchemy import delete, func, insert, select, update

from waiverbot.db import Change, Player, Setting, connect

SLEEPER = "https://api.sleeper.app"
DISCORD_LIMIT = 2000  # characters per message
# (projection stat, label, points per reception) for each common scoring format
SCORING = [
    ("pts_ppr", "PPR", 1.0),
    ("pts_half_ppr", "half PPR", 0.5),
    ("pts_std", "standard", 0.0),
]
WEBHOOK_RE = re.compile(r"^https://([a-z]+\.)?discord(app)?\.com/api/webhooks/")
USERNAME_RE = re.compile(r"[A-Za-z0-9_]{1,40}")
ACTIVE_LEAGUE = {
    "in_season",
    "post_season",
}  # not pre_draft: empty rosters, all "available"


class Settings(BaseModel):
    discord_webhook_url: str = ""
    positions: str = "QB,RB,WR,TE"
    # Only alert when a player is/was within the top N of their slot.
    max_depth: int = Field(2, ge=1, le=10)
    # Only alert on players free in at least one of this user's active leagues. Empty: alert on all.
    sleeper_username: str = ""

    @field_validator("discord_webhook_url")
    @classmethod
    def _discord_only(cls, v: str) -> str:
        # The server POSTs to this URL, so don't let it point anywhere but Discord.
        if v and not WEBHOOK_RE.match(v):
            raise ValueError("must be a Discord webhook URL")
        return v

    @field_validator("sleeper_username")
    @classmethod
    def _plain_username(cls, v: str) -> str:
        # It goes into a Sleeper URL path, so allow only the characters usernames use.
        v = v.strip()
        if v and not USERNAME_RE.fullmatch(v):
            raise ValueError("Sleeper usernames are letters, numbers and underscores")
        return v

    def position_set(self) -> set[str]:
        return {p.strip().upper() for p in self.positions.split(",") if p.strip()}


def get_settings() -> Settings:
    with connect() as s:
        rows = s.scalars(select(Setting)).all()
    return Settings(**{r.key: r.value for r in rows if r.key in Settings.model_fields})


def save_settings(settings: Settings) -> None:
    with connect() as s:
        for key, value in settings.model_dump().items():
            s.merge(Setting(key=key, value=str(value)))


def pending_for_other_webhook(settings: Settings) -> int:
    """How many unsent alerts saving these settings would redirect to a different webhook."""
    url = settings.discord_webhook_url
    if not url or url == get_settings().discord_webhook_url:
        return 0
    with connect() as s:
        return s.scalar(select(func.count(Change.id)).where(~Change.notified)) or 0


def sleeper_get(path: str):
    r = httpx.get(SLEEPER + path, timeout=60)
    r.raise_for_status()
    return r.json()


def fetch_players() -> dict[str, dict]:
    raw = sleeper_get("/v1/players/nfl")
    # A truncated/empty response would wipe the baseline and hide the next round of changes.
    if not isinstance(raw, dict) or len(raw) < 1000:
        raise RuntimeError(
            "Sleeper returned an unexpectedly small or malformed player list"
        )
    return {
        pid: {
            "player_id": pid,
            "name": p.get("full_name")
            or f"{p.get('first_name') or ''} {p.get('last_name') or ''}".strip(),
            "team": p.get("team"),
            "position": p.get("position"),
            "depth_chart_position": p.get("depth_chart_position"),
            "depth_chart_order": p.get("depth_chart_order"),
        }
        for pid, p in raw.items()
    }


def slot(p: dict) -> str:
    return f"{p['team'] or 'FA'} {p['depth_chart_position'] or '-'}{p['depth_chart_order'] or ''}"


def detect_changes(
    old: dict, new: dict, positions: set[str], max_depth: int
) -> list[dict]:
    changes = []
    for pid, n in new.items():
        o = old.get(pid)
        if o is None or n["position"] not in positions:
            continue
        # Promotions only (pickup candidates): now in the top max_depth, and higher than before.
        was, now = o["depth_chart_order"], n["depth_chart_order"]
        if now is None or now > max_depth or (was is not None and now >= was):
            continue
        changes.append(
            {
                "player_id": pid,
                "name": n["name"],
                "position": n["position"],
                "old": slot(o),
                "new": slot(n),
            }
        )
    return changes


def fetch_leagues(username: str) -> list[dict]:
    """The user's in-season NFL leagues, each with the set of rostered player IDs."""
    user = sleeper_get(f"/v1/user/{username}")
    if not user:  # Sleeper answers 200 with null for unknown users
        raise RuntimeError(
            f"Sleeper user {username} not found. Check the username in Settings."
        )
    season = sleeper_get("/v1/state/nfl")["league_season"]
    leagues = []
    for lg in sleeper_get(f"/v1/user/{user['user_id']}/leagues/nfl/{season}") or []:
        if lg.get("status") not in ACTIVE_LEAGUE:
            continue
        rosters = sleeper_get(f"/v1/league/{lg['league_id']}/rosters") or []
        leagues.append(
            {
                "name": lg["name"].strip(),
                "rec": (lg.get("scoring_settings") or {}).get("rec", 0),
                "rostered": {p for r in rosters for p in r.get("players") or []},
            }
        )
    return leagues


def fetch_outlook(teams: set[str], positions: set[str]) -> tuple[dict, dict]:
    """Each team's next unplayed game, and projections for those weeks by (player_id, week)."""
    season = sleeper_get("/v1/state/nfl")["season"]
    next_game = {}
    schedule = sleeper_get(f"/schedule/nfl/regular/{season}")
    for g in sorted(schedule, key=lambda g: g["date"]):
        if g["status"] == "pre_game":
            next_game.setdefault(g["home"], g)
            next_game.setdefault(g["away"], g)
    query = "&".join(f"position[]={p}" for p in sorted(positions))
    proj = {}
    for week in {next_game[t]["week"] for t in teams if t in next_game}:
        for p in sleeper_get(
            f"/projections/nfl/{season}/{week}?season_type=regular&{query}"
        ):
            proj[(p["player_id"], week)] = p.get("stats") or {}
    return next_game, proj


def describe(
    pid: str, team, open_leagues: list[dict], next_game: dict, proj: dict
) -> str:
    parts = []
    if game := next_game.get(team):
        home = game["home"] == team
        day = date.fromisoformat(game["date"])
        opp = f"vs {game['away']}" if home else f"@ {game['home']}"
        parts.append(f"Wk {game['week']} {opp}, {day:%a %b} {day.day}")
        stats = proj.get((pid, game["week"]), {})
        # Show the projection in each scoring format your open leagues use (PPR if none set).
        wanted = {
            min(SCORING, key=lambda s: abs(s[2] - lg["rec"]))[0] for lg in open_leagues
        } or {"pts_ppr"}
        pts = [
            f"{stats[k]:.1f} {label}"
            for k, label, _ in SCORING
            if k in wanted and k in stats
        ]
        if pts:
            parts.append("Proj " + ", ".join(pts))
    if open_leagues:
        parts.append("Available in " + ", ".join(lg["name"] for lg in open_leagues))
    return " | ".join(parts)


def enrich(changes: list[dict], new: dict, username: str) -> list[dict]:
    """Drop players rostered in every league, and add next game, projection and open leagues."""
    leagues = fetch_leagues(username) if username else []
    kept = []
    for c in changes:
        open_leagues = [lg for lg in leagues if c["player_id"] not in lg["rostered"]]
        # With a username set, a player free in none of your active leagues isn't actionable.
        if username and not open_leagues:
            continue
        kept.append((c, new[c["player_id"]]["team"], open_leagues))
    if not kept:
        return []
    try:
        next_game, proj = fetch_outlook(
            {team for _, team, _ in kept} - {None}, {c["position"] for c, _, _ in kept}
        )
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        # Next game and projections are extras; an alert without them beats no alert.
        next_game, proj = {}, {}
    return [
        {**c, "details": describe(c["player_id"], team, ol, next_game, proj) or None}
        for c, team, ol in kept
    ]


def send_discord(url: str, content: str) -> None:
    for _ in range(3):
        r = httpx.post(
            url,
            json={"content": content, "allowed_mentions": {"parse": []}},
            timeout=10,
        )
        if r.status_code == 429:
            time.sleep(float(r.json().get("retry_after", 1)))
            continue
        break
    # Not raise_for_status(): its message includes the URL, and the URL is the secret.
    if r.is_error:
        raise RuntimeError(f"Discord returned HTTP {r.status_code}")


def alert_text(name, position, old, new, details=None) -> str:
    line = f"**{name}** ({position}): {old} → {new}"
    text = f"{line}\n> {details}" if details else line
    # Discord rejects longer messages, and one rejected alert would block all later ones.
    return text if len(text) <= DISCORD_LIMIT else text[: DISCORD_LIMIT - 1] + "…"


# Made-up players and leagues, so a test alert can't be mistaken for a real move.
SAMPLE_CHANGES = [
    (
        "Sam Sample",
        "RB",
        "KC RB2",
        "KC RB1",
        "Wk 13 vs LV, Sun Dec 6 | Proj 14.2 PPR, 12.6 half PPR | Available in Sample League, Mock Draft Club",
    ),
    (
        "Tess Testwell",
        "WR",
        "DAL WR3",
        "DAL WR2",
        "Wk 13 @ NYG, Thu Dec 3 | Proj 9.8 PPR | Available in Sample League",
    ),
    (
        "Mo Mockley",
        "QB",
        "NYJ QB2",
        "NYJ QB1",
        "Wk 14 vs MIA, Sun Dec 13 | Proj 17.5 PPR, 17.5 half PPR | Available in Mock Draft Club",
    ),
]


def send_test_alert(url: str) -> None:
    send_discord(
        url,
        "**Test alert from waiverbot.** These players are made up; real alerts look like this:\n"
        + "\n".join(alert_text(*c) for c in SAMPLE_CHANGES),
    )


def notify_pending(webhook: str) -> int:
    """Send every un-notified change; rows are only marked sent after Discord accepts them."""
    if not webhook:
        return 0
    with connect() as s:
        rows = s.scalars(
            select(Change).where(~Change.notified).order_by(Change.id)
        ).all()
    # Pack alerts into as few messages as fit Discord's size limit.
    batches, batch, size = [], [], 0
    for r in rows:
        text = alert_text(r.name, r.position, r.old, r.new, r.details)
        if batch and size + len(text) + 1 > DISCORD_LIMIT:
            batches.append(batch)
            batch, size = [], 0
        batch.append((r.id, text))
        size += len(text) + 1
    if batch:
        batches.append(batch)
    sent = 0
    for batch in batches:
        send_discord(webhook, "\n".join(text for _, text in batch))
        with connect() as s:
            s.execute(
                update(Change)
                .where(Change.id.in_([i for i, _ in batch]))
                .values(notified=True)
            )
        sent += len(batch)
    return sent


def run() -> dict:
    settings = get_settings()
    new = fetch_players()
    with connect() as s:
        old = {
            r["player_id"]: r for r in s.execute(select(Player.__table__)).mappings()
        }
        # No webhook means paused: keep the snapshot fresh, but don't queue alerts that
        # would all fire, stale, once a webhook is set.
        changes = (
            detect_changes(old, new, settings.position_set(), settings.max_depth)
            if old and settings.discord_webhook_url
            else []
        )
        if changes:
            changes = enrich(changes, new, settings.sleeper_username)
        s.add_all(Change(**c) for c in changes)
        s.execute(delete(Player))
        s.execute(insert(Player), list(new.values()))
    return {
        "baseline": not old,
        "changes": len(changes),
        "notified": notify_pending(settings.discord_webhook_url),
    }
