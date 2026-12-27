import json
import sqlite3
from contextlib import closing

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import func, select

from waiverbot import jobs
from waiverbot.db import Change, Player, connect, init_db
from waiverbot.main import app

AUTH = ("admin", "alpha:béta")  # a colon and non-ASCII must both work


def player(pid="1", team="KC", position="RB", dcp="RB", order=2, name="Joe Back"):
    return {
        "player_id": pid,
        "name": name,
        "team": team,
        "position": position,
        "depth_chart_position": dcp,
        "depth_chart_order": order,
    }


@pytest.fixture
def db(tmp_path, monkeypatch):
    """Fresh SQLite DB with schema, pointed to by DB_PATH."""
    monkeypatch.setenv("DB_PATH", str(tmp_path / "test.db"))
    # Keep runs off the network: no next game or projections unless a test sets them.
    monkeypatch.setattr(jobs, "fetch_outlook", lambda teams, positions: ({}, {}))
    monkeypatch.setenv("ADMIN_USER", "admin")
    monkeypatch.setenv("ADMIN_PASSWORD", AUTH[1])
    init_db()


@pytest.mark.parametrize(
    ("old", "new", "alerts"),
    [
        pytest.param(player(order=2), player(order=1), True, id="promoted-to-starter"),
        pytest.param(player(order=None), player(order=2), True, id="added-to-chart"),
        pytest.param(
            player(team="NYJ", order=3),
            player(team="KC", order=1),
            True,
            id="traded-into-starter",
        ),
        pytest.param(player(order=1), player(order=2), False, id="demoted"),
        pytest.param(
            player(order=1), player(order=None), False, id="starter-dropped-off"
        ),
        pytest.param(
            player(team="NYJ", order=1),
            player(team="KC", order=1),
            False,
            id="team-change-same-depth",
        ),
        pytest.param(player(order=4), player(order=3), False, id="promoted-but-deep"),
        pytest.param(player(order=5), player(order=4), False, id="too-deep"),
        pytest.param(
            player(position="LB", dcp="LB", order=2),
            player(position="LB", dcp="LB", order=1),
            False,
            id="non-fantasy-position",
        ),
        pytest.param(player(), player(), False, id="unchanged"),
        pytest.param(
            player(order=None), player(order=None, team="FA"), False, id="no-depth-info"
        ),
    ],
)
def test_detect_changes(old, new, alerts):
    changes = jobs.detect_changes(
        {"1": old}, {"1": new}, {"QB", "RB", "WR", "TE"}, max_depth=2
    )
    assert bool(changes) is alerts


def test_detect_changes_ignores_new_players():
    assert jobs.detect_changes({}, {"1": player(order=1)}, {"RB"}, 2) == []


def test_run_baselines_then_alerts_and_retries_failed_sends(db, monkeypatch):
    snapshots = iter(
        [{"1": player(order=2)}, {"1": player(order=1)}, {"1": player(order=1)}]
    )
    monkeypatch.setattr(jobs, "fetch_players", lambda: next(snapshots))
    jobs.save_settings(
        jobs.Settings(discord_webhook_url="https://discord.com/api/webhooks/1/x")
    )

    assert jobs.run() == {"baseline": True, "changes": 0, "notified": 0}

    def discord_down(url, content):
        raise RuntimeError("discord down")

    monkeypatch.setattr(jobs, "send_discord", discord_down)
    with pytest.raises(RuntimeError):
        jobs.run()
    with connect() as s:
        assert [
            tuple(r) for r in s.execute(select(Change.old, Change.new, Change.notified))
        ] == [("KC RB2", "KC RB1", False)]

    sent = []
    monkeypatch.setattr(jobs, "send_discord", lambda url, content: sent.append(content))
    assert jobs.run() == {"baseline": False, "changes": 0, "notified": 1}
    assert sent == ["**Joe Back** (RB): KC RB2 → KC RB1"]


