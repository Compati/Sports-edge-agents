import pytest

from data.db import connect, init_schema
from model.grading import grade_all, grade_result, profit_units


@pytest.mark.parametrize(
    ("market", "side", "line", "home", "away", "expected"),
    [
        ("moneyline", "home", None, 24, 20, "win"),
        ("moneyline", "away", None, 24, 20, "loss"),
        ("moneyline", "home", None, 20, 20, "push"),
        ("spread", "home", 3.5, 20, 23, "win"),    # home +3.5 loses by 3: covers
        ("spread", "home", -3.0, 23, 20, "push"),
        ("spread", "away", 7.0, 30, 20, "loss"),   # away +7 loses by 10: no cover
        ("total", "over", 44.5, 24, 21, "win"),    # 45 > 44.5
        ("total", "under", 44.5, 24, 21, "loss"),
        ("total", "under", 45.0, 24, 21, "push"),
    ],
)
def test_grade_result(market, side, line, home, away, expected):
    assert grade_result(market, side, line, home, away) == expected


def test_profit_units():
    assert profit_units("win", 150) == pytest.approx(1.5)
    assert profit_units("loss", -110) == -1.0
    assert profit_units("push", -110) == 0.0


def _db(tmp_path, status="final"):
    path = str(tmp_path / "g.duckdb")
    conn = connect(path)
    init_schema(conn)
    conn.execute(
        "INSERT INTO games (game_id, season, week, home_team, away_team, home_score, away_score,"
        " status) VALUES ('G1', 2023, 1, 'A', 'B', 17, 20, ?)", [status])
    for i, (book, side, price) in enumerate(
        [("x", "home", 150), ("x", "away", -170), ("y", "home", 140), ("y", "away", -160)]
    ):
        conn.execute(
            "INSERT INTO odds VALUES (?, 'G1', ?, 'moneyline', ?, NULL, ?, '2023-09-01', TRUE,"
            " 'synthetic', TRUE)", [f"o{i}", book, side, price])
    conn.execute(
        "INSERT INTO picks (pick_id, run_id, game_id, market, side, line, price_american, model_p, fair_p, edge, ev, threshold, reasoning, context_doc_ids, trace_call_ids, model_version, created_at, is_synthetic) VALUES ('P1','R','G1','moneyline','away',NULL,-150,0.65,0.58,0.07,0.08,"
        "0.03,'r','[]','[\"c\"]','elo_v1','2023-09-01',TRUE)")
    conn.close()
    return path


def test_grade_all_writes_outcome_once(tmp_path):
    path = _db(tmp_path)
    assert grade_all(path) == 1
    assert grade_all(path) == 0
    row = connect(path).execute(
        "SELECT result, profit_units, clv, closing_price_american FROM pick_outcomes").fetchone()
    assert row[0] == "win" and row[1] == pytest.approx(100 / 150)
    assert row[2] > 0 and row[3] == -160  # closing fair away prob ~0.62 vs implied 0.60


def test_report_breaks_out_picks_by_tier(tmp_path):
    from model.slate_report import evaluate, format_report

    path = _db(tmp_path)
    conn = connect(path)
    conn.execute("UPDATE picks SET tier = 'lean' WHERE pick_id = 'P1'")
    conn.close()
    grade_all(path)
    conn = connect(path, read_only=True)
    rep = evaluate(conn)
    conn.close()
    assert set(rep["picks_by_tier"]) == {"lean"}
    assert rep["picks_by_tier"]["lean"]["n"] == 1 and rep["picks_by_tier"]["lean"]["wins"] == 1
    assert "lean" in format_report(rep) and "strong" not in format_report(rep).split("Picks graded")[1]


def test_unfinished_games_not_graded(tmp_path):
    assert grade_all(_db(tmp_path, status="scheduled")) == 0
