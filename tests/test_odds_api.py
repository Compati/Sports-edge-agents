import json
from datetime import datetime
from pathlib import Path

from data import odds_api
from data.collect import export_all, import_all
from data.db import connect, init_schema

SAMPLE = json.loads((Path(__file__).parent / "data_odds_api_sample.json").read_text())
NOW = datetime(2026, 11, 1, 18, 0)


def _games(events):
    """One stored unplayed game per sample event, kickoff = commence time."""
    out = []
    for i, ev in enumerate(events):
        h, a = odds_api.TEAM_NAMES[ev["home_team"]], odds_api.TEAM_NAMES[ev["away_team"]]
        out.append((f"g{i}", h, a, odds_api._utc(ev["commence_time"])))
    return out


def _db(events):
    conn = connect(":memory:")
    init_schema(conn)
    for gid, h, a, ko in _games(events):
        conn.execute(
            "INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff,"
            " status, is_synthetic) VALUES (?, 2026, 9, 'REG', ?, ?, ?, 'scheduled', FALSE)",
            [gid, h, a, ko])
    return conn


def test_every_team_name_maps_to_a_distinct_id():
    assert len(set(odds_api.TEAM_NAMES.values())) == 32


def test_sample_loads_both_sides_per_book_and_is_idempotent():
    conn = _db(SAMPLE)
    res = odds_api.load(conn, SAMPLE, NOW)
    assert res["skipped"] == [] and res["new"] == res["quotes"] > 0
    assert odds_api.load(conn, SAMPLE, NOW)["new"] == 0
    bad = conn.execute("""SELECT game_id, book FROM odds WHERE source = 'odds_api'
                          GROUP BY 1, 2 HAVING count(DISTINCT side) <> 2""").fetchall()
    assert bad == []


def test_started_and_unmatched_games_are_skipped():
    ev = SAMPLE[0]
    later = odds_api._utc(ev["commence_time"]).replace(day=28)
    rows, skipped = odds_api.build_rows([ev], _games([ev]), later)
    assert rows == [] and "already started" in skipped[0]
    rows, skipped = odds_api.build_rows([ev], [], NOW)
    assert rows == [] and "0 matching" in skipped[0]
    odd = dict(ev, home_team="Springfield Isotopes")
    assert "unknown team" in odds_api.build_rows([odd], _games([ev]), NOW)[1][0]


def test_line_movement_appends_a_new_quote():
    conn = _db(SAMPLE)
    odds_api.load(conn, SAMPLE, NOW)
    moved = json.loads(json.dumps(SAMPLE))
    bk = moved[0]["bookmakers"][0]
    bk["markets"][0]["last_update"] = "2026-11-02T01:15:00Z"
    bk["markets"][0]["outcomes"][0]["price"] += 10
    assert odds_api.load(conn, moved, NOW)["new"] == 2  # both sides of that one book


def test_collected_csv_round_trip(tmp_path):
    src, dst = _db(SAMPLE), _db(SAMPLE)
    odds_api.load(src, SAMPLE, NOW)
    n = export_all(src, tmp_path)["odds_api.csv"]
    assert n > 0 and import_all(dst, tmp_path)["odds_api.csv"] == n
    assert import_all(dst, tmp_path)["odds_api.csv"] == 0


def test_scan_slate_now_shops_across_books(monkeypatch):
    from mcp_servers import model as model_srv
    from mcp_servers.common import Database
    from mcp_servers.model import ScanSlateRequest, scan_slate

    monkeypatch.setattr(model_srv, "_now", lambda: NOW)  # scan_slate drops games already kicked off

    conn = _db(SAMPLE)
    odds_api.load(conn, SAMPLE, NOW)
    res = scan_slate(Database(conn=conn), ScanSlateRequest(season=2026, week=9, model_version="elo_v1"))
    assert res.rows and len({r.book for r in res.rows}) > 1
    from contracts.tiers import tier_for

    assert all(r.n_books >= 2 and r.tier == tier_for(r.ev, r.n_books) for r in res.rows)


def test_live_books_replace_stale_nflverse_quotes(monkeypatch):
    from mcp_servers import model as model_srv
    from mcp_servers.common import Database
    from mcp_servers.model import ScanSlateRequest, scan_slate

    monkeypatch.setattr(model_srv, "_now", lambda: NOW)  # scan_slate drops games already kicked off

    conn = _db(SAMPLE)
    for side, price in (("home", -155), ("away", 130)):  # a stale consensus line on every game
        for gid, *_ in _games(SAMPLE):
            conn.execute(
                "INSERT INTO odds VALUES (?, ?, 'nflverse', 'moneyline', ?, NULL, ?, ?, FALSE,"
                " 'nflverse', FALSE)", [f"{gid}:nv:{side}", gid, side, price, NOW])
    odds_api.load(conn, SAMPLE, NOW)
    res = scan_slate(Database(conn=conn), ScanSlateRequest(season=2026, week=9, model_version="elo_v1"))
    assert res.rows and "nflverse" not in {r.book for r in res.rows}


def test_spreads_and_totals_keep_their_lines():
    ev = json.loads(json.dumps(SAMPLE[0]))
    book = ev["bookmakers"][0]
    book["markets"] = [
        {"key": "spreads", "last_update": "2026-11-01T17:00:00Z", "outcomes": [
            {"name": ev["home_team"], "price": -110, "point": -3.5},
            {"name": ev["away_team"], "price": -110, "point": 3.5}]},
        {"key": "totals", "last_update": "2026-11-01T17:00:00Z", "outcomes": [
            {"name": "Over", "price": -105, "point": 44.5},
            {"name": "Under", "price": -115, "point": 44.5}]},
    ]
    ev["bookmakers"] = [book]
    rows, _ = odds_api.build_rows([ev], _games([ev]), NOW)
    assert [(r[3], r[4], r[5]) for r in rows] == [
        ("spread", "home", -3.5), ("spread", "away", 3.5), ("total", "over", 44.5), ("total", "under", 44.5)]
