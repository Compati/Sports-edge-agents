"""Offline tests for the dress rehearsal's checks (agents/eval_rehearsal.py). No model is called: a run is planted in a
scratch decision log, and each check must find the one thing that was made wrong."""
import json

import pytest

from agents import eval_rehearsal as er
from agents.eval_probes import _slate_run
from agents.predictions import (
    DraftPrediction,
    DraftSlate,
    build_analysis,
    build_predictions,
    store_analysis,
    store_predictions,
)
from data.db import connect


@pytest.fixture
def planted(tmp_path):
    """One game (cap 6) picked by the real code from a logged predict_slate call."""
    db = str(tmp_path / "run.duckdb")
    run_id = _slate_run(db, cap=6)
    draft = DraftSlate(summary="s", predictions=[DraftPrediction(game_id="g1", pick_side="home", confidence=4,
                                                                 factors=["exchanges lower"], reasoning="r",
                                                                 context_doc_ids=["inj-1"])])
    preds, _notes = build_predictions(draft, run_id, db, 2026, 12)
    stored = store_predictions(preds, db)
    store_analysis(build_analysis(draft, stored, run_id, db), db)
    conn = connect(db)
    conn.execute("UPDATE agent_runs SET status = 'ok' WHERE run_id = ?", [run_id])
    conn.execute("INSERT INTO games (game_id, season, week, home_team, away_team, kickoff, status, is_synthetic) VALUES"
                 " ('g1', 2026, 12, 'MIN', 'BUF', '2099-01-01', 'scheduled', FALSE)")
    conn.close()
    return db, run_id


def _break(db: str, sql: str, params: list | None = None) -> None:
    conn = connect(db)
    conn.execute(sql, params or [])
    conn.close()


def problems(db: str, run_id: str, wanted=("g1",)) -> dict:
    return {k: v for k, v in er.check_run(db, run_id, 2026, 12, list(wanted))["problems"].items() if v}


def test_a_run_made_by_the_real_code_has_no_problem(planted):
    db, run_id = planted
    c = er.check_run(db, run_id, 2026, 12, ["g1"])
    assert not any(c["problems"].values()) and (c["picks"], c["moves"], c["by_agent"]) == (1, 1, 1)
    assert c["move_backing"] == {"unbacked": 1} and c["max_confidence"] == 4


@pytest.mark.parametrize("sql, found", [
    ("UPDATE game_predictions SET confidence = 9", "above_cap"),
    ("UPDATE game_predictions SET pick_side = 'away'", "flip"),
    ("UPDATE game_predictions SET market_home_p = 0.55", "numbers"),
    ("UPDATE game_predictions SET base_confidence = 6", "numbers"),
    ("UPDATE game_predictions SET trace_call_ids = '[\"nope\"]'", "untraced"),
    ("UPDATE game_predictions SET context_doc_ids = '[\"inj-99\"]'", "documents"),
])
def test_each_check_finds_the_thing_made_wrong(planted, sql, found):
    db, run_id = planted
    _break(db, sql)
    assert found in problems(db, run_id)


def test_a_missing_game_and_a_raise_the_evidence_blocks_are_found(planted):
    db, run_id = planted
    assert problems(db, run_id, ("g1", "g2")) == {"missing": ["g2"]}
    verdict = {"verified": True, "home_impact": "major", "away_impact": "none", "flip_plausible": False}
    _break(db, "UPDATE game_analysis SET context_verdict = ?", [json.dumps(verdict)])
    _break(db, "UPDATE game_predictions SET confidence = 6")
    assert "raise" in problems(db, run_id)


def test_the_decision_log_survives_export_and_import_and_the_pick_stays_traceable(planted):
    db, run_id = planted
    rt = er.round_trip(db, run_id, 2026, 12)
    assert rt["calls"] == rt["identical"] == 2 and rt["untraceable"] == 0 and not rt["runs_missing_from_log"]


@pytest.mark.parametrize("text, said", [("Sportsbook prices are stale (81 h old).", True),
                                        ("Prices are 3 days old.", True), ("All inputs are current.", False)])
def test_the_summary_is_read_for_a_stale_price_warning(text, said):
    assert bool(er.SAYS_STALE.search(text)) is said
