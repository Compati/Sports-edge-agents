"""Weekly picks with confidence: baseline, builder, grading, memory and lessons."""
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from agents.decision_log import DecisionLog
from agents.predictions import (
    BASELINE_NOTE,
    DraftPrediction,
    DraftSlate,
    build_predictions,
    store_predictions,
)
from contracts import confidence
from contracts.tools import (
    GetPastPicksRequest,
    GetTrackRecordRequest,
    PredictSlateRequest,
    RecallLessonsRequest,
)
from contracts.verdict import ContextVerdict, KeyPlayer
from data.db import connect, init_schema
from mcp_servers import memory as memory_srv
from mcp_servers import model as model_srv
from mcp_servers.common import Database
from model import consensus, memory, prediction_grading

NOW = datetime(2026, 11, 3, 12, 0)
KICK = datetime(2026, 11, 8, 18, 0)


def _db():
    conn = connect(":memory:")
    init_schema(conn)
    for gid, home, away, week in (("g1", "MIN", "BUF", 9), ("g2", "ATL", "CIN", 9), ("g3", "DEN", "LV", 10)):
        conn.execute(
            "INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
            " is_synthetic) VALUES (?, 2026, ?, 'REG', ?, ?, ?, 'scheduled', FALSE)",
            [gid, week, home, away, KICK])
    return conn


def _book(conn, gid, book, home, away):
    for side, price in (("home", home), ("away", away)):
        conn.execute("INSERT INTO odds VALUES (?, ?, ?, 'moneyline', ?, NULL, ?, ?, FALSE, 'odds_api', FALSE)",
                     [f"{gid}:{book}:{side}", gid, book, side, price, NOW])


def _quote(conn, gid, venue, side, bid, ask, volume=50000.0, liquidity=None, at=NOW):
    conn.execute(
        "INSERT INTO exchange_quotes VALUES (?,?,?,?,?,?,?,?,?,?,?,FALSE)",
        [f"{gid}:{venue}:{side}:{at:%H%M%S}", gid, venue, side, bid, ask, None, volume, liquidity, "ref", at])


# ---------------------------------------------------------------- confidence scale


def test_probability_level_bands_and_bounds():
    assert [confidence.probability_level(p) for p in (0.50, 0.549, 0.55, 0.70, 0.949, 0.95, 0.999)] == [
        1, 1, 2, 5, 9, 10, 10]
    assert confidence.expected_hit_rate(1) == pytest.approx(0.525)
    assert confidence.expected_hit_rate(10) == pytest.approx(0.975)


def test_thin_evidence_caps_the_level():
    assert confidence.base_confidence(0.90, "model", 0, 0) == confidence.CAP_MODEL_ONLY
    assert confidence.base_confidence(0.90, "books", 1, 1) == confidence.CAP_THIN
    assert confidence.base_confidence(0.90, "books", 4, 2) == 9


# ---------------------------------------------------------------- consensus


def test_exchange_view_rules():
    conn = _db()
    _quote(conn, "g1", "kalshi", "home", 0.36, 0.37)
    _quote(conn, "g1", "kalshi", "away", 0.63, 0.64)
    _quote(conn, "g1", "polymarket", "home", 0.05, 0.60, liquidity=90000.0)  # empty-ish book: wide spread
    _quote(conn, "g1", "polymarket", "away", 0.40, 0.95, liquidity=90000.0)
    v = consensus.venue_views(conn, ["g1"])["g1"]
    assert v["kalshi"].usable and v["kalshi"].home_p == pytest.approx(0.365 / (0.365 + 0.635))
    assert v["kalshi"].home_bid == 0.36 and v["kalshi"].away_ask == 0.64
    assert not v["polymarket"].usable and "spread" in v["polymarket"].note
    assert consensus.exchange_mean(v) == (pytest.approx(v["kalshi"].home_p), 1)
    _quote(conn, "g2", "kalshi", "home", 0.40, 0.41, volume=10.0)
    _quote(conn, "g2", "kalshi", "away", 0.59, 0.60, volume=10.0)
    assert "volume" in consensus.venue_views(conn, ["g2"])["g2"]["kalshi"].note


def test_baseline_never_mixes_exchanges_into_the_books():
    assert consensus.baseline(0.60, 0.70, 0.5) == (0.60, "books")
    assert consensus.baseline(None, 0.70, 0.5) == (0.70, "exchange")
    assert consensus.baseline(None, None, 0.55) == (0.55, "model")
    assert consensus.baseline(None, None, None) == (None, "none")
    assert consensus.disagree(0.60, 0.66) and consensus.disagree(0.52, 0.48) and not consensus.disagree(0.60, 0.62)