def test_run_without_webhook_queues_nothing(db, monkeypatch):
    snapshots = iter([{"1": player(order=2)}, {"1": player(order=1)}])
    monkeypatch.setattr(jobs, "fetch_players", lambda: next(snapshots))
    jobs.run()
    assert jobs.run() == {"baseline": False, "changes": 0, "notified": 0}
    with connect() as s:
        assert s.scalars(select(Change)).all() == []
        assert s.scalar(select(Player.depth_chart_order)) == 1


def test_truncated_sleeper_response_keeps_snapshot(db, monkeypatch):
    with connect() as s:
        s.add(Player(**player()))
    monkeypatch.setattr(
        jobs.httpx,
        "get",
        lambda url, timeout: httpx.Response(
            200, json={"1": {}}, request=httpx.Request("GET", url)
        ),
    )
    with pytest.raises(RuntimeError, match="unexpectedly small"):
        jobs.run()
    with connect() as s:
        assert s.scalars(select(Player.player_id)).all() == ["1"]


def test_notify_marks_only_sent_chunks(db, monkeypatch):
    with connect() as s:
        s.add_all(
            Change(
                player_id=str(i),
                name="P",
                position="RB",
                old="a",
                new="b",
                details="x" * 150,
            )
            for i in range(45)
        )
    calls = []

    def flaky_discord(url, content):
        assert len(content) <= 2000
        calls.append(content.count("**P**"))
        if len(calls) == 2:
            raise RuntimeError("discord down")

    monkeypatch.setattr(jobs, "send_discord", flaky_discord)
    with pytest.raises(RuntimeError):
        jobs.notify_pending("https://discord.com/api/webhooks/1/x")
    assert calls == [11, 11]  # 171 chars per alert, so 11 fit in 2000
    with connect() as s:
        assert s.scalar(select(func.count()).where(Change.notified)) == 11


def test_send_discord_waits_out_rate_limit(monkeypatch):
    req = httpx.Request("POST", "https://discord.com/api/webhooks/1/x")
    replies = iter(
        [
            httpx.Response(429, json={"retry_after": 0.5}, request=req),
            httpx.Response(204, request=req),
        ]
    )
    monkeypatch.setattr(jobs.httpx, "post", lambda url, **kw: next(replies))
    slept = []
    monkeypatch.setattr(jobs.time, "sleep", slept.append)
    jobs.send_discord(str(req.url), "hi")
    assert slept == [0.5]


@pytest.mark.parametrize(
    "path", ["/", "/api/settings", "/docs", "/openapi.json", "/nope"]
)
def test_everything_needs_the_full_password(db, path):
    with TestClient(app) as client:
        r = client.get(path)
        assert r.status_code == 401
        assert r.headers["www-authenticate"].startswith("Basic ")
        assert client.get(path, auth=("admin", "alpha")).status_code == 401
        assert client.get(path, auth=("root", AUTH[1])).status_code == 401
        assert client.get(path, auth=AUTH).status_code == (
            404 if path == "/nope" else 200
        )


@pytest.mark.parametrize("password", [None, ""])
def test_refuses_to_start_without_a_password(db, monkeypatch, password):
    if password is None:
        monkeypatch.delenv("ADMIN_PASSWORD")
    else:
        monkeypatch.setenv("ADMIN_PASSWORD", password)
    with pytest.raises(RuntimeError, match="ADMIN_PASSWORD"), TestClient(app):
        pass


def test_changing_webhook_with_unsent_alerts_needs_confirmation(db):
    old, new = (f"https://discord.com/api/webhooks/{i}/x" for i in (1, 2))
    jobs.save_settings(jobs.Settings(discord_webhook_url=old))
    with connect() as s:
        s.add(Change(player_id="1", name="P", position="RB", old="a", new="b"))
    with TestClient(app) as client:
        client.auth = AUTH

        def save(url, **params):
            body = {"discord_webhook_url": url}
            return client.put("/api/settings", json=body, params=params).status_code

        assert save(old) == 200  # same channel
        assert save(new) == 409
        assert jobs.get_settings().discord_webhook_url == old
        assert save("") == 200  # pausing sends nothing
        assert save(new) == 409  # and isn't a way around the check
        assert save(new, move_pending=True) == 200
        assert jobs.get_settings().discord_webhook_url == new


