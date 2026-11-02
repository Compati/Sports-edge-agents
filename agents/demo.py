"""Demo mode: replay a recorded agent run with no model, no network and no data servers.

`record` copies one real run (its question, tool calls and final structured answer) into
`demo/golden_run.json`. `replay` writes that recording into a fresh demo database through the same
DecisionLog, then runs the real pick builder and guardrail over it, so what the demo shows is the
guardrail's actual verdict on logged calls, not a canned screen. The demo database is rebuilt on
every replay.

    python -m agents.demo record --db var/nfl.duckdb --run d9b64ec1a8eb      (once, needs the run)
    python -m agents.demo replay                                            (offline)
"""
from __future__ import annotations

import argparse
import json
import os
from datetime import datetime
from pathlib import Path

from agents.decision_log import DecisionLog
from agents.picks import DraftAnswer, build_picks, store_picks, to_answer
from contracts.agents import OrchestratorAnswer
from data.db import connect

GOLDEN_PATH = Path(__file__).resolve().parent.parent / "demo" / "golden_run.json"
DEMO_DB = "var/demo.duckdb"
PROMPT_VERSION = "demo-replay"


def is_demo() -> bool:
    return os.environ.get("DEMO_MODE") == "1"


def golden_question(path: Path = GOLDEN_PATH) -> str:
    return json.loads(path.read_text(encoding="utf-8"))["question"]


def record(db_path: str, run_id: str, path: Path = GOLDEN_PATH) -> dict:
    conn = connect(db_path, read_only=True)
    try:
        question, final = conn.execute(
            "SELECT question, final_answer FROM agent_runs WHERE run_id = ?", [run_id]).fetchone()
        calls = conn.execute(
            "SELECT call_id, agent, tool, args, result, latency_ms, error, called_at FROM tool_calls"
            " WHERE run_id = ? ORDER BY called_at", [run_id]).fetchall()
    finally:
        conn.close()
    DraftAnswer.model_validate_json(final)  # must be the structured answer
    golden = {
        "recorded_from": run_id,
        "question": question,
        "draft": json.loads(final),
        "tool_calls": [
            {"call_id": c[0], "agent": c[1], "tool": c[2], "args": c[3], "result": c[4],
             "latency_ms": c[5], "error": c[6], "called_at": c[7].isoformat()}
            for c in calls
        ],
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(golden, indent=1), encoding="utf-8")
    return golden


def replay(
    db_path: str = DEMO_DB, golden: dict | None = None, path: Path = GOLDEN_PATH,
) -> OrchestratorAnswer:
    """Rebuild `db_path` from the recording and return the guardrail-checked answer."""
    golden = golden or json.loads(path.read_text(encoding="utf-8"))
    if db_path != ":memory:":
        Path(db_path).unlink(missing_ok=True)
    log = DecisionLog(db_path, demo_mode=True)
    run_id = log.start_run(golden["question"], prompt_version=PROMPT_VERSION)
    for c in golden["tool_calls"]:
        log.record_call(run_id, c["call_id"], c["agent"], c["tool"], c["args"], c["result"],
                        c["latency_ms"], c["error"], datetime.fromisoformat(c["called_at"]))
    draft = DraftAnswer.model_validate(golden["draft"])
    log.finish_run(run_id, "ok", draft.model_dump_json())
    picks, rejected = build_picks(draft, run_id, db_path)
    store_picks(picks, db_path)
    answer = to_answer(golden["question"], run_id, draft, picks, rejected)
    return answer.model_copy(update={"demo_mode": True})


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["record", "replay"])
    ap.add_argument("--db", default=None)
    ap.add_argument("--run", default=None)
    args = ap.parse_args()
    if args.action == "record":
        g = record(args.db, args.run)
        print(f"recorded {len(g['tool_calls'])} calls from run {g['recorded_from']} to {GOLDEN_PATH}")
        return
    ans = replay(args.db or DEMO_DB)
    print(f"[DEMO run {ans.run_id}] {ans.summary[:400]}")
    for p in ans.picks:
        print(f"- {p.game_id} {p.side} @ {p.price_american} EV {p.ev:+.1%}")
    for c in ans.caveats:
        print(f"! {c}")


if __name__ == "__main__":
    main()
