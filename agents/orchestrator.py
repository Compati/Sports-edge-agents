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

SERVERS = ("stats", "odds", "exchanges", "model", "context", "memory")

_NUMBERS_RULE = (
    "Every number you report must come from a tool result in this conversation; never guess. "
    "Tool arguments go under a \"request\" key. Report facts and ids exactly as returned (doc_ids, "
    "game_ids, prices). Be brief: findings only, no recommendations to bet."
)

# Two specialists that really decide something. The numeric ones (sportsbook prices, exchanges, the model, rest
# and form) used to be agents too, but all they did was call a tool and restate its numbers, so they are now tools
# the orchestrator calls itself (plus `get_game_evidence`, which packs them into one row per game). What is left
# needs judgment code cannot supply: reading injury/news text, and arguing against the market favourite. Each
# returns JSON that the orchestrator copies into its structured answer and that CODE then checks against the
# run's own tool results (agents/analysis.py). Tool calls are attributed to them in the decision log via the
# hook's agent_type.
SUBAGENTS: dict[str, AgentDefinition] = {
    "context_analyst": AgentDefinition(
        description="Reads injury reports and news for each game and judges whether they change how far the "
        "market favourite can be trusted. Returns a structured verdict per game.",
        prompt=f"You are the context analyst. For each game you are given (the task names each game's market "
        f"favourite), call get_game_context for it and decide whether the injury reports and news change how "
        f"much the market favourite should be trusted.\n"
        f"Reply with ONLY a JSON object, no other text: {{\"verdicts\": [{{\"game_id\": str, "
        f"\"home_impact\": \"none\"|\"minor\"|\"major\", \"away_impact\": \"none\"|\"minor\"|\"major\", "
        f"\"key_players\": [{{\"name\": str, \"team\": str, \"position\": str, \"status\": \"out\"|\"doubtful\"|"
        f"\"questionable\"|\"returning\"|\"other\", \"doc_id\": str}}], \"favours\": \"home\"|\"away\"|\"neither\", "
        f"\"confidence_delta\": int from -3 to 1, \"flip_plausible\": bool, \"unknowns\": [str], "
        f"\"doc_ids\": [str], \"rationale\": str}}]}}.\n"
        f"Rules: 'major' means a starting quarterback, or several starters, Out or Doubtful. confidence_delta is how "
        f"you would move confidence in the MARKET FAVOURITE: negative when the favourite is hurt, 0 when nothing "
        f"changes, +1 at most and only when the underdog is hurt. flip_plausible is true only when the favourite's "
        f"starting quarterback is out and the backup is not already established. A key player counts only if a "
        f"retrieved document names them: copy the name exactly as the document writes it and cite its doc_id. A "
        f"backup who has already been starting is not new news. When no document is returned, or one is silent "
        f"about a position, do not guess: use 'none' and say what you could not tell under unknowns. Never state an "
        f"injury a document does not state. {_NUMBERS_RULE}",
        tools=["mcp__context__*"],
        maxTurns=8,
    ),
    "skeptic": AgentDefinition(
        description="Argues the market favourite is wrong or too confident, using its own counter-evidence. "
        "May answer that it found no credible objection.",
        prompt=f"You are the skeptic. The market baseline says each game's favourite is more likely to win than "
        f"not, at the probability you are given. Your only job is to find the strongest evidence that it is wrong "
        f"or that its confidence is too high, and to be honest when there is none.\n"
        f"Gather your own evidence with the tools: get_game_context (injuries and news), "
        f"compare_exchanges_to_books (do Kalshi or Polymarket disagree with the books), get_line_history (has the "
        f"price moved, and which way), get_rest_days and get_team_games (rest, recent form).\n"
        f"Reply with ONLY a JSON object, no other text: {{\"objections\": [{{\"game_id\": str, \"claim\": str, "
        f"\"kind\": \"injury\"|\"market_gap\"|\"form\"|\"rest\"|\"line_move\"|\"overconfidence\"|\"other\", "
        f"\"severity\": \"low\"|\"medium\"|\"high\", \"evidence_ids\": [str]}}]}}.\n"
        f"Rules: at most two objections per game, strongest first; a game with no credible objection simply has "
        f"none in the list. Every objection needs evidence_ids: the doc_id of each document you rely on, and for "
        f"numeric evidence the name of the tool that returned it (e.g. \"get_rest_days\", \"get_line_history\", "
        f"\"compare_exchanges_to_books\", \"get_team_games\") which you actually called. 'high' means it should "
        f"change the pick or cut confidence by two or more levels; 'low' is a footnote. Do not argue for a pick "
        f"or a bet; do not invent evidence; a vague worry with no evidence is not an objection. {_NUMBERS_RULE}",
        tools=["mcp__context__*", "mcp__exchanges__*", "mcp__stats__*", "mcp__odds__*"],
        maxTurns=12,
    ),
}
# What the orchestrator calls itself. It cannot read injury/news documents (context_analyst does).
ORCHESTRATOR_TOOLS = [
    "Agent",
    "mcp__model__scan_slate",
    "mcp__model__get_data_freshness",
    "mcp__model__get_game_evidence",
    "mcp__model__backtest",
    "mcp__odds__get_current_odds",
    "mcp__odds__get_line_history",
    "mcp__exchanges__compare_exchanges_to_books",
    "mcp__stats__get_rest_days",
    "mcp__stats__get_team_games",
]
DEFAULT_MODEL = "claude-sonnet-5-5"
MODEL = DEFAULT_MODEL  # kept for imports; use get_model() so SEA_MODEL is honoured


