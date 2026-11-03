from agents.decision_log import DecisionLog
from agents.orchestrator import SERVERS, mcp_config
from data.db import connect


def test_run_and_tool_call_roundtrip(tmp_path):
    db = str(tmp_path / "t.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q?")
    log.tool_started("tu1", "mcp__odds__get_current_odds", {"request": {"game_id": "g"}})
    payload = [{"type": "text", "text": '{"result_source": "fixture"}'}]
    assert log.tool_finished(run_id, "tu1", payload) == "tu1"
    assert log.tool_finished(run_id, "unknown", None) is None
    log.finish_run(run_id, "ok", "answer")
    conn = connect(db)
    assert conn.execute("SELECT status, final_answer FROM agent_runs").fetchall() == [
        ("ok", "answer")
    ]
    assert conn.execute("SELECT tool, result_source, run_id FROM tool_calls").fetchall() == [
        ("mcp__odds__get_current_odds", "fixture", run_id)
    ]


def test_mcp_config_covers_all_servers():
    cfg = mcp_config("x.duckdb")
    assert set(cfg) == set(SERVERS)
    assert cfg["odds"]["args"] == ["-m", "mcp_servers.odds"]
    assert cfg["odds"]["env"] == {"DB_PATH": "x.duckdb"}


def test_tool_calls_attributed_to_agent(tmp_path):
    db = str(tmp_path / "t.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q?")
    log.tool_started("a", "mcp__model__scan_slate", {})
    log.tool_started("b", "mcp__context__get_game_context", {}, agent="context_analyst")
    log.tool_finished(run_id, "a", None)
    log.tool_finished(run_id, "b", None)
    got = connect(db).execute("SELECT tool, agent FROM tool_calls ORDER BY tool").fetchall()
    assert got == [
        ("mcp__context__get_game_context", "context_analyst"),
        ("mcp__model__scan_slate", "orchestrator"),
    ]


def test_subagents_only_get_their_own_servers():
    from agents.orchestrator import ORCHESTRATOR_TOOLS, SUBAGENTS

    assert set(SUBAGENTS) == {"market_analyst", "exchange_analyst", "model_analyst", "stats_analyst",
                          "context_analyst"}
    assert SUBAGENTS["context_analyst"].tools == ["mcp__context__*"]
    assert not any("odds" in t or "context" in t for t in ORCHESTRATOR_TOOLS)
    assert SUBAGENTS["exchange_analyst"].tools == ["mcp__exchanges__*"]
    assert SUBAGENTS["stats_analyst"].tools == ["mcp__stats__*"]
    assert SUBAGENTS["model_analyst"].tools == ["mcp__model__*"]


def test_token_usage_reads_the_result_usage_dict():
    from agents.orchestrator import token_usage

    assert token_usage({"input_tokens": 120, "output_tokens": 30, "cache_read_input_tokens": 5}) == (120, 30)
    assert token_usage(None) == (None, None)
    per_model = {
        "a": {"inputTokens": 10, "outputTokens": 4, "cacheReadInputTokens": 100, "cacheCreationInputTokens": 20},
        "b": {"inputTokens": 1, "outputTokens": 2, "cacheReadInputTokens": 0, "cacheCreationInputTokens": 0},
    }
    assert token_usage({"input_tokens": 1, "output_tokens": 1}, per_model) == (131, 6)
    assert token_usage({}) == (None, None)


def test_finish_run_stores_tokens(tmp_path):
    db = str(tmp_path / "t.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q?")
    log.finish_run(run_id, "ok", "answer", 120, 30)
    conn = connect(db)
    assert conn.execute("SELECT input_tokens, output_tokens FROM agent_runs").fetchall() == [(120, 30)]