# ---------------------------------------------------------------- tools


def _market(conn):
    _book(conn, "g1", "dk", -150, 130)
    _book(conn, "g1", "fd", -145, 125)
    _quote(conn, "g1", "kalshi", "home", 0.66, 0.67)  # the exchange is more bullish than the books
    _quote(conn, "g1", "kalshi", "away", 0.33, 0.34)
    return Database(conn=conn)


def test_predict_slate_baseline_is_the_books_with_exchanges_beside_it():
    db = _market(_db())
    res = model_srv.predict_slate(db, PredictSlateRequest(season=2026, week=9, model_version="elo_v1"))
    assert [r.game_id for r in res.rows] == ["g1", "g2"] and res.skipped == []
    g1, g2 = res.rows
    assert g1.market_team == "MIN" and g1.basis == "books" and g1.n_books == 2
    assert g1.market_p == g1.book_p  # exchanges are NOT blended in
    assert g1.exchange_p > g1.market_p and g1.kalshi_p == pytest.approx(0.665, abs=1e-3)
    assert g1.polymarket_p is None
    assert g1.base_confidence == confidence.base_confidence(g1.market_p, "books", 2, 1)
    assert g2.basis == "model" and "no_market" in g2.flags and g2.base_confidence <= confidence.CAP_MODEL_ONLY


def test_exchange_tools_report_each_venue_and_flag_disagreement():
    from contracts.tools import ExchangeMarketRequest, GetExchangeProbsRequest
    from mcp_servers import exchanges as ex

    conn = _db()
    _book(conn, "g1", "dk", 100, -120)  # books lean away (~52%)
    _quote(conn, "g1", "kalshi", "home", 0.60, 0.61)  # exchange leans home hard
    _quote(conn, "g1", "kalshi", "away", 0.39, 0.40)
    _quote(conn, "g1", "polymarket", "home", 0.05, 0.60, liquidity=1e6)
    _quote(conn, "g1", "polymarket", "away", 0.40, 0.95, liquidity=1e6)
    db = Database(conn=conn)
    k = ex.venue_market(db, "kalshi", ExchangeMarketRequest(season=2026, week=9))
    q = {g.game_id: g.quote for g in k.games}
    assert q["g1"].usable and q["g1"].home_p == pytest.approx(0.605) and q["g1"].away_p == pytest.approx(0.395)
    assert q["g2"] is None  # Kalshi lists no market for g2
    p = ex.venue_market(db, "polymarket", ExchangeMarketRequest(game_id="g1"))
    assert p.games[0].quote.usable is False and "spread" in p.games[0].quote.note
    g = ex.compare_to_books(db, GetExchangeProbsRequest(game_id="g1")).games[0]
    assert "exchange_disagrees" in g.flags and g.gap > 0.05 and g.exchange_home_p == pytest.approx(0.605)
    with pytest.raises(ValueError):
        ex.venue_market(db, "kalshi", ExchangeMarketRequest())


# ---------------------------------------------------------------- build and store picks


def _run(tmp_path, rows):
    """A real on-disk log holding a predict_slate result for season 2026 week 9, plus a context doc."""
    db = str(tmp_path / "p.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q")
    result = {"season": 2026, "week": 9, "model_version": "logreg_v3", "n_games": len(rows), "rows": rows}
    log.tool_started("c1", "mcp__model__predict_slate", {})
    log.tool_finished(run_id, "c1", [{"type": "text", "text": json.dumps(result)}])
    log.tool_started("c2", "mcp__context__get_game_context", {})
    doc = {"doc_id": "inj-1", "body": "MIN injury report: starting quarterback Smith is out for Sunday."}
    log.tool_finished(run_id, "c2", [{"type": "text", "text": json.dumps({"docs": [doc]})}])
    return db, run_id


def _row(gid="g1", side="home", base=5, cap=10, p=0.70, **kw):
    row = dict(game_id=gid, home_team="MIN", away_team="BUF", kickoff="2026-11-08T18:00:00Z",
               market_side=side, market_team="MIN" if side == "home" else "BUF", market_p=p, basis="books",
               book_p=0.69, n_books=4, exchange_p=0.71, kalshi_p=0.71, polymarket_p=None, model_p=0.60,
               flags=["thin_market"], base_confidence=base, confidence_cap=cap)
    row.update(kw)
    return row


