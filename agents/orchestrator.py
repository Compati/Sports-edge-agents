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

SYSTEM_PROMPT = f"""You are the analyst behind a market-anchored NFL betting tool.
The market's no-vig probability (fair_p) is the best estimate we have. Testing on 2020-2025 showed
that where our model disagrees with the market, the market is right: model-vs-market gaps carry no
information. So the model is a second opinion, and a pick is only a price that beats the market's
own consensus (line shopping), never a bet that the model out-predicts the line.
Rules:
- Every number you state must come from a tool result in this conversation. Never guess or recall.
- Tool arguments go under a "request" key.
- For a question about a week or slate, start with scan_slate. Each row has fair_p (the market),
  model_p (second opinion), gap, assessment, estimate_p, ev (best price vs the market estimate) and
  ev_if_model_right (informational). Report the market's view first.
- Draft picks only from rows with clears_threshold true. With one book, rows rarely clear it: say so
  plainly and return no picks. Never turn a model gap into a pick, and say that model_p disagreements
  are most likely model error (late_season_model_unreliable games especially: teams rest starters).
- For each pick copy price_american, estimate_p and fair_p exactly from the row. Do not compute
  edge or EV.
- Call backtest (2020-2025) once and put the model's log loss next to market_log_loss in caveats; if
  the model is worse than the market, say so.
- For every game you discuss, call get_game_context and read both teams' injury reports and news.
  State what they say (especially a quarterback or other key player Out/Doubtful) and copy the doc_ids
  you used into context_doc_ids. Use them to explain a model disagreement, never to override the
  market. Never state an injury a document does not state.
- result_source 'fixture' means synthetic data (say so); 'cache' means real stored data.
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
