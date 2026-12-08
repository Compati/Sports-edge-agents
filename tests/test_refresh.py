import math
from datetime import datetime, timedelta

import pytest

from data.db import connect, init_schema
from data.refresh import current_season, format_summary, run_steps
from data.synthetic import generate, load
from model.slate_log import snapshot
from model.slate_report import evaluate, format_report


def test_current_season_rolls_over_in_march():
    assert current_season(datetime(2026, 10, 31)) == 2026
    assert current_season(datetime(2027, 1, 20)) == 2026  # playoffs
    assert current_season(datetime(2027, 3, 1)) == 2027


def test_one_failing_step_does_not_stop_the_rest():
    calls = []

    def ok():
        calls.append("ok")
        return "fine"

    def boom():
        raise RuntimeError("feed down")

    results = run_steps([("a", ok), ("b", boom), ("c", ok)])
    assert [r.ok for r in results] == [True, False, True] and calls == ["ok", "ok"]
    assert results[1].detail == "RuntimeError: feed down"
    text = format_summary(results, 2026, datetime(2026, 11, 1, 12, 0))
    assert "FAIL b" in text and "ok   a" in text and "season 2026" in text


def _db(path=":memory:"):
    conn = connect(path)
    init_schema(conn)
    load(conn, generate(seed=4, seasons=(2022, 2023)))
    return conn


def test_snapshot_records_both_sides_and_only_games_not_yet_started(tmp_path):
    path = str(tmp_path / "s.duckdb")
    conn = _db(path)
    first_kick = conn.execute("SELECT min(kickoff) FROM games WHERE status <> 'final'").fetchone()[0]
    conn.close()
    now = first_kick - timedelta(days=2)
    assert snapshot(path, now=now) == 16 * 2  # every unplayed game of the slate, both sides
    conn = connect(path)
    assert conn.execute("SELECT DISTINCT snapshot_at, model_version, is_synthetic"
                        " FROM slate_snapshots").fetchall() == [(now, "logreg_v3", True)]
    conn.close()
    assert snapshot(path, now=first_kick + timedelta(days=30)) == 0  # nothing left before kickoff


def _insert_snapshot(conn, at, gid, season, week, kick, fair, synthetic=False):
    conn.execute(
        "INSERT INTO slate_snapshots (snapshot_at, game_id, side, season, week, kickoff, model_version,"
        " book, price_american, fair_p, model_p, gap, assessment, estimate_p, ev, ev_if_model_right,"
        " is_synthetic) VALUES (?, ?, 'home', ?, ?, ?, 'logreg_v3', 'b', -110, ?, 0.7, ?, 'agrees', ?,"
        " 0, 0, ?)", [at, gid, season, week, kick, fair, 0.7 - fair, fair, synthetic])


def test_report_uses_the_last_pre_kickoff_snapshot_and_skips_synthetic():
    conn = _db()
    assert evaluate(conn)["versions"] == {}  # nothing snapshotted yet
    played = conn.execute(
        "SELECT game_id, season, week, kickoff, home_score > away_score FROM games"
        " WHERE status = 'final' AND home_score <> away_score ORDER BY kickoff LIMIT 2").fetchall()
    for gid, season, week, kick, _won in played:
        _insert_snapshot(conn, kick - timedelta(days=3), gid, season, week, kick, 0.50, True)
        _insert_snapshot(conn, kick - timedelta(days=1), gid, season, week, kick, 0.60, True)  # the one used
        _insert_snapshot(conn, kick + timedelta(days=1), gid, season, week, kick, 0.90, True)  # after kickoff
    assert evaluate(conn)["versions"] == {}  # synthetic snapshots are never graded
    conn.execute("UPDATE slate_snapshots SET is_synthetic = FALSE")
    rep = evaluate(conn)["versions"]["logreg_v3"]
    expected = sum(-math.log(0.6 if won else 0.4) for *_, won in played) / 2
    assert rep["n_games"] == 2 and rep["market_log_loss"] == pytest.approx(expected)
    assert not rep["enough_games"] and "too few to draw a conclusion" in format_report(evaluate(conn))


def test_default_steps_cover_a_range_of_seasons_without_running_them():
    from data.refresh import default_steps

    names = [n for n, _ in default_steps(None, 2026, 2018)]
    assert names == ["nflverse", "injuries", "injury_load", "news", "odds", "kalshi", "polymarket", "grade",
                     "grade_predictions", "grade_lines", "lessons", "snapshot"]
    assert [n for n, _ in default_steps(None, 2026)] == names  # single-season default still works