def test_oversized_alert_is_cut_to_discords_limit():
    text = jobs.alert_text("Joe Back", "RB", "KC RB2", "KC RB1", "x" * 3000)
    assert len(text) == jobs.DISCORD_LIMIT
    assert text.startswith("**Joe Back** (RB): KC RB2 → KC RB1\n> xxx")


def test_settings_api_rejects_non_discord_webhook(db):
    with TestClient(app) as client:
        client.auth = AUTH
        r = client.put(
            "/api/settings",
            json={
                "discord_webhook_url": "http://169.254.169.254/",
                "positions": "RB",
                "max_depth": 2,
            },
        )
        assert r.status_code == 422
        r = client.put(
            "/api/settings",
            json={"positions": "RB", "max_depth": 2, "sleeper_username": "../admin"},
        )
        assert r.status_code == 422
        r = client.put(
            "/api/settings",
            json={"discord_webhook_url": "", "positions": "RB,WR", "max_depth": 3},
        )
        assert r.status_code == 200
        assert client.get("/api/settings").json()["max_depth"] == 3


def test_runs_are_logged_with_result_or_error(db, monkeypatch):
    snapshots = iter([{"1": player()}])
    monkeypatch.setattr(jobs, "fetch_players", lambda: next(snapshots))
    with TestClient(app, raise_server_exceptions=False) as client:
        client.auth = AUTH
        assert client.post("/api/run").status_code == 200
        assert client.post("/api/run").status_code == 500  # snapshots exhausted
        runs = client.get("/api/runs").json()
    assert [(r["ok"], r["baseline"], r["error"]) for r in runs] == [
        (False, False, "StopIteration"),
        (True, True, None),
    ]


def test_test_alert_uses_real_layout_and_hides_url_on_failure(db, monkeypatch):
    url = "https://discord.com/api/webhooks/1/secret-token"
    body = {"discord_webhook_url": url, "positions": "RB", "max_depth": 2}
    sent = []
    real_send = jobs.send_discord
    monkeypatch.setattr(jobs, "send_discord", lambda u, content: sent.append(content))
    with TestClient(app) as client:
        client.auth = AUTH
        assert client.post("/api/test-webhook", json=body).status_code == 200
        assert sent[0].splitlines()[1:3] == [
            "**Sam Sample** (RB): KC RB2 → KC RB1",
            (
                "> Wk 13 vs LV, Sun Dec 6 | Proj 14.2 PPR, 12.6 half PPR"
                " | Available in Sample League, Mock Draft Club"
            ),
        ]
        empty = {**body, "discord_webhook_url": ""}
        assert client.post("/api/test-webhook", json=empty).status_code == 400

        monkeypatch.setattr(jobs, "send_discord", real_send)
        monkeypatch.setattr(
            jobs.httpx,
            "post",
            lambda u, **kw: httpx.Response(404, request=httpx.Request("POST", u)),
        )
        r = client.post("/api/test-webhook", json=body)
    assert r.status_code == 502
    assert r.json()["detail"] == "Discord returned HTTP 404"


LEAGUES = [
    {"name": "Bench Mob", "rec": 1.0, "rostered": {"2"}},
    {"name": "Work League", "rec": 0.5, "rostered": {"1", "2"}},
]
NEXT_GAME = {"KC": {"week": 13, "home": "KC", "away": "LAR", "date": "2026-12-03"}}