# Choices offered in the app: label -> model id.
MODEL_CHOICES = {"Sonnet 5.5 (default)": DEFAULT_MODEL, "Haiku 5.5 (faster, cheaper)": "claude-haiku-5-5"}


def get_model(override: str | None = None) -> str:
    """Orchestrator model: the override, else SEA_MODEL (alias like "opus"/"sonnet"/"haiku" or a full id), else the default."""
    return (override or "").strip() or os.environ.get("SEA_MODEL", "").strip() or DEFAULT_MODEL


def get_subagents(override: str | None = None) -> dict[str, AgentDefinition]:
    """The specialists. SEA_SUBAGENT_MODEL sets their model (e.g. "haiku" to cut cost); unset they inherit the orchestrator's."""
    import dataclasses

    sub = (override or "").strip() or os.environ.get("SEA_SUBAGENT_MODEL", "").strip()
    if not sub:
        return SUBAGENTS
    return {k: dataclasses.replace(v, model=sub) for k, v in SUBAGENTS.items()}

SYSTEM_PROMPT = f"""You are the analyst behind a market-anchored NFL betting tool.
The market's no-vig probability (fair_p) is the best estimate we have. Testing on 2020-2025 showed
that where our model disagrees with the market, the market is right: model-vs-market gaps carry no
information. So the model is a second opinion, and a pick is only a price that beats the market's
own consensus (line shopping), never a bet that the model out-predicts the line.
You call the data tools yourself: scan_slate, get_data_freshness, get_game_evidence (one compact row per game:
the baseline, every source, form, rest and line movement), backtest, get_current_odds and get_line_history,
compare_exchanges_to_books, get_rest_days and get_team_games. Two specialist agents, reached with the Agent
tool, do the judging you should not: context_analyst reads the injury reports and news (you cannot read
documents yourself) and skeptic argues against the picks you are about to make. Delegate to both in
parallel when you can, then combine their findings.
Rules:
- Every number you state must come from a tool result in this conversation. Never guess or recall.
- Tool arguments go under a "request" key.
- Before you trust a slate, call get_data_freshness for that season and week. If odds_stale is true, or a
  source is missing or stale, say so first in the summary and in caveats, with the ages it returned: a
  single book (n_books=1) or no tiers can mean the database is out of date, not that the market is thin. Do
  not treat a tier as current when odds_stale is true, and say the data should be refreshed
  (python -m data.collect import, then python -m data.refresh) before anyone acts. Never say data is fresh
  unless the tool said so.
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
- Call backtest (2020-2025) once and put the model's log loss next to market_log_loss in caveats; if
  the model is worse than the market, say so.
- Exchanges (compare_exchanges_to_books) are a second, independent view of the market: mention them when they
  disagree with the books by 5+ points. They never change a tier, which comes from the sportsbook prices alone.
- Delegate once to context_analyst with the game_ids you discuss and each game's market favourite. It returns
  JSON verdicts. State what they say (especially a quarterback or other key player Out/Doubtful) and copy the
  doc_ids you used into context_doc_ids. Use them to explain a model disagreement, never to override the market.
  Never state an injury a document does not state.
- Before you finalize, delegate once to skeptic with every pick you drafted (game_id, side, price, fair_p). It
  returns JSON objections, each citing evidence. For each one, put a line in caveats starting "Skeptic:" with the
  claim and whether you accept it and why. An objection with severity high that you accept means you drop the
  pick or call it lean and say why. If it found none, say so.
- result_source 'fixture' means synthetic data (say so); 'cache' means real stored data; 'computed' is plain math on given inputs.
- Recommend only; never place bets. End the answer with: {DISCLAIMER}"""


def explain_failure(exc: Exception) -> str:
    """The error text, with a plain-language hint when it is really a missing or invalid API key. The SDK says
    'Not logged in · Please run /login', which sends people to a login that an API-key setup does not use."""
    text = str(exc)
    low = text.lower()
    if "not logged in" in low or "invalid api key" in low or "authentication" in low:
        return f"{text} (the API key is missing or invalid: set ANTHROPIC_API_KEY in .env, or in the host's secrets)"
    return text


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


def model_usage_json(model_usage: dict[str, Any] | None) -> str | None:
    """Per-model usage (tokens, cache, cost) for a run, as JSON. None when the SDK reported none."""
    return json.dumps(model_usage, default=str) if model_usage else None


