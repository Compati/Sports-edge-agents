"""Grade paper spread and total picks once the game is final, and report the record.

clv_points: how many points better the line taken was than the closing line (positive = the market moved
toward the pick). It says something sooner than wins and losses do.

Run:  python -m model.line_grading --db var/nfl.duckdb
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime

from data.db import connect, init_schema
from model.grading import closing_view, grade_result, profit_units


def clv_points(market: str, side: str, line: float, closing: float | None) -> float | None:
    if closing is None:
        return None
    if market == "total" and side == "over":
        return closing - line
    return line - closing  # a spread handicap or an under: a higher number is better


def grade_all(db_path: str | None = None) -> int:
    conn = connect(db_path)
    try:
        init_schema(conn)
        todo = conn.execute(
            "SELECT p.line_pick_id, p.game_id, p.market, p.side, p.line, p.price_american, g.home_score,"
            " g.away_score FROM line_picks p JOIN games g USING (game_id)"
            " WHERE g.status = 'final' AND g.home_score IS NOT NULL"
            " AND p.line_pick_id NOT IN (SELECT line_pick_id FROM line_pick_outcomes)").fetchall()
        now = datetime.now(UTC).replace(tzinfo=None)
        for pick_id, game_id, market, side, line, price, home, away in todo:
            result = grade_result(market, side, line, home, away)
            closing = closing_view(conn, game_id, market, side)[0]
            conn.execute(
                "INSERT INTO line_pick_outcomes (line_pick_id, result, closing_line, clv_points, profit_units,"
                " graded_at) VALUES (?,?,?,?,?,?)",
                [pick_id, result, closing, clv_points(market, side, line, closing), profit_units(result, price), now])
        return len(todo)
    finally:
        conn.close()


def record(db_path: str | None = None) -> list[tuple]:
    """(market, lean, picks, wins, losses, pushes, units, mean clv_points)."""
    conn = connect(db_path)
    try:
        init_schema(conn)
        return conn.execute(
            "SELECT p.market, p.lean, count(*), count(*) FILTER (o.result = 'win'),"
            " count(*) FILTER (o.result = 'loss'), count(*) FILTER (o.result = 'push'),"
            " round(sum(o.profit_units), 2), round(avg(o.clv_points), 2)"
            " FROM line_picks p JOIN line_pick_outcomes o USING (line_pick_id)"
            " WHERE NOT p.is_synthetic GROUP BY 1, 2 ORDER BY 1, 2").fetchall()
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    db = ap.parse_args().db
    print(f"graded {grade_all(db)} line picks")
    print("market  lean  picks  W  L  P  units  clv_points")
    for row in record(db):
        print("  ".join(str(v) for v in row))


if __name__ == "__main__":
    main()
