"""Minimal orchestrator: one Claude Agent SDK session wired to the stats, odds and model servers.

Every tool call is written to the decision log through SDK hooks. Sub-agents, the guardrail and
pick extraction come later (see PLAN.md Phase 1).

Run:  python -m agents.orchestrator "Which Week 18 games have the best moneyline value?"
"""
from __future__ import annotations

import asyncio
import os
import sys
from typing import Any

from claude_agent_sdk import (
    AssistantMessage,
    ClaudeAgentOptions,
    HookMatcher,
    ResultMessage,
    TextBlock,
    query,
)

from agents.decision_log import DecisionLog
from agents.picks import DraftAnswer, build_picks, store_picks, to_answer
from contracts.agents import DISCLAIMER, OrchestratorAnswer

SERVERS = ("stats", "odds", "model", "context")
MODEL = "claude-sonnet-5-5"

SYSTEM_PROMPT = f"""You are the orchestrator of a sports-betting edge finder for the NFL.
Use the stats, odds and model tools to compare model win probabilities with no-vig market
probabilities. Rules:
- Every number you state must come from a tool result in this conversation. Never guess or recall.
- Tool arguments go under a "request" key.
- For every pick call get_game_context and read both teams' injury reports. State what they say
  (especially a quarterback or other key player Out/Doubtful) and copy the doc_ids you used into
  context_doc_ids. The model sees injuries only as position-group totals (and the starting QB), so a specific
  key absence the totals understate is a reason to distrust the pick. Never state an injury a document does not state.
- Say plainly when the model shows no edge. result_source 'fixture' means synthetic data (say so); 'cache' means real stored data.
- For a question about a week or slate, start with scan_slate: it ranks every game by EV and each
  row holds every number a pick needs. Draft picks only from rows with clears_threshold true.
- Final output: a summary plus draft picks. For each pick copy price_american, model_p and fair_p
  exactly from tool results; model_p and fair_p are for the side picked (use 1 - p for away/under).
  Only list picks whose EV clears 3%; an empty list is a fine answer. Do not compute edge or EV.
- Before listing any pick, call backtest for the model over 2020-2025 and put its ROI and 95%
  interval in caveats. If the interval's upper end is below 0, state that the model has no
  demonstrated edge and that any flagged pick is more likely noise than value.
- Recommend only; never place bets. End the answer with: {DISCLAIMER}"""


def mcp_config(db_path: str | None) -> dict[str, Any]:
    env = {"DB_PATH": db_path} if db_path else {}
    return {
        name: {
            "type": "stdio",
            "command": sys.executable,
            "args": ["-m", f"mcp_servers.{name}"],
            "env": env,
        }
        for name in SERVERS
    }


async def run(
    question: str, db_path: str | None = None, max_turns: int = 20
) -> OrchestratorAnswer:
    """Answer one question; picks are guardrail-checked and stored."""
    db_path = db_path or os.environ.get("DB_PATH")
    log = DecisionLog(db_path)
    run_id = log.start_run(question)

    async def pre(inp: dict, tool_use_id: str | None, _ctx: Any) -> dict:
        log.tool_started(tool_use_id or "", inp["tool_name"], inp.get("tool_input"))
        return {}

    async def post(inp: dict, tool_use_id: str | None, _ctx: Any) -> dict:
        log.tool_finished(run_id, tool_use_id or "", inp.get("tool_response"))
        return {}

    async def post_fail(inp: dict, tool_use_id: str | None, _ctx: Any) -> dict:
        log.tool_finished(run_id, tool_use_id or "", None, error=str(inp.get("error")))
        return {}

    options = ClaudeAgentOptions(
        model=MODEL,
        system_prompt=SYSTEM_PROMPT,
        mcp_servers=mcp_config(db_path),
        allowed_tools=[f"mcp__{s}__*" for s in SERVERS],
        tools=[],  # no built-in file/shell tools
        max_turns=max_turns,
        output_format={"type": "json_schema", "schema": DraftAnswer.model_json_schema()},
        hooks={
            "PreToolUse": [HookMatcher(hooks=[pre])],
            "PostToolUse": [HookMatcher(hooks=[post])],
            "PostToolUseFailure": [HookMatcher(hooks=[post_fail])],
        },
    )
    draft, text, status = None, "", "error"
    try:
        async for msg in query(prompt=question, options=options):
            if isinstance(msg, AssistantMessage):
                text = "".join(b.text for b in msg.content if isinstance(b, TextBlock)) or text
            elif isinstance(msg, ResultMessage):
                status = "error" if msg.is_error else "ok"
                text = msg.result or text
                if msg.structured_output is not None:
                    draft = DraftAnswer.model_validate(msg.structured_output)
    finally:
        log.finish_run(run_id, status, text)
    if draft is None:
        return OrchestratorAnswer(
            run_id=run_id, question=question, summary=text or "No answer produced.",
            caveats=["No structured output; no picks were recorded."],
        )
    picks, rejected = build_picks(draft, run_id, db_path)
    store_picks(picks, db_path)
    return to_answer(question, run_id, draft, picks, rejected)


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv()
    question = " ".join(sys.argv[1:]) or "Which upcoming games have the best moneyline value?"
    ans = asyncio.run(run(question))
    print(f"[run {ans.run_id}]\n{ans.summary}")
    for p in ans.picks:
        print(
            f"- {p.game_id} {p.market} {p.side} {p.line or ''} @ {p.price_american}  "
            f"EV {p.ev:+.1%}  edge {p.edge:+.1%}\n    {p.reasoning}"
        )
    for c in ans.caveats:
        print(f"! {c}")
    print(ans.disclaimer)


if __name__ == "__main__":
    main()
