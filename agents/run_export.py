"""Export one logged run (question, answer, every tool call, picks) as a JSON-ready dict.

The hosted app keeps its database on the host's disk, which a restart or redeploy wipes. This lets the owner
download a run before that happens, for the incident log or the presentation.
"""
from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any

from data.db import connect


def _parse(value: Any) -> Any:
    """JSON columns come back from DuckDB as text; nest them as real JSON when they parse. Some are encoded twice
    (a JSON string that holds JSON), so keep unwrapping while the result is still text that parses."""
    for _ in range(3):
        if not isinstance(value, str):
            break
        try:
            value = json.loads(value)
        except ValueError:
            break
    return value


def _unwrap(value: Any) -> Any:
    """A tool result is logged as MCP content blocks ([{"type": "text", "text": "<json>"}]): show the JSON itself."""
    if isinstance(value, list) and value and all(isinstance(b, dict) and b.get("type") == "text" for b in value):
        texts = [_parse(b.get("text")) for b in value]
        return texts[0] if len(texts) == 1 else texts
    return value


def _rows(conn, sql: str, params: list) -> list[dict]:
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def export_run(db_path: str, run_id: str) -> dict[str, Any]:
    """Everything logged for `run_id`. Raises ValueError for an unknown run."""
    conn = connect(db_path, read_only=True)
    try:
        runs = _rows(conn, "SELECT * FROM agent_runs WHERE run_id = ?", [run_id])
        if not runs:
            raise ValueError(f"Unknown run_id '{run_id}'")
        calls = _rows(conn, "SELECT * FROM tool_calls WHERE run_id = ? ORDER BY called_at", [run_id])
        picks = _rows(conn, "SELECT * FROM picks WHERE run_id = ? ORDER BY ev DESC", [run_id])
    finally:
        conn.close()
    run = runs[0]
    for key in ("final_answer", "plan", "model_usage"):
        run[key] = _parse(run.get(key))
    for call in calls:
        call["args"], call["result"] = _parse(call.get("args")), _unwrap(_parse(call.get("result")))
    for pick in picks:
        pick["trace_call_ids"] = _parse(pick.get("trace_call_ids"))
    return {
        "exported_at": datetime.now(UTC).isoformat(),
        "run": run,
        "n_tool_calls": len(calls),
        "tool_calls": calls,
        "picks": picks,
    }


def export_json(db_path: str, run_id: str) -> str:
    return json.dumps(export_run(db_path, run_id), indent=1, default=str)