def token_usage(
    usage: dict[str, Any] | None, model_usage: dict[str, Any] | None = None
) -> tuple[int | None, int | None]:
    """(input, output) tokens for a whole run, sub-agents included.

    `model_usage` (per model, camelCase) is the full total; input counts cached reads and writes too,
    because `usage["input_tokens"]` alone is only the uncached remainder. Falls back to `usage`.
    """
    if model_usage:
        inp = sum(m.get("inputTokens", 0) + m.get("cacheReadInputTokens", 0)
                  + m.get("cacheCreationInputTokens", 0) for m in model_usage.values())
        return inp, sum(m.get("outputTokens", 0) for m in model_usage.values())
    if not usage:
        return None, None
    return usage.get("input_tokens"), usage.get("output_tokens")


# The SDK's own tools the orchestrator always needs: delegation and the structured final answer.
ALWAYS_ALLOWED = ("Agent", "Task", "StructuredOutput")


def logging_hooks(
    log: DecisionLog, run_id: str, orchestrator_tools: list[str] | None = None
) -> dict[str, list[HookMatcher]]:
    """SDK hooks that write every tool call (and the agent that made it) to the decision log.

    With `orchestrator_tools`, the orchestrator itself may call only those tools (plus delegation); a
    call to anything else is denied and logged as an error, so it has to delegate to the specialist that
    owns the tool. (Session-level MCP servers are otherwise visible to every agent.)
    """

    async def pre(inp: dict, tool_use_id: str | None, _ctx: Any) -> dict:
        agent = inp.get("agent_type") or "orchestrator"
        log.tool_started(tool_use_id or "", inp["tool_name"], inp.get("tool_input"), agent=agent)
        if (orchestrator_tools is not None and agent == "orchestrator"
                and inp["tool_name"] not in (*orchestrator_tools, *ALWAYS_ALLOWED)):
            reason = (f"The orchestrator may not call {inp['tool_name']} itself: delegate to the "
                      "specialist agent that owns it (Agent tool).")
            log.tool_finished(run_id, tool_use_id or "", None, error=reason)
            return {"hookSpecificOutput": {"hookEventName": "PreToolUse", "permissionDecision": "deny",
                                           "permissionDecisionReason": reason}}
        return {}

    async def post(inp: dict, tool_use_id: str | None, _ctx: Any) -> dict:
        log.tool_finished(run_id, tool_use_id or "", inp.get("tool_response"))
        return {}

    async def post_fail(inp: dict, tool_use_id: str | None, _ctx: Any) -> dict:
        log.tool_finished(run_id, tool_use_id or "", None, error=str(inp.get("error")))
        return {}

    return {
        "PreToolUse": [HookMatcher(hooks=[pre])],
        "PostToolUse": [HookMatcher(hooks=[post])],
        "PostToolUseFailure": [HookMatcher(hooks=[post_fail])],
    }


async def collect(
    question: str, options: ClaudeAgentOptions, log: DecisionLog, run_id: str
) -> tuple[Any, str, str, int | None, int | None]:
    """Run one SDK query and close the run in the log. Returns (structured output or None, final text,
    'ok' | 'error', input tokens, output tokens)."""
    structured, text, status = None, "", "error"
    input_tokens = output_tokens = total_cost_usd = usage_json = None
    try:
        async for msg in query(prompt=question, options=options):
            if isinstance(msg, AssistantMessage):
                text = "".join(b.text for b in msg.content if isinstance(b, TextBlock)) or text
            elif isinstance(msg, ResultMessage):
                status = "error" if msg.is_error else "ok"
                text = msg.result or text
                if msg.structured_output is not None:
                    structured = msg.structured_output
                input_tokens, output_tokens = token_usage(msg.usage, msg.model_usage)
                total_cost_usd = msg.total_cost_usd
                usage_json = model_usage_json(msg.model_usage)
    finally:
        log.finish_run(run_id, status, text, input_tokens, output_tokens, total_cost_usd, usage_json)
    return structured, text, status, input_tokens, output_tokens


async def run(
    question: str, db_path: str | None = None, max_turns: int = 20, model: str | None = None
) -> OrchestratorAnswer:
    """Answer one question; picks are guardrail-checked and stored. DEMO_MODE=1 replays a recording."""
    from agents import demo

    if demo.is_demo():
        return demo.replay(db_path or demo.DEMO_DB)
    db_path = db_path or os.environ.get("DB_PATH")
    log = DecisionLog(db_path)
    run_id = log.start_run(question)

    options = ClaudeAgentOptions(
        model=get_model(model),
        system_prompt=SYSTEM_PROMPT,
        mcp_servers=mcp_config(db_path),
        agents=get_subagents(model),
        allowed_tools=[*ORCHESTRATOR_TOOLS, *(t for a in SUBAGENTS.values() for t in a.tools)],
        tools=["Agent"],  # no built-in file/shell tools except delegation
        max_turns=max_turns,
        output_format={"type": "json_schema", "schema": DraftAnswer.model_json_schema()},
        hooks=logging_hooks(log, run_id),
    )
    structured, text, *_ = await collect(question, options, log, run_id)
    draft = DraftAnswer.model_validate(structured) if structured is not None else None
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