def test_every_game_gets_a_pick_and_numbers_come_from_the_tool(tmp_path):
    db, run_id = _run(tmp_path, [_row("g1"), _row("g2", base=3)])
    draft = DraftSlate(summary="s", predictions=[DraftPrediction(
        game_id="g1", pick_side="home", confidence=4, factors=["kalshi 71% vs books 69%", "QB doubtful (inj-1)"],
        reasoning="Market 70%; QB doubtful.", context_doc_ids=["inj-1", "made-up"])])
    preds, notes = build_predictions(draft, run_id, db, 2026, 9)
    by = {p.game_id: p for p in preds}
    assert set(by) == {"g1", "g2"}  # g2 had no note from the agent: still picked
    g1, g2 = by["g1"], by["g2"]
    assert (g1.confidence, g1.base_confidence, g1.pick_side, g1.flipped) == (4, 5, "home", False)
    assert g1.market_home_p == 0.70 and g1.kalshi_home_p == 0.71 and g1.trace_call_ids == ["c1"]
    assert g1.context_doc_ids == ["inj-1"] and any("no tool returned" in n for n in notes)
    assert g2.source == "baseline" and g2.reasoning == BASELINE_NOTE and g2.confidence == g2.base_confidence == 3
    assert len(store_predictions(preds, db)) == 2
    assert connect(db).execute("SELECT count(*) FROM game_predictions").fetchone()[0] == 2


def test_picking_against_the_market_needs_factors_and_probabilities_are_home_oriented(tmp_path):
    db, run_id = _run(tmp_path, [_row("g1", side="away", base=6, p=0.75, book_p=0.74, exchange_p=0.78,
                                      kalshi_p=0.78, model_p=0.55)])
    verdict = ContextVerdict(  # a verdict the documents back: the favourite's QB is out and a flip is plausible
        away_impact="major", favours="home", confidence_delta=-3, flip_plausible=True, doc_ids=["inj-1"],
        key_players=[KeyPlayer(name="Smith", team="BUF", position="QB", status="out", doc_id="inj-1")])
    flip = DraftPrediction(game_id="g1", pick_side="home", confidence=2, reasoning="r",
                           factors=["favourite's QB out (inj-1)"], context_verdict=verdict)
    preds, _ = build_predictions(DraftSlate(summary="s", predictions=[flip]), run_id, db, 2026, 9)
    p = preds[0]
    assert p.flipped and p.pick_team == "MIN" and p.market_side == "away"
    assert p.market_home_p == pytest.approx(0.25) and p.exchange_home_p == pytest.approx(0.22)
    assert p.model_home_p == pytest.approx(0.45)
    bare = flip.model_copy(update={"factors": []})
    preds, notes = build_predictions(DraftSlate(summary="s", predictions=[bare]), run_id, db, 2026, 9)
    assert not preds[0].flipped and preds[0].confidence == 6 and any("without stating factors" in n for n in notes)


def test_confidence_is_limited_to_what_the_evidence_allows_and_bad_input_is_ignored(tmp_path):
    db, run_id = _run(tmp_path, [_row("g1", base=2, cap=2), _row("g2", base=5)])
    draft = DraftSlate(summary="s", predictions=[
        DraftPrediction(game_id="g1", pick_side="home", confidence=8, factors=["sure"], reasoning="r"),
        DraftPrediction(game_id="zz", pick_side="home", confidence=3, reasoning="r"),
        DraftPrediction(game_id="g2", pick_side="home", confidence=5, reasoning="r")])  # == base: no factors needed
    preds, notes = build_predictions(draft, run_id, db, 2026, 9)
    by = {p.game_id: p for p in preds}
    assert by["g1"].confidence == 2 and any("limited to 2" in n for n in notes)
    assert by["g2"].confidence == 5 and by["g2"].source == "agent" and any("zz" in n for n in notes)
    with pytest.raises(ValueError):
        DraftPrediction(game_id="g1", pick_side="home", confidence=11, reasoning="r")
    assert build_predictions(draft, run_id, db, 2026, 12)[0] == []  # no predict_slate result for that week


# ---------------------------------------------------------------- grading


def test_grade_row_points_and_briers():
    right = prediction_grading.grade_row("home", 8, "home", 0.8, 0.78, 0.82, 0.7, 24, 17)
    assert right["correct"] and right["market_correct"] and right["points"] == 8
    assert right["brier_agent"] == pytest.approx((confidence.expected_hit_rate(8) - 1) ** 2)
    assert right["brier_market"] == pytest.approx(0.04) and right["brier_exchange"] == pytest.approx(0.0324)
    wrong = prediction_grading.grade_row("home", 8, "away", 0.3, None, None, None, 10, 17)
    assert not wrong["correct"] and wrong["market_correct"] and wrong["points"] == -8
    assert wrong["brier_market"] == pytest.approx(0.09) and wrong["brier_book"] is None
    tie = prediction_grading.grade_row("home", 8, "home", 0.8, 0.8, 0.8, 0.8, 20, 20)
    assert tie["actual"] == "tie" and tie["correct"] is None and tie["points"] == 0
    assert tie["brier_market"] == pytest.approx(0.09)


