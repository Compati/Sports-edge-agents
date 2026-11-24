"""Tests for the independent evaluation layer (model/evaluation.py)."""
from datetime import datetime, timedelta

import duckdb
import pytest

from contracts.confidence import expected_hit_rate
from data.db import init_schema
from model import evaluation as ev

KICK = datetime(2026, 11, 8, 18, 0)


def _db() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    init_schema(conn)
    return conn


def _game(conn, gid: str, week: int, home_score: int | None, away_score: int | None, status: str = "final") -> None:
    home, away = gid.split("_")[3], gid.split("_")[2]
    conn.execute("INSERT INTO games (game_id, season, week, kickoff, home_team, away_team, home_score, away_score,"
                 " status) VALUES (?, 2026, ?, ?, ?, ?, ?, ?, ?)",
                 [gid, week, KICK, home, away, home_score, away_score, status])


def _pred(conn, pid: str, gid: str, week: int, *, side: str = "home", conf: int = 4, market_side: str = "home",
          base: int = 4, home_p: float = 0.68, created: datetime | None = None, trace: str = '["c1"]') -> None:
    conn.execute(
        "INSERT INTO game_predictions (prediction_id, run_id, game_id, season, week, kickoff, pick_side, pick_team,"
        " confidence, market_side, base_confidence, basis, market_home_p, book_home_p, exchange_home_p, model_home_p,"
        " reasoning, trace_call_ids, model_version, created_at) VALUES"
        " (?, 'r1', ?, 2026, ?, ?, ?, 'T', ?, ?, ?, 'books', ?, ?, ?, ?, 'x', ?, 'v', ?)",
        [pid, gid, week, KICK, side, conf, market_side, base, home_p, home_p, home_p - 0.01, 0.5, trace,
         created or KICK - timedelta(hours=1)])


def test_a_copy_of_the_baseline_has_zero_judgement_difference():
    conn = _db()
    _game(conn, "2026_09_AAA_BBB", 9, 24, 10)
    _game(conn, "2026_09_CCC_DDD", 9, 10, 24)
    _pred(conn, "p1", "2026_09_AAA_BBB", 9)
    _pred(conn, "p2", "2026_09_CCC_DDD", 9)
    g = ev.graded(ev.load_predictions(conn, 2026))
    p = ev.paired(g, "agent", "baseline_level")
    assert p["mean"] == 0 and p["ties"] == 2
    # ...but the level is a rounded probability, so it differs from the exact market price.
    q = ev.paired(g, "baseline_level", "market")
    assert q["mean"] != 0


def test_grading_is_recomputed_from_scores_and_ties_are_left_out():
    conn = _db()
    _game(conn, "2026_09_AAA_BBB", 9, 24, 10)   # home wins
    _game(conn, "2026_09_CCC_DDD", 9, 17, 17)   # tie
    _game(conn, "2026_09_EEE_FFF", 9, None, None, status="scheduled")
    for pid, gid in (("p1", "2026_09_AAA_BBB"), ("p2", "2026_09_CCC_DDD"), ("p3", "2026_09_EEE_FFF")):
        _pred(conn, pid, gid, 9, side="away", conf=3, market_side="home", base=4)
    g = ev.graded(ev.load_predictions(conn, 2026))
    assert [r["game_id"] for r in g] == ["2026_09_AAA_BBB"]
    r = g[0]
    assert r["y"] == 0.0 and r["market_y"] == 1.0 and r["flipped"]
    # On a flip the baseline's level is for the OTHER side.
    assert r["p"]["baseline_level"] == pytest.approx(1 - expected_hit_rate(4))
    assert r["p"]["market"] == pytest.approx(1 - 0.68)
    s = ev.hit_summary(g)
    assert s["points"] == -3 and s["flips"] == 1 and s["moves"] == 1


def test_only_the_latest_pre_kickoff_prediction_counts():
    conn = _db()
    _game(conn, "2026_09_AAA_BBB", 9, 24, 10)
    _pred(conn, "early", "2026_09_AAA_BBB", 9, conf=2, created=KICK - timedelta(days=2))
    _pred(conn, "later", "2026_09_AAA_BBB", 9, conf=6, created=KICK - timedelta(hours=2))
    _pred(conn, "after", "2026_09_AAA_BBB", 9, conf=9, created=KICK + timedelta(hours=1))
    rows = ev.load_predictions(conn, 2026)
    assert [r["prediction_id"] for r in rows] == ["later"]


