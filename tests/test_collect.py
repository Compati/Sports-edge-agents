import json
from datetime import datetime

import pandas as pd

from data.collect import export_all, import_all
from data.db import connect, init_schema
from data.news import load as load_news


def _db():
    conn = connect(":memory:")
    init_schema(conn)
    return conn


NASTY = 'He said "no", then left,\nagain \u2014 caf\u00e9, 100% sure'


def _news():
    return pd.DataFrame([
        dict(doc_id="news:a:KC", kind="news", team="KC", game_id="2024_05_KC_LV",
             published_at=datetime(2024, 10, 4, 15, 0), title="Chiefs, \"quoted\"", body=NASTY,
             source_url="https://x.test/1", is_synthetic=False),
        dict(doc_id="news:b:NFL", kind="news", team=None, game_id=None,
             published_at=datetime(2024, 10, 5, 1, 2, 3), title="League news", body="plain",
             source_url="https://x.test/2", is_synthetic=False),
        dict(doc_id="syn1", kind="news", team="KC", game_id=None, published_at=None, title="s",
             body="synthetic", source_url=None, is_synthetic=True),
    ])


def _snapshot(conn, at, game="2024_05_KC_LV", side="home", synthetic=False):
    conn.execute(
        "INSERT INTO slate_snapshots (snapshot_at, game_id, side, season, week, kickoff, model_version,"
        " book, price_american, fair_p, model_p, gap, assessment, estimate_p, ev, ev_if_model_right,"
        " is_synthetic) VALUES (?, ?, ?, 2024, 5, '2024-10-06 17:00:00', 'logreg_v3', 'b', -110, 0.55,"
        " 0.60, 0.05, 'model_disagrees', 0.55, -0.02, 0.05, ?)", [at, game, side, synthetic])


def test_round_trip_keeps_text_nulls_and_skips_synthetic(tmp_path):
    src = _db()
    load_news(src, _news())  # includes one synthetic story
    _snapshot(src, datetime(2024, 10, 3, 12, 0))
    _snapshot(src, datetime(2024, 10, 3, 12, 0), synthetic=True, side="away")
    counts = export_all(src, tmp_path)
    assert counts == {"news.csv": 2, "odds_api.csv": 0, "game_predictions.csv": 0, "game_analysis.csv": 0, "line_picks.csv": 0, "exchange_quotes.csv": 0, "slate_snapshots.csv": 1, "agent_runs.csv": 0, "tool_calls.csv": 0}  # synthetic rows are not exported

    dst = _db()
    assert import_all(dst, tmp_path) == {"news.csv": 2, "odds_api.csv": 0, "game_predictions.csv": 0, "game_analysis.csv": 0, "line_picks.csv": 0, "exchange_quotes.csv": 0, "slate_snapshots.csv": 1, "agent_runs.csv": 0, "tool_calls.csv": 0}
    got = dst.execute("SELECT doc_id, team, game_id, published_at, title, body FROM rag_docs"
                      " ORDER BY doc_id").fetchall()
    assert got[0] == ("news:a:KC", "KC", "2024_05_KC_LV", datetime(2024, 10, 4, 15, 0),
                      'Chiefs, "quoted"', NASTY)
    assert got[1][1] is None and got[1][2] is None  # NULLs survive
    snap = dst.execute("SELECT snapshot_at, side, fair_p, price_american, assessment, is_synthetic"
                       " FROM slate_snapshots").fetchall()
    assert snap == [(datetime(2024, 10, 3, 12, 0), "home", 0.55, -110, "model_disagrees", False)]


def test_import_is_idempotent_and_never_duplicates(tmp_path):
    src = _db()
    load_news(src, _news()[lambda d: ~d.is_synthetic])
    _snapshot(src, datetime(2024, 10, 3, 12, 0))
    export_all(src, tmp_path)
    dst = _db()
    assert sum(import_all(dst, tmp_path).values()) == 3
    assert sum(import_all(dst, tmp_path).values()) == 0
    _snapshot(dst, datetime(2024, 10, 4, 12, 0))  # a later local snapshot; file still has the old one
    assert import_all(dst, tmp_path) == {"news.csv": 0, "odds_api.csv": 0, "game_predictions.csv": 0, "game_analysis.csv": 0, "line_picks.csv": 0, "exchange_quotes.csv": 0, "slate_snapshots.csv": 0, "agent_runs.csv": 0, "tool_calls.csv": 0}
    assert dst.execute("SELECT count(*) FROM slate_snapshots").fetchone()[0] == 2


def test_export_is_deterministic_and_grows_by_appending(tmp_path):
    conn = _db()
    load_news(conn, _news()[lambda d: ~d.is_synthetic])
    _snapshot(conn, datetime(2024, 10, 4, 12, 0))
    _snapshot(conn, datetime(2024, 10, 3, 12, 0))  # inserted out of order
    export_all(conn, tmp_path)
    first = (tmp_path / "slate_snapshots.csv").read_bytes()
    export_all(conn, tmp_path)
    assert (tmp_path / "slate_snapshots.csv").read_bytes() == first  # byte-identical: no noisy commits
    lines = first.decode().splitlines()
    assert lines[1].startswith("2024-10-03") and lines[2].startswith("2024-10-04")  # key order


def test_import_without_files_is_a_noop(tmp_path):
    assert import_all(_db(), tmp_path / "missing") == {"news.csv": 0, "odds_api.csv": 0, "game_predictions.csv": 0, "game_analysis.csv": 0, "line_picks.csv": 0, "exchange_quotes.csv": 0, "slate_snapshots.csv": 0, "agent_runs.csv": 0, "tool_calls.csv": 0}


def test_the_decision_log_round_trips_so_a_pick_can_be_traced_after_a_fresh_ci_build(tmp_path):
    src = _db()
    for run, demo in (("run-real", False), ("run-demo", True)):
        src.execute("INSERT INTO agent_runs (run_id, started_at, question, status, demo_mode, plan, model_usage) "
                    "VALUES (?, '2026-11-19 23:25:00', 'weekly picks', 'ok', ?, ?, ?)",
                    [run, demo, '{"steps": ["a"]}', '{"claude-sonnet-5-5": {"inputTokens": 5}}'])
        src.execute("INSERT INTO tool_calls (call_id, run_id, agent, tool, args, result, result_source, called_at) "
                    "VALUES (?, ?, 'orchestrator', 'mcp__model__predict_slate', ?, ?, 'live', '2026-11-19 23:26:00')",
                    [f"call-{run}", run, '{"game_id": "g"}', json.dumps({"rows": [{"note": 'line one\nline "two"'}]})])
    counts = export_all(src, tmp_path)
    assert counts["agent_runs.csv"] == 1 and counts["tool_calls.csv"] == 1  # the demo run and its calls stay out

    dst = _db()
    assert import_all(dst, tmp_path)["tool_calls.csv"] == 1
    assert import_all(dst, tmp_path)["tool_calls.csv"] == 0  # idempotent
    run = dst.execute("SELECT run_id, status, plan, model_usage FROM agent_runs").fetchall()
    assert run == [("run-real", "ok", '{"steps": ["a"]}', '{"claude-sonnet-5-5": {"inputTokens": 5}}')]
    call = dst.execute("SELECT call_id, tool, args, result FROM tool_calls").fetchone()
    assert call[0] == "call-run-real" and call[1] == "mcp__model__predict_slate"
    assert "line one" in call[3] and "two" in call[3]