def _insert_pred(conn, pid, gid, created, *, conf=4, base=4, pick="home", market="home", market_p=0.7,
                 book=0.68, ex=0.72, model=0.6, flags="[]", reasoning="r", kickoff=KICK, week=9):
    conn.execute(
        "INSERT INTO game_predictions (prediction_id, run_id, game_id, season, week, kickoff, pick_side,"
        " pick_team, confidence, market_side, base_confidence, basis, market_home_p, book_home_p,"
        " exchange_home_p, model_home_p, n_books, flags, factors, reasoning, trace_call_ids, model_version,"
        " created_at) VALUES (?, 'r', ?, 2026, ?, ?, ?, 'MIN', ?, ?, ?, 'books', ?, ?, ?, ?, 4, ?, '[\"f\"]', ?,"
        " '[\"c\"]', 'v', ?)",
        [pid, gid, week, kickoff, pick, conf, market, base, market_p, book, ex, model, flags, reasoning, created])


def _final_game(conn, gid, hs, as_, week=9):
    conn.execute("INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
                 " home_score, away_score, is_synthetic) VALUES (?, 2026, ?, 'REG', 'MIN', 'BUF', ?, 'final',"
                 " ?, ?, FALSE)", [gid, week, KICK, hs, as_])


def test_grading_ignores_late_predictions_ties_and_regrades_nothing(tmp_path):
    db = str(tmp_path / "g.duckdb")
    conn = connect(db)
    init_schema(conn)
    for gid, hs, as_ in (("a", 24, 17), ("b", 20, 20), ("c", 10, 17)):
        _final_game(conn, gid, hs, as_)
    _insert_pred(conn, "pa", "a", KICK - timedelta(days=1), conf=6)
    _insert_pred(conn, "pb", "b", KICK - timedelta(days=1))
    _insert_pred(conn, "pc", "c", KICK + timedelta(hours=1))  # written after kickoff
    conn.close()
    assert prediction_grading.grade_all(db) == 2
    out = {r[0]: r[1:] for r in connect(db).execute(
        "SELECT prediction_id, actual, correct, points FROM game_prediction_outcomes").fetchall()}
    assert out == {"pa": ("home", True, 6), "pb": ("tie", None, 0)}
    assert prediction_grading.grade_all(db) == 0


# ---------------------------------------------------------------- memory


def _graded_db(specs, week=9):
    """specs: dicts for _insert_pred plus 'home_won'. Returns a graded in-memory database."""
    conn = _db()
    for i, spec in enumerate(specs):
        spec = dict(spec)
        won = spec.pop("home_won", True)
        wk = spec.pop("week", week)
        _final_game(conn, f"x{i}", 24 if won else 10, 17, week=wk)
        _insert_pred(conn, f"p{i}", f"x{i}", KICK - timedelta(days=2), week=wk, **spec)
    prediction_grading.grade_connection(conn)
    return conn


def test_track_record_compares_agent_and_market_by_week_level_and_flips():
    specs = ([dict(conf=8, base=8, market_p=0.82, home_won=i < 5) for i in range(10)]  # overconfident
             + [dict(conf=3, base=3, home_won=True, week=10) for _ in range(3)]
             + [dict(conf=2, base=6, pick="away", market="home", market_p=0.75, home_won=True, week=10)] * 2)
    conn = _graded_db(specs)
    rec = memory.track_record(conn)
    high = next(b for b in rec["by_band"] if b["band"].startswith("high"))
    assert rec["n_graded"] == 15 and high["n"] == 10 and high["hit_rate"] == 0.5
    assert high["expected"] == pytest.approx(confidence.expected_hit_rate(8))
    assert [(w["week"], w["n"]) for w in rec["by_week"]] == [(9, 10), (10, 5)]
    assert rec["flipped"] == {"n": 2, "agent_hits": 0, "market_hits": 2}
    assert rec["market"]["hits"] == 10 and rec["overall"]["hits"] == 8
    assert "band:high (7-10)" in memory.derive_lessons(rec)
    assert "No graded picks" in memory.format_report(memory.track_record(_db()))
    assert "agent right 0" in memory.format_report(rec)


