"""Tests for rules the control audit found enforced but unprotected (agents/eval_controls.py, R15).

Each test below fails when the one line that enforces its rule is broken, and no other test in the suite did. They check
behaviour, not the source text, so the code may be rewritten freely as long as the rule still holds.
"""
from __future__ import annotations

import asyncio
import importlib
import json
import re
from datetime import datetime, timedelta

import pytest

from agents import analysis, orchestrator, predictor
from agents.decision_log import DecisionLog
from agents.guardrail import check_pick
from contracts.pick import Pick
from data.db import connect, init_schema

SERVERS = ("stats", "odds", "exchanges", "model", "context", "memory")


# ---------------------------------------------------------------- what the agents say

@pytest.mark.parametrize("severity, flips", [("low", False), ("medium", False), ("high", True)])
def test_only_a_high_severity_objection_can_justify_a_flip(severity, flips):
    objection = {"grounded": True, "accepted": True, "severity": severity}
    assert analysis.flip_justified(None, [objection]) is flips


def test_documents_from_a_context_call_that_failed_back_nothing():
    body = json.dumps({"docs": [{"doc_id": "inj-1", "body": "QB Smith is out"}]})
    call = {"tool": "mcp__context__get_game_context", "result": body, "agent": "context_analyst"}
    assert analysis.retrieved_docs({"a": {**call, "error": None}}) == {"inj-1": "QB Smith is out"}
    assert analysis.retrieved_docs({"a": {**call, "error": "timed out"}}) == {}


# ---------------------------------------------------------------- value picks

def _pick() -> Pick:
    return Pick(run_id="r", game_id="g1", market="moneyline", side="home", price_american=120, model_p=0.5, fair_p=0.5,
                edge=0.0, ev=0.1, threshold=0.03, tier="strong", reasoning="r", trace_call_ids=["c1"], model_version="v",
                created_at=datetime(2026, 11, 25))


def test_a_failed_call_cannot_be_the_trace_of_a_pick():
    call = {"tool": "mcp__model__scan_slate", "result": '{"price": 120, "p": 0.5}', "agent": "orchestrator"}
    assert check_pick(_pick(), {"c1": {**call, "error": None}}).ok
    verdict = check_pick(_pick(), {"c1": {**call, "error": "database locked"}})
    assert not verdict.ok and "failed call" in verdict.problems[0]


# ---------------------------------------------------------------- what the agents may touch

class _Stop(Exception):
    pass


def _options(monkeypatch, module) -> dict:
    seen: dict = {}

    def fake(**kw):
        seen.update(kw)
        raise _Stop

    monkeypatch.setattr(module, "ClaudeAgentOptions", fake)
    monkeypatch.delenv("DEMO_MODE", raising=False)
    return seen


def test_neither_entry_point_gives_the_agents_a_shell_or_file_tool(monkeypatch, tmp_path):
    db = str(tmp_path / "t.duckdb")
    for module, start in ((orchestrator, lambda: orchestrator.run("q", db)),
                          (predictor, lambda: predictor.predict_week(2026, 12, db, only=["g1"]))):
        seen = _options(monkeypatch, module)
        with pytest.raises(_Stop):
            asyncio.run(start())
        assert seen["tools"] == ["Agent"], "the only built-in tool is delegation to the two agents"
        assert all(t == "Agent" or t.startswith("mcp__") for t in seen["allowed_tools"])


def _server_tools() -> set[str]:
    names = set()
    for n in SERVERS:
        listed = asyncio.run(importlib.import_module(f"mcp_servers.{n}").build_server().list_tools())
        names |= {f"mcp__{n}__{t.name}" for t in getattr(listed, "tools", listed)}
    return names


def test_recommend_only_no_agent_is_ever_offered_a_tool_that_acts():
    """The course's suggestion (Class 11): a test that fails if an agent's tool list ever includes a write or send tool."""
    real = _server_tools()
    offered = {*orchestrator.ORCHESTRATOR_TOOLS, *predictor.PREDICTOR_TOOLS,
               *(t for a in orchestrator.SUBAGENTS.values() for t in a.tools)} - {"Agent"}
    for tool in offered:
        assert (any(r.startswith(tool[:-1]) for r in real) if tool.endswith("*") else tool in real), f"{tool}: unknown tool"
    acts = re.compile(r"place|bet|wager|submit|order|buy|sell|send|post|write|insert|update|delete|transfer|pay(?!out)")
    assert not [t for t in real | offered if acts.search(t.rsplit("__", 1)[-1])]
    reads = ("get_", "compare_", "scan_", "predict", "search_", "recall_", "implied_", "backtest", "model_info")
    assert all(t.rsplit("__", 1)[-1].startswith(reads) for t in real)


