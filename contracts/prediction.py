"""A winner prediction for one game. Mirrors the `game_predictions` table.

The agent chooses the pick and its confidence (1-10). Every probability is copied by code from a logged
predict_slate result and is for the HOME team. The market baseline is stored beside the agent's choice,
so grading can say whether the agent's judgement beat the market.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, model_validator

from contracts.confidence import LEVELS


class Prediction(BaseModel):
    prediction_id: str | None = None  # assigned when stored
    run_id: str
    game_id: str
    season: int
    week: int
    kickoff: datetime | None = None
    pick_side: Literal["home", "away"]
    pick_team: str
    confidence: int = Field(ge=1, le=LEVELS)
    market_side: Literal["home", "away"]
    base_confidence: int = Field(ge=1, le=LEVELS)
    basis: str
    market_home_p: float = Field(gt=0, lt=1)
    book_home_p: float | None = None
    exchange_home_p: float | None = None
    kalshi_home_p: float | None = None
    polymarket_home_p: float | None = None
    model_home_p: float | None = None
    n_books: int = 0
    flags: list[str] = Field(default_factory=list)
    factors: list[str] = Field(default_factory=list)
    reasoning: str = Field(min_length=1)
    context_doc_ids: list[str] = Field(default_factory=list)
    trace_call_ids: list[str] = Field(min_length=1)
    source: Literal["agent", "baseline"] = "agent"
    model_version: str
    created_at: datetime
    is_synthetic: bool = False

    @property
    def flipped(self) -> bool:
        """The agent picked the other team than the market baseline."""
        return self.pick_side != self.market_side

    @model_validator(mode="after")
    def _consistent(self) -> Prediction:
        if (self.flipped or self.confidence != self.base_confidence) and self.source == "agent" \
                and not self.factors:
            raise ValueError("a pick that differs from the market baseline needs stated factors")
        return self