def test_calibration_flags_a_level_whose_interval_misses_the_implied_rate():
    g = [{"confidence": 9, "y": 0.0} for _ in range(12)]
    c = ev.calibration(g)
    assert c[0]["level"] == 9 and not c[0]["inside"] and c[0]["z"] < -3


def test_games_needed_matches_the_textbook_formula():
    # n = ((1.96 + 0.84) * sd / d)^2 -> sd 0.01, d 0.002 gives 196.2 -> 197
    assert ev.games_needed(0.01, 0.002) == 197
    assert ev.games_needed(0.0, 0.002) is None


def test_move_bound_is_zero_without_moves_and_brackets_the_realised_change():
    copy = [{"p": {"agent": 0.675, "baseline_level": 0.675}, "y": 1.0}]
    assert ev.move_bound(copy)["best_case_mean"] == 0.0
    moved = [{"p": {"agent": 0.625, "baseline_level": 0.675}, "y": 1.0},
             {"p": {"agent": 0.675, "baseline_level": 0.675}, "y": 0.0}]
    b = ev.move_bound(moved)
    assert b["moved"] == 1
    assert b["best_case_mean"] <= b["realised_mean"] <= b["worst_case_mean"]


def test_audit_finds_late_duplicate_uncovered_mismatched_and_untraceable():
    conn = _db()
    _game(conn, "2026_09_AAA_BBB", 9, 24, 10)
    _game(conn, "2026_09_CCC_DDD", 9, 24, 10)
    _game(conn, "2026_09_EEE_FFF", 9, 24, 10)   # never picked
    _pred(conn, "p1", "2026_09_AAA_BBB", 9, created=KICK - timedelta(hours=3))
    _pred(conn, "p2", "2026_09_AAA_BBB", 9, created=KICK - timedelta(hours=2))  # duplicate
    _pred(conn, "p3", "2026_09_CCC_DDD", 9, created=KICK + timedelta(minutes=5), trace="[]")  # late, untraceable
    conn.execute("INSERT INTO game_prediction_outcomes VALUES ('p2', 'home', FALSE, TRUE, -4, 24, 10, 0.1, 0.1,"
                 " NULL, NULL, NULL, ?)", [KICK])  # wrong: the home pick won
    a = ev.audit(conn, 2026)
    assert a["late_predictions"] == ["2026_09_CCC_DDD"]
    assert a["duplicate_pre_kickoff"] == ["2026_09_AAA_BBB"]
    assert set(a["uncovered_games"]) == {"2026_09_CCC_DDD", "2026_09_EEE_FFF"}
    assert len(a["grade_mismatches"]) == 1 and "points: stored -4, recomputed 4" in a["grade_mismatches"][0]
    assert "2026_09_CCC_DDD" in a["untraceable"]
    assert a["runs_missing_from_log"] == ["r1"]


def _graded_ok(conn, pid: str) -> None:
    """Store the grade prediction_grading would store, by recomputing it the same way."""
    r = next(x for x in ev.load_predictions(conn, 2026) if x["prediction_id"] == pid)
    g = ev.expected_grade(r)
    conn.execute("INSERT INTO game_prediction_outcomes VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                 [pid, g["actual"], g["correct"], g["market_correct"], g["points"], r["home_score"], r["away_score"],
                  g["brier_agent"], g["brier_market"], g["brier_book"], g["brier_exchange"], g["brier_model"], KICK])


def test_audit_catches_a_corrupted_brier_score_even_when_correctness_is_right():
    conn = _db()
    _game(conn, "2026_09_AAA_BBB", 9, 24, 10)
    _pred(conn, "p1", "2026_09_AAA_BBB", 9)
    _graded_ok(conn, "p1")
    assert ev.audit(conn, 2026)["grade_mismatches"] == []
    conn.execute("UPDATE game_prediction_outcomes SET brier_exchange = 0 WHERE prediction_id = 'p1'")
    bad = ev.audit(conn, 2026)["grade_mismatches"]
    assert len(bad) == 1 and "brier_exchange" in bad[0]


