"""Guardrail: a pick is only accepted if its numbers trace to tool calls logged for the same run.

Checks, per pick:
  1. every trace_call_id is a logged tool call of this run (and did not error);
  2. price_american, model_p and fair_p each appear as a number in the cited results
     (probabilities may also appear as their complement, 1 - p).
Rounding tolerance is ABS_TOL (results may be rounded for display).
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field

from contracts.pick import Pick
from data.db import connect

ABS_TOL = 5e-4
_NUM = re.compile(r"-?\d+(?:\.\d+)?")


@dataclass
class Verdict:
    pick: Pick
    problems: list[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return not self.problems


def numbers_in(text: str) -> list[float]:
    return [float(m) for m in _NUM.findall(text)]


def load_run_calls(db_path: str | None, run_id: str) -> dict[str, dict]:
    conn = connect(db_path, read_only=True)
    try:
        cur = conn.execute(
            "SELECT call_id, tool, result, error, agent FROM tool_calls WHERE run_id = ?", [run_id]
        )
        return {r[0]: {"tool": r[1], "result": r[2] or "", "error": r[3], "agent": r[4]} for r in cur.fetchall()}
    finally:
        conn.close()


def check_pick(pick: Pick, calls: dict[str, dict]) -> Verdict:
    v = Verdict(pick)
    cited = []
    for cid in pick.trace_call_ids:
        call = calls.get(cid)
        if call is None:
            v.problems.append(f"trace_call_id {cid} is not a tool call of run {pick.run_id}")
        elif call["error"]:
            v.problems.append(f"trace_call_id {cid} is a failed call")
        else:
            cited.append(call)
    if v.problems:
        return v
    seen = [n for c in cited for n in numbers_in(c["result"])]
    # A probability for the away/under side is 1 - the figure a tool reports for home/over.
    for name, value in (("model_p", pick.model_p), ("fair_p", pick.fair_p)):
        if not any(abs(n - value) <= ABS_TOL or abs(1 - n - value) <= ABS_TOL for n in seen):
            v.problems.append(f"{name}={value} does not appear in any cited tool result")
    for name, value in (("price_american", pick.price_american),):
        if not any(abs(n - value) <= ABS_TOL for n in seen):
            v.problems.append(f"{name}={value} does not appear in any cited tool result")
    return v


def check_picks(picks: list[Pick], db_path: str | None = None) -> list[Verdict]:
    """Validate picks against the decision log. Raises nothing; inspect Verdict.ok."""
    cache: dict[str, dict[str, dict]] = {}
    out = []
    for p in picks:
        calls = cache.setdefault(p.run_id, load_run_calls(db_path, p.run_id))
        out.append(check_pick(p, calls))
    return out
