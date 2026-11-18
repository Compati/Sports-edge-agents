"""Data freshness: ages measured in code, stale sportsbook prices cap confidence, the tool reports it."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from contracts import confidence
from contracts.tools import GetDataFreshnessRequest, PredictSlateRequest, ScanSlateRequest
from data.db import connect, init_schema
from mcp_servers import model as model_srv
from mcp_servers.common import Database
from model import freshness

NOW = datetime(2026, 11, 14, 12, 0)
KICK = NOW + timedelta(days=1)


def _db(kick=KICK, status="scheduled"):
    conn = connect(":memory:")
    init_schema(conn)
    for gid, home, away in (("g1", "MIN", "BUF"), ("g2", "ATL", "CIN")):
        conn.execute(
            "INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
            " is_synthetic) VALUES (?, 2026, 11, 'REG', ?, ?, ?, ?, FALSE)", [gid, home, away, kick, status])
    return conn


def _book(conn, gid, book, home, away, at, source="odds_api"):
    for side, price in (("home", home), ("away", away)):
        conn.execute("INSERT INTO odds VALUES (?, ?, ?, 'moneyline', ?, NULL, ?, ?, FALSE, ?, FALSE)",
                     [f"{gid}:{book}:{side}:{source}", gid, book, side, price, at, source])


def _doc(conn, kind, team, at):
    conn.execute("INSERT INTO rag_docs VALUES (?, ?, ?, NULL, ?, 't', 'b', NULL, FALSE)", [f"{kind}:{team}", kind, team, at])


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setattr(model_srv, "_now", lambda: NOW)


def test_fresh_prices_are_ok_and_old_ones_are_stale():
    conn = _db()
    _book(conn, "g1", "dk", -150, 130, NOW - timedelta(hours=1))
    f = freshness.compute(conn, 2026, 11, NOW)
    assert f.source("sportsbooks").status == freshness.OK and not f.odds_stale and f.odds_age_hours == 1.0
    conn.execute("DELETE FROM odds")
    _book(conn, "g1", "dk", -150, 130, NOW - timedelta(hours=30))
    f = freshness.compute(conn, 2026, 11, NOW)
    assert f.odds_stale and f.odds_age_hours == 30.0 and "stale" in f.summary


def test_nflverse_only_is_missing_not_stale():
    """A game with only the nflverse line has no live book: that is a gap (thin_market), not stale prices."""
    conn = _db()
    _book(conn, "g1", "nflverse", -150, 130, NOW - timedelta(hours=100), source="nflverse")
    f = freshness.compute(conn, 2026, 11, NOW)
    assert f.source("sportsbooks").status == freshness.MISSING and not f.odds_stale
    assert "No live sportsbook prices" in f.summary and "not stale" not in f.summary  # missing is not 'not stale'


def test_a_finished_week_has_nothing_to_be_stale_for():
    conn = _db(kick=NOW - timedelta(days=2), status="final")
    _book(conn, "g1", "dk", -150, 130, NOW - timedelta(days=5))
    f = freshness.compute(conn, 2026, 11, NOW)
    assert f.source("sportsbooks").status == freshness.NOT_APPLICABLE and not f.odds_stale


def test_text_sources_are_advisory_and_results_lag_is_reported():
    conn = _db()
    _book(conn, "g1", "dk", -150, 130, NOW - timedelta(hours=1))
    _doc(conn, "news", "MIN", NOW - timedelta(hours=100))
    _doc(conn, "injury", "BUF", NOW - timedelta(hours=2))
    conn.execute(  # played yesterday, no final score recorded
        "INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status, is_synthetic)"
        " VALUES ('old', 2026, 10, 'REG', 'DEN', 'LV', ?, 'scheduled', FALSE)", [NOW - timedelta(days=1)])
    f = freshness.compute(conn, 2026, 11, NOW)
    assert f.source("news").status == freshness.STALE and f.source("injuries").status == freshness.OK
    assert f.source("results").status == freshness.STALE and "1 played game" in f.source("results").detail
    assert not f.odds_stale  # advisory sources never trigger the cap


def test_stale_flag_lowers_the_cap_but_never_raises_it():
    assert confidence.confidence_cap("books", 4, 2) == confidence.LEVELS
    assert confidence.confidence_cap("books", 4, 2, stale=True) == confidence.CAP_STALE
    assert confidence.confidence_cap("books", 1, 0, stale=True) == confidence.CAP_STALE  # min(5, 3)
    assert confidence.confidence_cap("model", 0, 0, stale=True) == confidence.CAP_MODEL_ONLY  # 2 stays 2
    assert confidence.base_confidence(0.90, "books", 4, 2, stale=True) == confidence.CAP_STALE


def test_predict_slate_caps_and_flags_when_prices_are_stale(pinned):
    conn = _db()
    for book, h, a in (("dk", -400, 330), ("fd", -420, 340), ("mgm", -410, 335)):
        _book(conn, "g1", book, h, a, NOW - timedelta(hours=20))
    res = model_srv.predict_slate(Database(conn=conn), PredictSlateRequest(season=2026, week=11, model_version="elo_v1"))
    g1 = next(r for r in res.rows if r.game_id == "g1")
    assert res.odds_stale and res.odds_age_hours == 20.0
    assert "stale_data" in g1.flags and g1.confidence_cap == confidence.CAP_STALE and g1.base_confidence <= 3
    g2 = next(r for r in res.rows if r.game_id == "g2")
    assert g2.basis == "model" and "stale_data" not in g2.flags  # no market to be stale about


def test_predict_slate_is_unchanged_when_prices_are_fresh(pinned):
    conn = _db()
    for book, h, a in (("dk", -400, 330), ("fd", -420, 340), ("mgm", -410, 335)):
        _book(conn, "g1", book, h, a, NOW - timedelta(hours=1))
    res = model_srv.predict_slate(Database(conn=conn), PredictSlateRequest(season=2026, week=11, model_version="elo_v1"))
    g1 = next(r for r in res.rows if r.game_id == "g1")
    assert not res.odds_stale and "stale_data" not in g1.flags and g1.confidence_cap == confidence.LEVELS


def test_tool_and_scan_slate_report_the_same_staleness(pinned):
    conn = _db()
    _book(conn, "g1", "dk", -150, 130, NOW - timedelta(hours=20))
    db = Database(conn=conn)
    tool = model_srv.get_data_freshness(db, GetDataFreshnessRequest(season=2026, week=11))
    assert tool.odds_stale and tool.odds_age_hours == 20.0 and tool.as_of == NOW
    assert {s.source for s in tool.sources} == {"sportsbooks", "exchanges", "injuries", "news", "results"}
    scan = model_srv.scan_slate(db, ScanSlateRequest(season=2026, week=11, model_version="elo_v1"))
    assert scan.odds_stale and scan.odds_age_hours == 20.0