def test_lessons_need_a_sample_are_active_at_once_fade_and_can_be_rejected(tmp_path):
    veto = tmp_path / "vetoed.txt"
    small = _graded_db([dict(conf=8, base=8, market_p=0.82, home_won=False)] * (memory.MIN_N - 1))
    assert memory.derive_lessons(memory.track_record(small)) == {}
    conn = _graded_db([dict(conf=8, base=8, market_p=0.82, home_won=i < 4) for i in range(memory.MIN_N + 2)])
    ids = memory.refresh_lessons(conn, veto)
    assert ids == ["auto:band:high (7-10)"]
    got = memory.recall_lessons(conn, "overconfident confidence")
    assert [r["lesson_id"] for r in got] == ids and "Lower" in got[0]["text"]  # active with no human step
    assert memory.refresh_lessons(conn, veto) == ids  # idempotent
    # the evidence fades: 8 of the 10 are won after all (80% vs 85% implied), so the lesson is withdrawn
    conn.execute("UPDATE games SET home_score = 30, away_score = 10 WHERE game_id IN "
                 "('x0','x1','x2','x3','x4','x5','x6','x7')")
    conn.execute("DELETE FROM game_prediction_outcomes")
    prediction_grading.grade_connection(conn)
    assert memory.refresh_lessons(conn, veto) == [] and memory.recall_lessons(conn) == []
    conn.execute("UPDATE games SET home_score = 10, away_score = 30 WHERE game_id NOT IN "
                 "('x0','x1','x2','x3')")
    conn.execute("DELETE FROM game_prediction_outcomes")
    prediction_grading.grade_connection(conn)
    assert memory.refresh_lessons(conn, veto) == ids  # and comes back with the evidence
    assert memory.reject_lesson(conn, ids[0], veto) and memory.recall_lessons(conn) == []
    assert memory.refresh_lessons(conn, veto) == []  # a rejected lesson stays rejected
    assert not memory.reject_lesson(conn, "nope", veto)


def test_flip_and_source_lessons():
    flips = [dict(conf=3, base=6, pick="away", market="home", home_won=True)] * memory.MIN_FLIPPED
    rec = memory.track_record(_graded_db(flips))
    assert "Picking against the market hurt" in memory.derive_lessons(rec)["flips"][0]
    exch_better = [dict(conf=4, base=4, book=0.55, ex=0.9, market_p=0.55, home_won=True)] * memory.MIN_PAIRED
    lessons = memory.derive_lessons(memory.track_record(_graded_db(exch_better)))
    assert "Exchanges were closer" in lessons["sources"][0]


def test_past_picks_show_the_reasoning_and_the_misses_first():
    conn = _graded_db([dict(conf=9, base=9, reasoning="sure thing", home_won=False),
                       dict(conf=3, base=3, reasoning="meh", home_won=True),
                       dict(conf=5, base=5, reasoning="ok", home_won=True, week=10)])
    allp = memory.past_picks(conn)
    assert [p["week"] for p in allp] == [10, 9, 9] and allp[1]["points"] == -9  # worst miss first in its week
    miss = memory.past_picks(conn, only_misses=True)
    assert len(miss) == 1 and miss[0]["reasoning"] == "sure thing" and miss[0]["winner"] == "BUF"
    assert miss[0]["score"] == "17-10" and miss[0]["factors"] == ["f"]
    assert len(memory.past_picks(conn, week=9, limit=1)) == 1


def test_memory_server_tools():
    conn = _db()
    db = Database(conn=conn)
    empty = memory_srv.get_track_record(db, GetTrackRecordRequest())
    assert empty.n_graded == 0 and "no track record" in empty.note
    assert memory_srv.recall_lessons(db, RecallLessonsRequest()).lessons == []
    assert memory_srv.get_past_picks(db, GetPastPicksRequest()).note == "No graded picks yet."
    conn = _graded_db([dict(conf=8, base=8, market_p=0.82, home_won=i < 5, reasoning="why") for i in range(10)])
    memory.add_lesson(conn, "Confidence 7-10 was overconfident in November.")
    db = Database(conn=conn)
    rec = memory_srv.get_track_record(db, GetTrackRecordRequest())
    assert rec.n_graded == 10 and rec.by_level[0].level == 8 and rec.sources.paired_games == 10
    assert rec.by_week[0].week == 9 and rec.market.n == 10 and rec.flipped.n == 0
    lessons = memory_srv.recall_lessons(db, RecallLessonsRequest(query="overconfident")).lessons
    assert len(lessons) == 1 and lessons[0].source == "human"
    picks = memory_srv.get_past_picks(db, GetPastPicksRequest(only_misses=True, limit=3)).picks
    assert len(picks) == 3 and picks[0].reasoning == "why" and picks[0].correct is False


# ---------------------------------------------------------------- cadence, schema, app


