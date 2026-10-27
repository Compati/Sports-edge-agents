"""Agent hand-off contract: orchestrator <-> sub-agents, and the final answer."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field

from contracts.pick import Pick
from contracts.types import AgentName

DISCLAIMER = (
    "Recommendations only. This system never places bets. Keep any stake to 1-2% of a bankroll. "
    "If betting stops being fun, 1-800-GAMBLER is a free US helpline."
)


class AgentRequest(BaseModel):
    """Orchestrator -> sub-agent."""

    run_id: str
    agent: AgentName
    task: str  # plain-language instruction
    params: dict[str, Any] = Field(default_factory=dict)  # e.g. {"game_ids": [...], "season": 2024}


class AgentResponse(BaseModel):
    """Sub-agent -> orchestrator.

    `summary` is prose for the orchestrator. Any figure the orchestrator reuses must come from
    `data` and be backed by `tool_call_ids`; the guardrail rejects numbers without a trace.
    """

    run_id: str
    agent: AgentName
    status: Literal["ok", "partial", "error"]
    summary: str
    data: dict[str, Any] = Field(default_factory=dict)
    tool_call_ids: list[str] = Field(default_factory=list)
    error: str | None = None


class OrchestratorAnswer(BaseModel):
    """What the app shows the user."""

    run_id: str
    question: str
    picks: list[Pick] = Field(default_factory=list)  # ranked, best EV first
    summary: str
    caveats: list[str] = Field(default_factory=list)  # e.g. "model has no proven edge"
    demo_mode: bool = False
    disclaimer: str = DISCLAIMER
