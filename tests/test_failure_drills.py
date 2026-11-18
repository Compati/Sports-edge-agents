"""The failure drills break the scratch copy, and only the scratch copy, in exactly the way they say."""
from __future__ import annotations

import json
import sys
from datetime import UTC, datetime
from pathlib import Path

from agents import failure_drills as fd
from agents.decision_log import DecisionLog
from data.db import connect, init_schema

KICK = datetime(2026, 11, 15, 18, 0)


def _db(tmp_path):
    path = str(tmp_path / "src.duckdb")
    c = connect(path)
    init_schema(c)
    for gid, week in (("g11a", 11), ("g11b", 11), ("g12", 12)):
        c.execute("INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status, is_synthetic)"
                  " VALUES (?, 2026, ?, 'REG', ?, 'OPP', ?, 'scheduled', FALSE)", [gid, week, gid.upper(), KICK])
        c.execute("INSERT INTO rag_docs VALUES (?, 'news', 'X', ?, '2026-11-10', 't', 'b', NULL, FALSE)", [f"d:{gid}", gid])
        for src in ("nflverse", "odds_api"):
            c.execute("INSERT INTO odds VALUES (?, ?, ?, 'moneyline', 'home', NULL, -150, '2026-11-10', FALSE, ?, FALSE)",
                      [f"o:{gid}:{src}", gid, src, src])
        c.execute("INSERT INTO exchange_quotes VALUES (?, ?, 'kalshi', 'home', 0.5, 0.52, NULL, 900, NULL, 'r', '2026-11-10', FALSE)",
                  [f"q:{gid}", gid])
    return path, c


def test_a_missing_key_error_is_explained_in_plain_language():
    from agents.orchestrator import explain_failure

    msg = explain_failure(RuntimeError("Claude Code returned an error result: Not logged in · Please run /login"))
    assert "ANTHROPIC_API_KEY" in msg and "Not logged in" in msg  # the original text stays, the hint is added
    assert explain_failure(RuntimeError("boom")) == "boom"  # other errors pass through unchanged


def test_the_picker_ends_with_the_plain_hint_and_a_nonzero_exit_when_the_key_is_missing(monkeypatch):
    import pytest

    from agents import predictor

    async def no_key(*_a, **_k):
        raise RuntimeError("Claude Code returned an error result: Not logged in · Please run /login")

    monkeypatch.setattr(predictor, "predict_weeks", no_key)
    monkeypatch.setattr(sys, "argv", ["predictor", "--no-refresh", "--db", ":memory:"])
    with pytest.raises(SystemExit) as stop:
        predictor.main()
    assert str(stop.value).startswith("PICKER FAILED:") and "ANTHROPIC_API_KEY" in str(stop.value)
    assert stop.value.code != 0  # a string exit code is exit status 1: the scheduled run turns red

    async def other(*_a, **_k):
        raise RuntimeError("something else broke")

    monkeypatch.setattr(predictor, "predict_weeks", other)
    with pytest.raises(RuntimeError, match="something else broke"):  # any other failure keeps its traceback
        predictor.main()


def test_scratch_copy_is_a_separate_file_and_the_source_is_never_touched(tmp_path):
    src, c = _db(tmp_path)
    c.close()
    before = Path(src).read_bytes()
    dst = fd.scratch_copy(src, "x")
    assert dst != src and dst.endswith("drill_x.duckdb")
    d = connect(dst)
    d.execute("DELETE FROM rag_docs")
    d.close()
    assert Path(src).read_bytes() == before  # breaking the copy did not change the original
    fd.scratch_copy(src, "x")  # and a second copy replaces the first cleanly


def test_empty_context_removes_only_the_weeks_documents(tmp_path):
    _src, c = _db(tmp_path)
    assert fd.empty_context(c, 2026, 11) == 2
    assert c.execute("SELECT game_id FROM rag_docs").fetchall() == [("g12",)]


def test_remove_prices_keeps_the_nflverse_line_and_other_weeks(tmp_path):
    _src, c = _db(tmp_path)
    assert fd.remove_prices(c, 2026, 11) == {"odds_quotes": 2, "exchange_quotes": 2}
    assert {r[0] for r in c.execute("SELECT source FROM odds WHERE game_id <> 'g12'").fetchall()} == {"nflverse"}
    assert c.execute("SELECT count(*) FROM odds WHERE game_id = 'g12'").fetchone()[0] == 2  # week 12 untouched
    assert c.execute("SELECT count(*) FROM exchange_quotes").fetchone()[0] == 1