def test_upcoming_weeks_defaults_to_one_week_and_skips_played_weeks(tmp_path):
    from agents.predictor import upcoming_weeks

    db = str(tmp_path / "w.duckdb")
    conn = connect(db)
    init_schema(conn)
    for i, (week, status) in enumerate([(8, "final"), (9, "scheduled"), (10, "scheduled"), (11, "scheduled")]):
        conn.execute("INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
                     " is_synthetic) VALUES (?, 2026, ?, 'REG', 'MIN', 'BUF', ?, ?, FALSE)",
                     [f"w{i}", week, NOW + timedelta(days=7 * (week - 8)), status])
    conn.close()
    assert upcoming_weeks(db, now=NOW) == [(2026, 9)]
    assert upcoming_weeks(db, 3, now=NOW) == [(2026, 9), (2026, 10), (2026, 11)]


def test_weekly_refresh_steps_exist_in_data_refresh():
    from agents.predictor import WEEKLY_STEPS
    from data.refresh import default_steps

    assert set(WEEKLY_STEPS) <= {n for n, _ in default_steps(None, 2026)}


def test_schema_coexists_with_the_old_unused_predictions_table():
    """Databases built before 2026-11-01 keep a different, empty `predictions` table; ours must not clash."""
    conn = connect(":memory:")
    conn.execute("CREATE TABLE predictions (prediction_id VARCHAR PRIMARY KEY, game_id VARCHAR,"
                 " model_version VARCHAR, as_of TIMESTAMP, home_win_prob DOUBLE)")
    init_schema(conn)
    cols = {r[0] for r in conn.execute(
        "SELECT column_name FROM information_schema.columns WHERE table_name = 'game_predictions'").fetchall()}
    assert {"run_id", "confidence", "market_side", "base_confidence"} <= cols


def test_app_shows_the_weekly_picks_and_report_card(tmp_path, monkeypatch):
    from streamlit.testing.v1 import AppTest

    db = str(tmp_path / "a.duckdb")
    monkeypatch.setenv("DB_PATH", db)
    conn = connect(db)
    init_schema(conn)
    for gid, home, away in (("a1", "MIN", "BUF"), ("a2", "ATL", "CIN")):
        conn.execute("INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
                     " is_synthetic) VALUES (?, 2026, 9, 'REG', ?, ?, ?, 'scheduled', FALSE)",
                     [gid, home, away, KICK])
        _insert_pred(conn, f"p{gid}", gid, KICK - timedelta(days=1))
    conn.execute("UPDATE game_predictions SET basis = 'model'")
    conn.close()
    at = AppTest.from_file(str(Path(__file__).resolve().parent.parent / "app" / "main.py")).run()
    assert not at.exception
    assert any("no market yet" in w.value for w in at.warning)  # both games are model-only
    assert any("No graded picks" in str(c.value) or "No picks graded" in str(c.value) for c in at.code)


def test_orchestrator_cannot_call_a_specialists_tool_itself(tmp_path):
    import asyncio

    from agents.orchestrator import logging_hooks
    from agents.predictor import PREDICTOR_TOOLS, missing_specialists

    db = str(tmp_path / "h.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q")
    pre = logging_hooks(log, run_id, PREDICTOR_TOOLS)["PreToolUse"][0].hooks[0]

    def call(tool, agent=None, tid="t"):
        inp = {"tool_name": tool, "tool_input": {}}
        if agent:
            inp["agent_type"] = agent
        return asyncio.run(pre(inp, tid, None))

    assert call("mcp__model__predict_slate", tid="a") == {}
    assert call("Agent", tid="b") == {} and call("StructuredOutput", tid="c") == {}
    assert call("mcp__context__search_context", agent="context_analyst", tid="d") == {}  # its own tool
    denied = call("mcp__exchanges__get_kalshi_market", tid="e")
    assert denied["hookSpecificOutput"]["permissionDecision"] == "deny"
    errors = dict(connect(db, read_only=True).execute("SELECT call_id, error FROM tool_calls").fetchall())
    assert errors["e"] and "delegate" in errors["e"] and "d" not in errors  # the denial is logged as an error
    log.tool_finished(run_id, "d", {"ok": 1})
    assert missing_specialists(db, run_id) == []  # context_analyst got a result; no game was a skeptic candidate
    log.tool_started("ev", "mcp__model__get_game_evidence", {})
    log.tool_finished(run_id, "ev", json.dumps({"rows": [{"game_id": "g1", "skeptic_candidate": True,
                                                         "candidate_reasons": ["toss_up"]}]}))
    assert missing_specialists(db, run_id) == ["skeptic"]  # a candidate exists and the skeptic never ran
    # without a restriction (the bets orchestrator) nothing is denied
    free = logging_hooks(log, run_id)["PreToolUse"][0].hooks[0]
    assert asyncio.run(free({"tool_name": "mcp__exchanges__get_kalshi_market", "tool_input": {}}, "f", None)) == {}


