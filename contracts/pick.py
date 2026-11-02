"""The final flagged bet. Mirrors the `picks` table."""
from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field, model_validator

from contracts.odds import expected_value
from contracts.tiers import FLOOR, Tier
from contracts.types import LINE_MARKETS, MARKET_SIDES, Market, Side

TOLERANCE = 1e-4


class Pick(BaseModel):
    pick_id: str | None = None  # assigned when stored
    run_id: str
    game_id: str
    market: Market
    side: Side
    line: float | None = None
    price_american: int
    # The probability the system stands behind: the market-anchored estimate (model/anchor.py),
    # not the raw model output. The column name is kept for the database.
    model_p: float = Field(gt=0, lt=1)
    fair_p: float = Field(gt=0, lt=1)
    edge: float
    ev: float
    threshold: float
    tier: Tier = "strong"  # confidence, set in code from EV and book count (contracts/tiers.py)
    reasoning: str = Field(min_length=1)
    context_doc_ids: list[str] = Field(default_factory=list)
    # Every number in the pick must trace to a logged tool call; the guardrail enforces this.
    trace_call_ids: list[str] = Field(min_length=1)
    model_version: str
    created_at: datetime
    is_synthetic: bool = False

    @model_validator(mode="after")
    def _consistent(self) -> Pick:
        if self.side not in MARKET_SIDES[self.market]:
            raise ValueError(f"side '{self.side}' is not valid for market '{self.market}'")
        if self.market in LINE_MARKETS and self.line is None:
            raise ValueError(f"market '{self.market}' requires a line")
        if self.market == Market.MONEYLINE and self.line is not None:
            raise ValueError("moneyline picks must not have a line")
        if abs(self.edge - (self.model_p - self.fair_p)) > TOLERANCE:
            raise ValueError("edge must equal model_p - fair_p")
        expected = expected_value(self.model_p, self.price_american)  # also validates the price
        if abs(self.ev - expected) > TOLERANCE:
            raise ValueError(f"ev {self.ev} does not match model_p/price (expected {expected:.4f})")
        if self.ev < self.threshold:
            raise ValueError("a pick must clear its EV threshold")
        if self.threshold < FLOOR[self.tier]:
            raise ValueError(f"a {self.tier} pick must clear EV {FLOOR[self.tier]:.0%}")
        return self
