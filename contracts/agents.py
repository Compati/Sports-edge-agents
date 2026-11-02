"""The orchestrator's final answer. (Sub-agent hand-offs are Agent SDK delegations, logged per call.)"""
from __future__ import annotations

from pydantic import BaseModel, Field

from contracts.pick import Pick

DISCLAIMER = (
    "Recommendations only. This system never places bets. Keep any stake to 1-2% of a bankroll. "
    "If betting stops being fun, 1-800-GAMBLER is a free US helpline."
)


class OrchestratorAnswer(BaseModel):
    """What the app shows the user."""

    run_id: str
    question: str
    picks: list[Pick] = Field(default_factory=list)  # ranked, best EV first
    summary: str
    caveats: list[str] = Field(default_factory=list)  # e.g. "model has no proven edge"
    demo_mode: bool = False
    disclaimer: str = DISCLAIMER