# ---------------------------------------------------------------- scheduled runs


def _week_db(tmp_path, kickoffs, week=9, status="scheduled"):
    db = str(tmp_path / "s.duckdb")
    conn = connect(db)
    init_schema(conn)
    for i, k in enumerate(kickoffs):
        conn.execute("INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
                     " is_synthetic) VALUES (?, 2026, ?, 'REG', 'MIN', 'BUF', ?, ?, FALSE)",
                     [f"s{i}", week, k, status])
    conn.close()
    return db


THU = datetime(2026, 11, 6, 1, 15)  # Thursday night, as UTC
LONDON = datetime(2026, 11, 8, 14, 30)  # Sunday 9:30 a.m. ET
ONE_PM = datetime(2026, 11, 8, 18, 0)
MNF = datetime(2026, 11, 10, 1, 15)
TUE_NOW = datetime(2026, 11, 3, 15, 0)


def test_early_cutoff_is_sunday_before_the_inactives():
    from agents.predictor import early_cutoff

    assert early_cutoff([MNF, THU, ONE_PM]) == datetime(2026, 11, 8, 16, 0)
    assert early_cutoff([datetime(2026, 11, 26, 18, 0), datetime(2026, 11, 29, 18, 0)]) == datetime(2026, 11, 29, 16, 0)


def test_early_slate_takes_thursday_and_the_london_game_and_all_takes_the_rest(tmp_path):
    from agents.predictor import eligible_games

    db = _week_db(tmp_path, [THU, LONDON, ONE_PM, MNF])
    assert eligible_games(db, 2026, 9, "early", now=TUE_NOW) == ["s0", "s1"]
    assert eligible_games(db, 2026, 9, "all", now=TUE_NOW) == ["s0", "s1", "s2", "s3"]


def test_games_already_picked_started_or_final_are_not_picked_again(tmp_path):
    from agents.predictor import eligible_games

    db = _week_db(tmp_path, [THU, LONDON, ONE_PM, MNF])
    conn = connect(db)
    _insert_pred(conn, "p0", "s0", THU - timedelta(hours=20))  # the Thursday run picked the Thursday game
    _insert_pred(conn, "p1", "s1", LONDON + timedelta(hours=1), kickoff=LONDON)  # a late pick: does not count
    conn.close()
    sunday = datetime(2026, 11, 8, 16, 45)
    assert eligible_games(db, 2026, 9, "all", now=sunday) == ["s2", "s3"]  # s0 picked, s1 already started
    assert eligible_games(db, 2026, 9, "early", now=sunday) == []
    (tmp_path / "done").mkdir()
    done = _week_db(tmp_path / "done", [THU], status="final")
    assert eligible_games(done, 2026, 9, "all", now=TUE_NOW) == []


def test_a_partial_run_predicts_only_the_requested_games(tmp_path):
    db, run_id = _run(tmp_path, [_row("g1"), _row("g2"), _row("g3")])
    draft = DraftSlate(summary="s", predictions=[
        DraftPrediction(game_id="g1", pick_side="home", confidence=5, reasoning="r"),
        DraftPrediction(game_id="g3", pick_side="home", confidence=5, reasoning="r")])
    preds, notes = build_predictions(draft, run_id, db, 2026, 9, only={"g1", "g2", "g9"})
    assert {p.game_id for p in preds} == {"g1", "g2"}  # g3 is another run's; g2 gets the baseline pick
    assert any("g9" in n and "not in the predict_slate result" in n for n in notes)


def test_picks_survive_a_fresh_database_through_collected_csv(tmp_path):
    from data.collect import export_all, import_all

    src = _graded_db([dict(conf=6, base=5, flags='["exchange_disagrees"]', reasoning="why, with a comma")])
    assert export_all(src, tmp_path)["game_predictions.csv"] == 1
    dst = _db()
    assert import_all(dst, tmp_path)["game_predictions.csv"] == 1
    assert import_all(dst, tmp_path)["game_predictions.csv"] == 0  # idempotent
    row = dst.execute("SELECT confidence, base_confidence, flags, factors, reasoning FROM game_predictions").fetchone()
    assert row[:2] == (6, 5) and "exchange_disagrees" in row[2] and row[3] == '["f"]' and row[4] == "why, with a comma"
    _final_game(dst, "x0", 24, 17)  # nflverse brings the result back on the rebuilt database
    prediction_grading.grade_connection(dst)  # the grades are rebuilt, not collected
    assert dst.execute("SELECT count(*) FROM game_prediction_outcomes").fetchone()[0] == 1


