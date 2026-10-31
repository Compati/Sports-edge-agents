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
