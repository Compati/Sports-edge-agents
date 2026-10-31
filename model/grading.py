"""Grading job: fill `pick_outcomes` for picks whose game is final.

Result: win / loss / push at the pick's line, flat 1-unit stake.
CLV: mean no-vig closing probability of the pick's side (across books quoting both sides) minus the
implied probability at pick time. It is left empty for spread/total picks when the closing line
differs from the pick's line, because the probabilities are then not comparable.

Run:  python -m model.grading [--db var/sea.duckdb]
"""
from __future__ import annotations

import argparse
import statistics
from datetime import UTC, datetime

from contracts.odds import american_to_decimal, american_to_implied, devig_two_way
from data.db import connect, init_schema

OPPOSITE = {"home": "away", "away": "home", "over": "under", "under": "over"}


def grade_result(market: str, side: str, line: float | None, home: int, away: int) -> str:
    """'win' / 'loss' / 'push' for a bet at `line` given the final score."""
    if market == "moneyline":
        if home == away:
            return "push"
        return "win" if (home > away) == (side == "home") else "loss"
    if market == "spread":
        margin = (home - away) if side == "home" else (away - home)
        diff = margin + line
    else:  # total
        diff = (home + away) - line if side == "over" else line - (home + away)
    return "win" if diff > 0 else "loss" if diff < 0 else "push"


def profit_units(result: str, price: int) -> float:
    return {"win": american_to_decimal(price) - 1, "loss": -1.0}.get(result, 0.0)


def closing_view(conn, game_id: str, market: str, side: str) -> tuple[float | None, float | None, float | None]:
    """(closing line, closing price, no-vig closing prob) for the pick's side, across books."""
    rows = conn.execute(
        "SELECT book, side, line, price_american FROM odds"
        " WHERE game_id = ? AND market = ? AND is_closing", [game_id, market]
    ).fetchall()
    by_book: dict[str, dict[str, tuple]] = {}
    for book, s, line, price in rows:
        by_book.setdefault(book, {})[s] = (line, price)
    lines, prices, fairs = [], [], []
    for quotes in by_book.values():
        if side in quotes:
            lines.append(quotes[side][0])
            prices.append(quotes[side][1])
        if side in quotes and OPPOSITE[side] in quotes:
            fair_side, _, _ = devig_two_way(quotes[side][1], quotes[OPPOSITE[side]][1])
            fairs.append(fair_side)
    lines = [x for x in lines if x is not None]
    return (
        statistics.median(lines) if lines else None,
        max(prices) if prices else None,
        statistics.mean(fairs) if fairs else None,
    )


def grade_all(db_path: str | None = None) -> int:
    """Grade every ungraded pick whose game is final. Returns the number graded."""
    conn = connect(db_path)
    try:
        init_schema(conn)
        todo = conn.execute(
            "SELECT p.pick_id, p.game_id, p.market, p.side, p.line, p.price_american,"
            " g.home_score, g.away_score FROM picks p JOIN games g USING (game_id)"
            " WHERE g.status = 'final' AND g.home_score IS NOT NULL"
            " AND p.pick_id NOT IN (SELECT pick_id FROM pick_outcomes)"
        ).fetchall()
        now = datetime.now(UTC).replace(tzinfo=None)
        for pick_id, game_id, market, side, line, price, hs, as_ in todo:
            result = grade_result(market, side, line, hs, as_)
            c_line, c_price, c_fair = closing_view(conn, game_id, market, side)
            comparable = market == "moneyline" or (c_line is not None and c_line == line)
            clv = c_fair - american_to_implied(price) if comparable and c_fair is not None else None
            conn.execute(
                "INSERT INTO pick_outcomes (pick_id, result, closing_line, closing_price_american,"
                " clv, profit_units, graded_at) VALUES (?,?,?,?,?,?,?)",
                [pick_id, result, c_line, c_price, clv, profit_units(result, price), now],
            )
        return len(todo)
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    n = grade_all(ap.parse_args().db)
    print(f"graded {n} picks")


if __name__ == "__main__":
    main()
