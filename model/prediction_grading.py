"""Grade game predictions once the game is final: was the pick right, and how good was the confidence?

Only predictions made before kickoff are graded (a later one could have seen the result). A tie is
recorded (actual = 'tie', correct = NULL, result scored as 0.5, 0 points) and left out of hit rates.

Per prediction:
  correct / market_correct  the agent's pick and the market baseline's pick
  points                    +confidence if right, -confidence if wrong: a confident miss costs the most
  brier_agent               the agent's confidence read as a probability (expected_hit_rate) against the result
  brier_market/_book/_exchange/_model   each source's home probability against the same result

Run:  python -m model.prediction_grading [--db var/nfl.duckdb]
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime

from contracts.confidence import expected_hit_rate
from data.db import connect, init_schema


def home_result(home: int, away: int) -> tuple[str, float]:
    """(actual winner, 1 / 0 / 0.5 for the home team)."""
    if home == away:
        return "tie", 0.5
    return ("home", 1.0) if home > away else ("away", 0.0)


def brier(p: float | None, y: float) -> float | None:
    return None if p is None else (p - y) ** 2


def grade_row(
    pick_side: str, confidence: int, market_side: str, market_home_p: float, book_p: float | None,
    exchange_p: float | None, model_p: float | None, home: int, away: int,
) -> dict:
    actual, y_home = home_result(home, away)
    y_pick = y_home if pick_side == "home" else 1 - y_home
    tie = actual == "tie"
    return {
        "actual": actual,
        "correct": None if tie else actual == pick_side,
        "market_correct": None if tie else actual == market_side,
        "points": 0 if tie else (confidence if actual == pick_side else -confidence),
        "brier_agent": (expected_hit_rate(confidence) - y_pick) ** 2,
        "brier_market": brier(market_home_p, y_home),
        "brier_book": brier(book_p, y_home),
        "brier_exchange": brier(exchange_p, y_home),
        "brier_model": brier(model_p, y_home),
    }


def grade_connection(conn) -> int:
    """Grade every ungraded, pre-kickoff prediction whose game is final. Returns the number graded."""
    todo = conn.execute(
        "SELECT p.prediction_id, p.pick_side, p.confidence, p.market_side, p.market_home_p,"
        " p.book_home_p, p.exchange_home_p, p.model_home_p, g.home_score, g.away_score"
        " FROM game_predictions p JOIN games g USING (game_id)"
        " WHERE g.status = 'final' AND g.home_score IS NOT NULL"
        " AND (p.kickoff IS NULL OR p.created_at < p.kickoff)"
        " AND p.prediction_id NOT IN (SELECT prediction_id FROM game_prediction_outcomes)").fetchall()
    now = datetime.now(UTC).replace(tzinfo=None)
    for pid, *args in todo:
        g = grade_row(*args)
        conn.execute(
            "INSERT INTO game_prediction_outcomes (prediction_id, actual, correct, market_correct,"
            " points, home_score, away_score, brier_agent, brier_market, brier_book, brier_exchange,"
            " brier_model, graded_at) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?)",
            [pid, g["actual"], g["correct"], g["market_correct"], g["points"], args[-2], args[-1],
             g["brier_agent"], g["brier_market"], g["brier_book"], g["brier_exchange"],
             g["brier_model"], now])
    return len(todo)


def grade_all(db_path: str | None = None) -> int:
    """Grade the database at `db_path` (or $DB_PATH). Returns the number graded."""
    conn = connect(db_path)
    try:
        init_schema(conn)
        return grade_connection(conn)
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    print(f"graded {grade_all(ap.parse_args().db)} predictions")


if __name__ == "__main__":
    main()