def test_a_trace_must_be_a_successful_predict_slate_call_of_the_same_run_naming_the_game():
    conn = _db()
    _game(conn, "2026_09_AAA_BBB", 9, 24, 10)
    conn.execute("INSERT INTO agent_runs (run_id, started_at, question, status) VALUES ('r1', ?, 'q', 'ok'),"
                 " ('r2', ?, 'q', 'ok')", [KICK, KICK])
    for cid, run, tool, err in (("c-own", "r1", "mcp__model__predict_slate", None),
                                ("c-other-run", "r2", "mcp__model__predict_slate", None),
                                ("c-failed", "r1", "mcp__model__predict_slate", "boom"),
                                ("c-wrong-tool", "r1", "mcp__odds__get_current_odds", None)):
        conn.execute("INSERT INTO tool_calls (call_id, run_id, tool, args, result, error, called_at, agent)"
                     " VALUES (?, ?, ?, '{}', '{\"game_id\": \"2026_09_AAA_BBB\"}', ?, ?, 'orchestrator')",
                     [cid, run, tool, err, KICK])
    for pid, trace in (("ok", '["c-own"]'), ("x1", '["c-other-run"]'), ("x2", '["c-failed"]'),
                       ("x3", '["c-wrong-tool"]')):
        _pred(conn, pid, "2026_09_AAA_BBB", 9, trace=trace)
    untraceable = ev.audit(conn, 2026)["untraceable"]
    assert untraceable.count("2026_09_AAA_BBB") == 3   # every pick but the one citing its own run's call


def test_moves_are_paired_with_their_backing_and_scored_against_the_baseline_level():
    conn = _db()
    for gid, home, away in (("2026_11_AAA_BBB", 24, 10), ("2026_11_CCC_DDD", 10, 24), ("2026_11_EEE_FFF", 24, 10),
                            ("2026_11_GGG_HHH", 24, 10)):
        _game(conn, gid, 11, home, away)
    _pred(conn, "p1", "2026_11_AAA_BBB", 11, conf=4, base=5)   # cut on a pick that won: hurt
    _pred(conn, "p2", "2026_11_CCC_DDD", 11, conf=5, base=6)   # cut on a pick that lost: helped
    _pred(conn, "p3", "2026_11_EEE_FFF", 11, conf=5, base=5)   # no move: not counted
    _pred(conn, "p4", "2026_11_GGG_HHH", 11, conf=6, base=5)   # raise with no game_analysis row: untagged
    for aid, pid, gid, backing in (("a1", "p1", "2026_11_AAA_BBB", "verdict"), ("a2", "p2", "2026_11_CCC_DDD", "none"),
                                   ("a3", "p3", "2026_11_EEE_FFF", "none")):
        conn.execute("INSERT INTO game_analysis (analysis_id, prediction_id, run_id, game_id, season, week, created_at,"
                     " move_backing) VALUES (?, ?, 'r1', ?, 2026, 11, ?, ?)", [aid, pid, gid, KICK, backing])
    m = ev.moves(conn, 2026, [11])
    by_game = {r["game_id"]: r for r in m["rows"]}
    assert sorted(by_game) == ["2026_11_AAA_BBB", "2026_11_CCC_DDD", "2026_11_GGG_HHH"]
    assert by_game["2026_11_AAA_BBB"]["group"] == "backed" and not by_game["2026_11_AAA_BBB"]["helped"]
    assert by_game["2026_11_CCC_DDD"]["group"] == "unbacked" and by_game["2026_11_CCC_DDD"]["helped"]
    assert by_game["2026_11_GGG_HHH"]["group"] == "untagged" and by_game["2026_11_GGG_HHH"]["helped"]
    assert m["groups"]["backed"]["n"] == 1 and m["groups"]["unbacked"]["helped"] == 1
    want = (expected_hit_rate(4) - 1) ** 2 - (expected_hit_rate(5) - 1) ** 2
    assert by_game["2026_11_AAA_BBB"]["brier_change"] == pytest.approx(want)
    assert ev.backing_group("verdict+objection+lesson") == "backed" and ev.backing_group("unbacked") == "unbacked"
    assert m["needed_for_065"] == ev.moves_needed(0.65) == 85
