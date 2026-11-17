"""get_game_evidence: one compact row per game, with the skeptic trigger decided in code."""
from __future__ import annotations

from datetime import datetime, timedelta

import pytest

from contracts.tools import GetGameEvidenceRequest
from data.db import connect, init_schema
from mcp_servers import model as model_srv
from mcp_servers.common import Database
from model import triage

NOW = datetime(2026, 11, 14, 12, 0)
KICK = NOW + timedelta(days=1)


def _game(conn, gid, home, away, kick, status="scheduled", hs=None, as_=None, week=11):
    conn.execute(
        "INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status, home_score,"
        " away_score, is_synthetic) VALUES (?, 2026, ?, 'REG', ?, ?, ?, ?, ?, ?, FALSE)",
        [gid, week, home, away, kick, status, hs, as_])


def _rest(conn, gid, home_days, away_days):
    for team, is_home, days in (("h", True, home_days), ("a", False, away_days)):
        conn.execute("INSERT INTO team_stats (game_id, team, is_home, rest_days, is_synthetic)"
                     " VALUES (?, ?, ?, ?, FALSE)", [f"{gid}", f"{team}{gid}", is_home, days])


def _book(conn, gid, book, home, away, at):
    for side, price in (("home", home), ("away", away)):
        conn.execute("INSERT INTO odds VALUES (?, ?, ?, 'moneyline', ?, NULL, ?, ?, FALSE, 'odds_api', FALSE)",
                     [f"{gid}:{book}:{side}:{at:%d%H%M}", gid, book, side, price, at])


@pytest.fixture
def db(monkeypatch):
    monkeypatch.setattr(model_srv, "_now", lambda: NOW)
    conn = connect(":memory:")
    init_schema(conn)
    _game(conn, "p1", "MIN", "BUF", NOW - timedelta(days=20), "final", 27, 20, week=7)  # MIN won
    _game(conn, "p2", "DEN", "MIN", NOW - timedelta(days=13), "final", 24, 10, week=8)  # MIN lost on the road
    _game(conn, "p3", "MIN", "CHI", NOW - timedelta(days=6), "final", 30, 3, week=10)  # MIN won
    _game(conn, "g1", "MIN", "ATL", KICK)
    _rest(conn, "g1", 7, 4)
    _book(conn, "g1", "dk", -150, 130, NOW - timedelta(hours=30))  # early line
    _book(conn, "g1", "fd", -150, 130, NOW - timedelta(hours=30))
    _book(conn, "g1", "dk", -200, 170, NOW - timedelta(hours=1))  # the line has moved toward MIN
    _book(conn, "g1", "fd", -210, 175, NOW - timedelta(hours=1))
    _game(conn, "g2", "SEA", "SF", KICK)  # no prices at all
    yield Database(conn=conn)
    conn.close()


def _rows(db, **kw):
    res = model_srv.get_game_evidence(db, GetGameEvidenceRequest(season=2026, week=11, model_version="elo_v1", **kw))
    return {r.game_id: r for r in res.rows}, res


def test_row_carries_form_rest_and_line_movement(db):
    rows, res = _rows(db)
    g1 = rows["g1"]
    assert g1.market_team == "MIN" and g1.market_side == "home" and g1.basis == "books"
    assert (g1.home_form.team, g1.home_form.last_n, g1.home_form.wins, g1.home_form.losses) == ("MIN", 3, 2, 1)
    assert (g1.home_form.points_for, g1.home_form.points_against) == (27 + 10 + 30, 20 + 24 + 3)
    assert g1.away_form.last_n == 0  # ATL has no earlier finals in this fixture
    assert (g1.home_form.rest_days, g1.away_form.rest_days, g1.rest_gap) == (7, 4, 3)
    assert g1.open_book_p is not None and g1.line_move > 0.03  # the favourite got shorter
    assert g1.line_move == pytest.approx(g1.book_p - g1.open_book_p, abs=1e-3)
    assert res.n_games == 2


def test_trigger_is_set_in_code_with_reasons(db):
    rows, _ = _rows(db)
    assert rows["g1"].skeptic_candidate and "line_moved" in rows["g1"].candidate_reasons
    assert rows["g1"].rest_gap == 3 and "rest_gap" not in rows["g1"].candidate_reasons  # rest is not a trigger
    assert rows["g2"].skeptic_candidate and "no_market" in rows["g2"].candidate_reasons  # no prices: model only


def test_game_ids_filter_and_unknown_ids_are_reported(db):
    rows, res = _rows(db, game_ids=["g2"])
    assert set(rows) == {"g2"} and res.n_games == 1
    with pytest.raises(ValueError, match="Not in season 2026 week 11: nope"):
        model_srv.get_game_evidence(db, GetGameEvidenceRequest(season=2026, week=11, game_ids=["nope"]))


def test_a_quiet_clear_favourite_is_not_a_candidate():
    assert triage.candidate_reasons([], 4, 0.01) == []
    assert triage.candidate_reasons([], 7, 0.039) == []  # just under both thresholds
    assert triage.candidate_reasons(["toss_up", "exchange_disagrees"], 1, None) == ["exchange_disagrees", "toss_up"]
    assert triage.candidate_reasons([], 8, None) == ["high_confidence"]
    assert triage.candidate_reasons([], 3, -0.04) == ["line_moved"]  # movement either way counts
