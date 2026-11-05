"""Minimal orchestrator: one Claude Agent SDK session wired to the stats, odds and model servers.

Every tool call is written to the decision log through SDK hooks. Specialist sub-agents (market, model,
context) are defined in SUBAGENTS; the log attributes each call to the agent that made it.

Run:  python -m agents.orchestrator "Which Week 18 games have the best moneyline value?"
"""
from __future__ import annotations

import asyncio
import json
import os
import sys
from typing import Any

from claude_agent_sdk import (
    AgentDefinition,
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

_NUMBERS_RULE = (
    "Every number you report must come from a tool result in this conversation; never guess. "
    "Tool arguments go under a \"request\" key. Report facts and ids exactly as returned (doc_ids, "
    "game_ids, prices). Be brief: findings only, no recommendations to bet."
)

# Specialist sub-agents. The orchestrator delegates with the Agent tool; each specialist only sees
# its own tool server(s). Tool calls are attributed to them in the decision log via the hook's
# agent_type.
SUBAGENTS: dict[str, AgentDefinition] = {
    "market_analyst": AgentDefinition(
        description="Reads prices: current odds per book, line history, implied probabilities.",
        prompt=f"You are the market analyst. Use the odds tools to report current prices and line "
        f"movement for the games you are asked about. {_NUMBERS_RULE}",
        tools=["mcp__odds__*"],
    ),
    "model_analyst": AgentDefinition(
        description="Runs the win-probability model: per-game predictions, backtest, model info.",
        prompt=f"You are the model analyst. Use the model tools to report the model's probability "
        f"and its track record versus the market. Call backtest exactly once and report model log "
        f"loss next to market_log_loss. The model is a second opinion, not an edge. {_NUMBERS_RULE}",
        tools=["mcp__model__*"],
        maxTurns=6,
    ),
    "stats_analyst": AgentDefinition(
        description="Season and recent form: team game results, player logs and rest days.",
        prompt=f"You are the stats analyst. For the games you are given, report each team's rest "
        f"days and its last 3-5 results, and player logs only if asked. Your job is to explain why "
        f"the model might disagree with the market, never to override the market or suggest a bet. "
        f"{_NUMBERS_RULE}",
        tools=["mcp__stats__*"],
        maxTurns=8,
    ),
    "context_analyst": AgentDefinition(
        description="Reads injury reports and news for the teams in a game.",
        prompt=f"You are the context analyst. For each game you are given, call get_game_context "
        f"and summarize what both teams' injury reports and news state, especially a quarterback or "
        f"other key player Out/Doubtful. Never state an injury a document does not state. Return "
        f"the doc_ids you used. {_NUMBERS_RULE}",
        tools=["mcp__context__*"],
    ),
}
ORCHESTRATOR_TOOLS = ["Agent", "mcp__model__scan_slate"]
MODEL = "claude-sonnet-5-5"

SYSTEM_PROMPT = f"""You are the analyst behind a market-anchored NFL betting tool.
The market's no-vig probability (fair_p) is the best estimate we have. Testing on 2020-2025 showed
that where our model disagrees with the market, the market is right: model-vs-market gaps carry no
information. So the model is a second opinion, and a pick is only a price that beats the market's
own consensus (line shopping), never a bet that the model out-predicts the line.
You are the orchestrator of four specialists you reach with the Agent tool: market_analyst (prices
and line history), model_analyst (model predictions, backtest), stats_analyst (rest days and recent
results) and context_analyst (injuries and news). Call scan_slate yourself first, then delegate: context_analyst for every game you
discuss, model_analyst for the backtest, stats_analyst (required for every game where the model disagrees with the
market by a notable gap: ask for rest days and recent results, to explain the gap, never to override it), market_analyst when you need line history or other books.
Delegate in parallel when you can, then combine their findings. You cannot call their tools yourself.
Rules:
- Every number you state must come from a tool result in this conversation. Never guess or recall.
- Tool arguments go under a "request" key.
- For a question about a week or slate, start with scan_slate. Each row has fair_p (the market),
  model_p (second opinion), gap, assessment, estimate_p, ev (best price vs the market estimate) and
  ev_if_model_right (informational). Report the market's view first.
- Draft a pick for every row whose tier is "strong" or "lean" (rows with tier null are not picks), up
  to about five, best first. Tiers are set by the tool, never by you: strong = EV 3%+ on a consensus
  of at least 3 books; lean = a smaller (1-3%) edge or a thin consensus, so less confidence. Copy the
  tier exactly. For a lean pick say plainly why it is less certain (small edge, few books, one book
  alone offering the price). If no row has a tier, say so and return no picks. Never turn a model
  gap into a pick, and say that model_p disagreements are most likely model error
  (late_season_model_unreliable games especially: teams rest starters).
- For each pick copy tier, price_american, estimate_p and fair_p exactly from the row. Do not compute
  edge or EV.
- Have model_analyst call backtest (2020-2025) once and put the model's log loss next to market_log_loss in caveats; if
  the model is worse than the market, say so.
- For every game you discuss, have context_analyst read both teams' injury reports and news.
  State what they say (especially a quarterback or other key player Out/Doubtful) and copy the doc_ids
  you used into context_doc_ids. Use them to explain a model disagreement, never to override the
  market. Never state an injury a document does not state.
- result_source 'fixture' means synthetic data (say so); 'cache' means real stored data; 'computed' is plain math on given inputs.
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


def model_usage_json(msg: ResultMessage) -> str | None:
    """Per-model usage (tokens, cache, cost) for the run, as JSON. None when the SDK reported none."""
    return json.dumps(msg.model_usage, default=str) if msg.model_usage else None


def token_counts(msg: ResultMessage) -> tuple[int, int]:
    """Input and output tokens for the whole session. The SDK passes usage as plain dicts:
    snake_case in `usage`, camelCase per model in `model_usage`. Falls back to the per-model sums."""
    usage = msg.usage or {}
    if usage.get("input_tokens") is not None or usage.get("output_tokens") is not None:
        return int(usage.get("input_tokens") or 0), int(usage.get("output_tokens") or 0)
    per_model = list((msg.model_usage or {}).values())
    return (sum(int(m.get("inputTokens", 0)) for m in per_model),
            sum(int(m.get("outputTokens", 0)) for m in per_model))


async def run(
    question: str, db_path: str | None = None, max_turns: int = 20
) -> OrchestratorAnswer:
    """Answer one question; picks are guardrail-checked and stored. DEMO_MODE=1 replays a recording."""
    from agents import demo

    if demo.is_demo():
        return demo.replay(db_path or demo.DEMO_DB)
    db_path = db_path or os.environ.get("DB_PATH")
    log = DecisionLog(db_path)
    run_id = log.start_run(question)

    async def pre(inp: dict, tool_use_id: str | None, _ctx: Any) -> dict:
        log.tool_started(
            tool_use_id or "", inp["tool_name"], inp.get("tool_input"),
            agent=inp.get("agent_type") or "orchestrator",
        )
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
        agents=SUBAGENTS,
        allowed_tools=[*ORCHESTRATOR_TOOLS, *(t for a in SUBAGENTS.values() for t in a.tools)],
        tools=["Agent"],  # no built-in file/shell tools except delegation
        max_turns=max_turns,
        output_format={"type": "json_schema", "schema": DraftAnswer.model_json_schema()},
        hooks={
            "PreToolUse": [HookMatcher(hooks=[pre])],
            "PostToolUse": [HookMatcher(hooks=[post])],
            "PostToolUseFailure": [HookMatcher(hooks=[post_fail])],
        },
    )
    draft, text, status = None, "", "error"
    input_tokens, output_tokens = 0, 0
    total_cost_usd, usage_json = None, None
    try:
        async for msg in query(prompt=question, options=options):
            if isinstance(msg, AssistantMessage):
                text = "".join(b.text for b in msg.content if isinstance(b, TextBlock)) or text
            elif isinstance(msg, ResultMessage):
                status = "error" if msg.is_error else "ok"
                text = msg.result or text
                if msg.structured_output is not None:
                    draft = DraftAnswer.model_validate(msg.structured_output)
                # Session totals come once, on the result; summing per-message usage would double count.
                input_tokens, output_tokens = token_counts(msg)
                total_cost_usd = msg.total_cost_usd
                usage_json = model_usage_json(msg)
    finally:
        log.finish_run(run_id, status, text, input_tokens or None, output_tokens or None,
                       total_cost_usd, usage_json)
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