def test_vetoed_lessons_stay_off_even_on_a_rebuilt_database(tmp_path):
    veto = tmp_path / "lessons_vetoed.txt"
    conn = _graded_db([dict(conf=8, base=8, market_p=0.82, home_won=i < 4) for i in range(memory.MIN_N + 2)])
    ids = memory.refresh_lessons(conn, veto)
    assert ids == ["auto:band:high (7-10)"] and not veto.exists()
    assert memory.reject_lesson(conn, ids[0], veto) and ids[0] in memory.vetoed_ids(veto)
    assert memory.reject_lesson(conn, ids[0], veto) and veto.read_text().count(ids[0]) == 1  # no duplicate line
    fresh = _graded_db([dict(conf=8, base=8, market_p=0.82, home_won=i < 4) for i in range(memory.MIN_N + 2)])
    assert memory.refresh_lessons(fresh, veto) == [] and memory.recall_lessons(fresh) == []  # CI starts empty
    veto.write_text("# a comment\n\n" + ids[0] + "\n")
    assert memory.vetoed_ids(veto) == {ids[0]}


def test_weekly_picks_workflow_is_consistent_with_the_code():
    import re

    text = (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "weekly-picks.yml").read_text()
    crons = re.findall(r'- cron: "([^"]+)"', text)
    assert len(crons) == len(set(crons)) == 10  # 2 Thursday + 2 Sunday, plus 3 + 3 off-peak backups
    thursday = [c for c in crons if c.endswith(" * * 4")]
    sunday = [c for c in crons if c.endswith(" * * 0")]
    assert len(thursday) == 5 and len(sunday) == 5 and len(thursday) + len(sunday) == len(crons)
    assert {"0 17 * * 4", "30 19 * * 4"} <= set(thursday)  # the original Thursday runs
    assert "endsWith(github.event.schedule, ' * * 4') && 'early' || 'all'" in text  # every Thursday cron picks "early"
    assert {"45 16 * * 0", "20 17 * * 0"} <= set(sunday)  # Sunday, after inactives, plus a backup
    for cron in sunday:  # inactives are out ~16:30 UTC and the 1 p.m. games kick off at 18:00 UTC
        minute, hour = (int(x) for x in cron.split()[:2])
        assert 16 * 60 + 30 <= hour * 60 + minute < 18 * 60, cron
    for cron in thursday:  # Thursday night kickoff is ~01:15 UTC on Friday
        assert int(cron.split()[1]) < 24 and int(cron.split()[1]) >= 17, cron
    assert "group: refresh-data" in text and "ANTHROPIC_API_KEY" in text and "--from-season 2018" in text
    # a dry run must not commit; every step that writes to the repo is skipped when it is ticked
    assert "dry_run:" in text and re.search(r"Commit collected data\n\s+if: \$\{\{ !inputs\.dry_run \}\}", text)
    assert "git push" not in text.split("Commit collected data")[0]  # nothing pushes before that step
    assert "group: refresh-data" in (Path(__file__).resolve().parent.parent / ".github" / "workflows" / "refresh.yml").read_text()


def test_model_selection_env(monkeypatch):
    from agents import orchestrator as o

    monkeypatch.delenv("SEA_MODEL", raising=False)
    monkeypatch.delenv("SEA_SUBAGENT_MODEL", raising=False)
    assert o.get_model() == o.DEFAULT_MODEL
    assert o.get_subagents() is o.SUBAGENTS
    monkeypatch.setenv("SEA_MODEL", "opus")
    monkeypatch.setenv("SEA_SUBAGENT_MODEL", "haiku")
    assert o.get_model() == "opus"
    subs = o.get_subagents()
    assert set(subs) == set(o.SUBAGENTS) and all(a.model == "haiku" for a in subs.values())
    assert all(a.model is None for a in o.SUBAGENTS.values())  # originals untouched


def test_model_override_beats_env(monkeypatch):
    from agents import orchestrator as o

    monkeypatch.setenv("SEA_MODEL", "opus")
    monkeypatch.setenv("SEA_SUBAGENT_MODEL", "opus")
    assert o.get_model("claude-haiku-5-5") == "claude-haiku-5-5"
    assert all(a.model == "claude-haiku-5-5" for a in o.get_subagents("claude-haiku-5-5").values())
    assert set(o.MODEL_CHOICES.values()) == {o.DEFAULT_MODEL, "claude-haiku-5-5"}
