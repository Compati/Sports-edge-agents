import json

import duckdb
from claude_agent_sdk import ResultMessage

from agents.decision_log import DecisionLog
from agents.orchestrator import model_usage_json


def result(**fields) -> ResultMessage:
    base = {"subtype": "success", "duration_ms": 1, "duration_api_ms": 1, "is_error": False,
            "num_turns": 1, "session_id": "s"}
    return ResultMessage(**{**base, **fields})


def test_model_usage_json_keeps_each_model():
    usage = {"claude-sonnet-5-5": {"inputTokens": 10, "costUSD": 0.02}}
    assert json.loads(model_usage_json(result(model_usage=usage).model_usage)) == usage
    assert model_usage_json(result().model_usage) is None


def test_cost_and_model_usage_are_stored(tmp_path):
    db = str(tmp_path / "log.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q")
    usage = json.dumps({"claude-sonnet-5-5": {"inputTokens": 10, "outputTokens": 5, "costUSD": 0.0123}})
    log.finish_run(run_id, "ok", "done", 10, 5, 0.0123, usage)
    conn = duckdb.connect(db, read_only=True)
    row = conn.execute("SELECT total_cost_usd, model_usage FROM agent_runs WHERE run_id = ?", [run_id]).fetchone()
    conn.close()
    assert row == (0.0123, usage)
