"""Decision log: writes agent_runs and tool_calls.

The MCP servers open the database read-only in their own processes, and DuckDB does not allow a
writer and readers on one file at once. So every write here opens a connection, writes, and closes.
"""
from __future__ import annotations

import json
import time
import uuid
from datetime import UTC, datetime
from typing import Any

import duckdb

from data.db import connect, init_schema

# DuckDB lets one process write or many read, never both. The tool servers hold the file open for
# reading, so a write can collide with one; it clears within moments, so retry before giving up.
LOCK_RETRIES = 12
LOCK_WAIT_S = 0.25


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


class DecisionLog:
    def __init__(self, db_path: str | None = None, demo_mode: bool = False):
        self.db_path = db_path
        self.demo_mode = demo_mode
        self._open_calls: dict[str, tuple[datetime, str, Any, str]] = {}

    def _write(self, sql: str, params: list[Any]) -> None:
        for attempt in range(LOCK_RETRIES):
            try:
                conn = connect(self.db_path)
            except duckdb.IOException:
                if attempt == LOCK_RETRIES - 1:
                    raise
                time.sleep(LOCK_WAIT_S * (1 + attempt / 4))
                continue
            try:
                init_schema(conn)
                conn.execute(sql, params)
            finally:
                conn.close()
            return

    def start_run(self, question: str, prompt_version: str = "v0") -> str:
        run_id = uuid.uuid4().hex[:12]
        self._write(
            "INSERT INTO agent_runs (run_id, started_at, question, prompt_version, demo_mode, status)"
            " VALUES (?, ?, ?, ?, ?, 'running')",
            [run_id, _now(), question, prompt_version, self.demo_mode],
        )
        return run_id

    def finish_run(self, run_id: str, status: str, final_answer: str | None,
                   input_tokens: int | None = None, output_tokens: int | None = None,
                   total_cost_usd: float | None = None, model_usage: str | None = None) -> None:
        self._write(
            "UPDATE agent_runs SET finished_at = ?, status = ?, final_answer = ?, input_tokens = ?, output_tokens = ?,"
            " total_cost_usd = ?, model_usage = ? WHERE run_id = ?",
            [_now(), status, final_answer, input_tokens, output_tokens, total_cost_usd, model_usage, run_id],
        )

    def tool_started(
        self, tool_use_id: str, tool: str, args: Any, agent: str = "orchestrator"
    ) -> None:
        self._open_calls[tool_use_id] = (_now(), tool, args, agent)

    def tool_finished(
        self, run_id: str, tool_use_id: str, result: Any, error: str | None = None
    ) -> str | None:
        """Record a finished call; returns its call_id (None if it never started)."""
        started = self._open_calls.pop(tool_use_id, None)
        if started is None:
            return None
        t0, tool, args, agent = started
        latency = int((_now() - t0).total_seconds() * 1000)
        self.record_call(run_id, tool_use_id, agent, tool, json.dumps(args, default=str),
                         json.dumps(result, default=str), latency, error, t0)
        return tool_use_id

    def record_call(
        self, run_id: str, call_id: str, agent: str, tool: str, args: str, result: str,
        latency_ms: int, error: str | None, called_at: datetime,
    ) -> None:
        """Write one finished call (args/result already JSON text). Also used to replay a recording."""
        self._write(
            "INSERT INTO tool_calls (call_id, run_id, agent, tool, args, result, result_source,"
            " latency_ms, error, called_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            [call_id, run_id, agent, tool, args, result, _source(json.loads(result)),
             latency_ms, error, called_at],
        )


def _source(result: Any) -> str | None:
    """Pull `result_source` out of a tool result, if it is JSON that carries one."""
    text = result
    if isinstance(result, list):
        text = " ".join(b.get("text", "") for b in result if isinstance(b, dict))
    if isinstance(text, str):
        try:
            text = json.loads(text)
        except ValueError:
            return None
    if isinstance(text, dict):
        return text.get("result_source")
    return None
