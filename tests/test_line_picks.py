from datetime import datetime, timedelta

from agents.line_picker import (
    DraftLine,
    DraftLines,
    build_board,
    build_line_picks,
    store_line_picks,
)
from data.collect import export_all, import_all
from data.db import connect, init_schema
from model import line_grading

KICKOFF = datetime(2099, 12, 13, 18, 0)
NOW = KICKOFF - timedelta(hours=3)


def _db(path):
    conn = connect(path)
    init_schema(conn)
    conn.execute(
        "INSERT INTO games (game_id, season, week, home_team, away_team, kickoff) VALUES"
        " ('g1', 2099, 14, 'BUF', 'MIA', ?)", [KICKOFF])
    quotes = [("a", "spread", "home", -3.0, -110), ("a", "spread", "away", 3.0, -110),
              ("b", "spread", "home", -3.5, -105), ("b", "spread", "away", 3.5, -115),
              ("a", "total", "over", 44.5, -110), ("a", "total", "under", 44.5, -110)]
    for i, (book, market, side, line, price) in enumerate(quotes):
        conn.execute(
            "INSERT INTO odds VALUES (?, 'g1', ?, ?, ?, ?, ?, ?, FALSE, 'odds_api', FALSE)",
            [f"q{i}", book, market, side, line, price, NOW - timedelta(hours=1)])
    conn.close()
    return path


def test_board_takes_a_quoted_line_and_closes_at_kickoff(tmp_path):
    db = _db(str(tmp_path / "a.duckdb"))
    [row] = build_board(db, 2099, 14, now=NOW)
    assert row["spread"]["line"] == -3.5 and row["spread"]["prices"] == {"home": -105, "away": -115}
    assert row["total"]["line"] == 44.5
    assert build_board(db, 2099, 14, now=KICKOFF) == []
    assert build_board(db, 2099, 14, now=KICKOFF + timedelta(days=-30)) == []  # no quotes yet


def test_picks_copy_board_numbers_and_skipped_games_get_the_baseline(tmp_path):
    board = build_board(_db(str(tmp_path / "a.duckdb")), 2099, 14, now=NOW)
    draft = DraftLines(games=[DraftLine(game_id="g1", spread_side="away", spread_lean=2, total_side="over",
                                        total_lean=1, reasoning="r")])
    spread, total = build_line_picks(draft, board)
    assert (spread["line"], spread["price_american"], spread["lean"]) == (3.5, -115, 2)
    assert (total["side"], total["line"]) == ("over", 44.5)
    spread, total = build_line_picks(DraftLines(), board)
    assert (spread["side"], total["side"], spread["lean"], spread["source"]) == ("away", "under", 0, "baseline")


def test_store_grade_and_round_trip(tmp_path):
    db = _db(str(tmp_path / "a.duckdb"))
    board = build_board(db, 2099, 14, now=NOW)
    assert store_line_picks(build_line_picks(DraftLines(), board), "run1", 2099, 14, db) == 2
    assert build_board(db, 2099, 14, now=NOW) == []  # never picked twice
    conn = connect(db)
    conn.execute("UPDATE games SET status = 'final', home_score = 21, away_score = 20")
    conn.execute("INSERT INTO odds VALUES ('c1', 'g1', 'nflverse', 'spread', 'away', 2.5, -110, ?, TRUE,"
                 " 'nflverse', FALSE)", [KICKOFF])
    conn.close()
    assert line_grading.grade_all(db) == 2 and line_grading.grade_all(db) == 0
    rows = {r[0]: r for r in line_grading.record(db)}
    assert rows["spread"][3] == 1 and rows["spread"][7] == 1.0  # took +3.5, closed +2.5, covered
    assert rows["total"][3] == 1  # 41 points, under 44.5

    src = connect(db)
    assert export_all(src, tmp_path / "out")["line_picks.csv"] == 2
    src.close()
    dst = connect(str(tmp_path / "b.duckdb"))
    init_schema(dst)
    assert import_all(dst, tmp_path / "out")["line_picks.csv"] == 2
    dst.close()


def test_closing_line_value_signs():
    assert line_grading.clv_points("total", "over", 44.5, 46.0) == 1.5
    assert line_grading.clv_points("total", "under", 44.5, 46.0) == -1.5
    assert line_grading.clv_points("spread", "home", -3.0, -4.5) == 1.5