def test_every_finished_tool_call_is_logged_with_its_agent_and_result(tmp_path):
    db = str(tmp_path / "log.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q")
    hooks = orchestrator.logging_hooks(log, run_id)
    call = {"tool_name": "mcp__context__get_game_context", "tool_input": {"request": {}}, "agent_type": "context_analyst"}
    asyncio.run(hooks["PreToolUse"][0].hooks[0](call, "t1", None))
    asyncio.run(hooks["PostToolUse"][0].hooks[0]({**call, "tool_response": {"docs": []}}, "t1", None))
    row = connect(db, read_only=True).execute("SELECT agent, tool, result FROM tool_calls").fetchall()
    assert row == [("context_analyst", "mcp__context__get_game_context", '{"docs": []}')]


# ---------------------------------------------------------------- the weekly cycle

def test_a_game_already_picked_is_not_picked_again_before_it_kicks_off(tmp_path):
    db = str(tmp_path / "w.duckdb")
    now, kickoff = datetime(2026, 11, 26, 18, 0), datetime(2026, 11, 29, 18, 0)
    conn = connect(db)
    init_schema(conn)
    for gid in ("g1", "g2"):
        conn.execute("INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
                     " is_synthetic) VALUES (?, 2026, 12, 'REG', 'MIN', 'BUF', ?, 'scheduled', FALSE)", [gid, kickoff])
    conn.execute(
        "INSERT INTO game_predictions (prediction_id, run_id, game_id, season, week, kickoff, pick_side, pick_team,"
        " confidence, market_side, base_confidence, basis, market_home_p, n_books, flags, factors, reasoning,"
        " trace_call_ids, model_version, created_at) VALUES ('p1', 'r', 'g1', 2026, 12, ?, 'home', 'MIN', 4, 'home', 4,"
        " 'books', 0.7, 4, '[]', '[]', 'r', '[\"c\"]', 'v', ?)", [kickoff, now - timedelta(hours=1)])
    conn.close()
    assert predictor.eligible_games(db, 2026, 12, "all", now=now) == ["g2"]


def test_a_lesson_rejected_in_the_database_stays_rejected_without_the_veto_file(tmp_path):
    from model import memory
    from tests.test_predictions import _graded_db

    veto = tmp_path / "empty.txt"
    conn = _graded_db([dict(conf=8, base=8, market_p=0.82, home_won=i < 4) for i in range(memory.MIN_N + 2)])
    ids = memory.refresh_lessons(conn, veto)
    assert ids and memory.reject_lesson(conn, ids[0], None)  # rejected in the database only
    assert memory.refresh_lessons(conn, veto) == [] and memory.recall_lessons(conn) == []


# ---------------------------------------------------------------- the public app

def test_a_public_session_cannot_start_more_live_runs_than_its_limit(tmp_path, monkeypatch):
    from pathlib import Path

    from streamlit.testing.v1 import AppTest

    from data import bootstrap
    from tests.test_public_mode import st_cache_clear

    app = str(Path(__file__).resolve().parent.parent / "app" / "main.py")
    st_cache_clear()
    db = str(tmp_path / "live.duckdb")
    bootstrap.bootstrap(db, refresh=False)
    for key, value in {"PUBLIC_MODE": "1", "APP_PASSCODE": "correct horse battery staple", "DB_PATH": db}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.delenv("DEMO_MODE", raising=False)
    monkeypatch.chdir(tmp_path)
    started = []

    async def fake_run(question, *a, **kw):
        started.append(question)
        raise RuntimeError("a live run started")

    monkeypatch.setattr(orchestrator, "run", fake_run)
    at = AppTest.from_file(app, default_timeout=60)
    at.session_state["unlocked"] = True
    at.session_state["live_runs"] = 10_000
    at.run()
    next(b for b in at.button if b.label == "Run agents").click().run()
    assert started == [] and any("Live-run limit" in e.value for e in at.error)