def test_enrich_drops_fully_rostered_and_describes_the_rest(monkeypatch):
    monkeypatch.setattr(jobs, "fetch_leagues", lambda username: LEAGUES)
    monkeypatch.setattr(
        jobs,
        "fetch_outlook",
        lambda teams, positions: (
            NEXT_GAME,
            {("1", 13): {"pts_ppr": 5.76, "pts_half_ppr": 4.57}},
        ),
    )
    new = {"1": player(pid="1"), "2": player(pid="2")}
    changes = [{"player_id": pid, "position": "RB"} for pid in new]
    assert jobs.enrich(changes, new, "eric_d") == [
        {
            "player_id": "1",
            "position": "RB",
            "details": "Wk 13 vs LAR, Thu Dec 3 | Proj 5.8 PPR | Available in Bench Mob",
        }
    ]


def test_enrich_still_alerts_when_projections_are_down(monkeypatch):
    monkeypatch.setattr(jobs, "fetch_leagues", lambda username: LEAGUES)

    def down(teams, positions):
        raise httpx.ConnectError("sleeper down")

    monkeypatch.setattr(jobs, "fetch_outlook", down)
    new = {"1": player(pid="1")}
    [change] = jobs.enrich([{"player_id": "1", "position": "RB"}], new, "eric_d")
    assert change["details"] == "Available in Bench Mob"


def sleeper_api(monkeypatch, routes: dict):
    """Fake Sleeper: each path maps to the JSON it returns."""

    def get(url, timeout):
        path = url.removeprefix(jobs.SLEEPER)
        body = json.dumps(
            routes[path]
        )  # json=None would send an empty body, not "null"
        return httpx.Response(200, content=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(jobs.httpx, "get", get)


def test_fetch_leagues_uses_only_active_leagues(monkeypatch):
    in_season = {
        "name": "Bench Mob",
        "status": "in_season",
        "scoring_settings": {"rec": 0.5},
    }
    sleeper_api(
        monkeypatch,
        {
            "/v1/user/eric_d": {"user_id": "77"},
            "/v1/state/nfl": {"league_season": "2026"},
            "/v1/user/77/leagues/nfl/2026": [
                {"league_id": "1", **in_season},
                {"league_id": "2", "name": "Dead League", "status": "pre_draft"},
                {"league_id": "3", "name": "Last Year", "status": "complete"},
            ],
            "/v1/league/1/rosters": [{"players": ["10", "11"]}, {"players": None}],
        },
    )
    assert jobs.fetch_leagues("eric_d") == [
        {"name": "Bench Mob", "rec": 0.5, "rostered": {"10", "11"}}
    ]


def test_unknown_sleeper_user_gives_a_clear_error(monkeypatch):
    sleeper_api(monkeypatch, {"/v1/user/nobody": None})
    with pytest.raises(RuntimeError, match="user nobody not found"):
        jobs.fetch_leagues("nobody")


def test_username_with_no_active_leagues_alerts_on_nobody(monkeypatch):
    monkeypatch.setattr(jobs, "fetch_leagues", lambda username: [])
    new = {"1": player(pid="1")}
    change = {"player_id": "1", "position": "RB"}
    assert jobs.enrich([change], new, "eric_d") == []
    assert len(jobs.enrich([change], new, "")) == 1  # no username: no filtering


def test_init_db_adds_details_column_to_existing_db(tmp_path, monkeypatch):
    path = tmp_path / "old.db"
    # changes table as the first release created it
    with closing(sqlite3.connect(path)) as conn, conn:
        conn.execute(
            "CREATE TABLE changes (id INTEGER PRIMARY KEY, detected_at TEXT NOT NULL"
            " DEFAULT CURRENT_TIMESTAMP, player_id TEXT NOT NULL, name TEXT, position TEXT,"
            " old TEXT, new TEXT, notified INTEGER NOT NULL DEFAULT 0)"
        )
        conn.execute("INSERT INTO changes (player_id, name) VALUES ('1', 'Old Row')")
    monkeypatch.setenv("DB_PATH", str(path))
    init_db()
    init_db()  # second start must not try to add it again
    with connect() as s:
        assert s.execute(select(Change.name, Change.details)).all() == [
            ("Old Row", None)
        ]