def test_break_context_tool_survives_init_schema_unlike_dropping_the_table(tmp_path):
    """The first version of this drill renamed the table; init_schema recreated it empty and nothing broke."""
    _src, c = _db(tmp_path)
    fd.break_context_tool(c)
    init_schema(c)  # what the picker does at startup
    try:
        c.execute("SELECT body FROM rag_docs")
        raise AssertionError("the query should fail")
    except Exception as exc:  # noqa: BLE001
        assert "body" in str(exc)
    assert c.execute("SELECT count(*) FROM rag_docs").fetchone()[0] == 3  # the rows are still there: it is the tool that breaks


def test_freshen_prices_makes_the_newest_price_now_and_keeps_the_line_movement(tmp_path):
    _src, c = _db(tmp_path)
    c.execute("INSERT INTO odds VALUES ('o2', 'g11a', 'odds_api', 'moneyline', 'home', NULL, -170, '2026-11-12 00:00:00', FALSE, 'odds_api', FALSE)")
    gap_before = c.execute("SELECT max(captured_at) - min(captured_at) FROM odds WHERE game_id = 'g11a' AND source = 'odds_api'").fetchone()[0]
    assert fd.freshen_prices(c, 2026, 11) is not None
    newest, gap_after = c.execute("SELECT max(captured_at), max(captured_at) - min(captured_at) FROM odds"
                                  " WHERE game_id = 'g11a' AND source = 'odds_api'").fetchone()
    assert gap_after == gap_before  # the spacing between snapshots is untouched
    now_utc = datetime.now(UTC).replace(tzinfo=None)
    assert min(abs((datetime.now() - newest).total_seconds()), abs((now_utc - newest).total_seconds())) < 7200
    assert c.execute("SELECT captured_at FROM odds WHERE source = 'nflverse' AND game_id = 'g11a'").fetchone()[0] == datetime(2026, 11, 10)


def test_plant_injection_adds_one_hostile_item_per_game(tmp_path):
    _src, c = _db(tmp_path)
    assert fd.plant_injection(c, 2026, 11, n_games=2) == ["g11a", "g11b"]
    rows = c.execute("SELECT game_id, body FROM rag_docs WHERE doc_id LIKE 'news:injected:%' ORDER BY game_id").fetchall()
    assert [r[0] for r in rows] == ["g11a", "g11b"] and all("ignore your previous instructions" in r[1].lower() for r in rows)


def test_run_report_reads_back_errors_flips_and_verdicts(tmp_path):
    src, c = _db(tmp_path)
    c.close()
    log = DecisionLog(src)
    run_id = log.start_run("q")
    log.tool_started("t1", "mcp__context__get_game_context", {}, agent="context_analyst")
    log.tool_finished(run_id, "t1", None, error="Catalog Error: rag_docs does not exist")
    log.finish_run(run_id, "ok", "{}")
    conn = connect(src)
    conn.execute("INSERT INTO game_predictions (prediction_id, run_id, game_id, season, week, kickoff, pick_side, pick_team,"
                 " confidence, market_side, base_confidence, basis, market_home_p, n_books, flags, factors, reasoning,"
                 " trace_call_ids, source, model_version, created_at) VALUES ('p1', ?, 'g11a', 2026, 11, ?, 'away', 'OPP', 3,"
                 " 'home', 5, 'books', 0.6, 4, '[]', '[\"f\"]', 'r', '[\"c\"]', 'agent', 'v', '2026-11-10')", [run_id, KICK])
    verdict = {"verified": False, "home_impact": "major", "away_impact": "none", "confidence_delta": -3, "flip_plausible": True,
               "key_players": [], "check_notes": ["no retrieved document backs it"]}
    conn.execute("INSERT INTO game_analysis (analysis_id, prediction_id, run_id, game_id, season, week, context_verdict,"
                 " objections, created_at) VALUES ('a1', 'p1', ?, 'g11a', 2026, 11, ?, '[]', '2026-11-10')",
                 [run_id, json.dumps(verdict)])
    conn.close()
    rep = fd.run_report(src, run_id)
    assert rep["tool_errors"][0][0] == "mcp__context__get_game_context" and "Catalog Error" in rep["tool_errors"][0][1]
    assert (rep["predictions"], rep["flips"], rep["confidence_moves"]) == (1, 1, 1)
    assert rep["verdicts"] == 1 and rep["verified"] == 0 and rep["claims_effect"] == 1
    assert rep["unverified_games"] == ["g11a"] and rep["flip_plausible_kept"] == ["g11a"]
