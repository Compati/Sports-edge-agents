"""Market-anchored estimates: the market's no-vig probability is the base, the model is a second opinion.

Why (see NOTES.md, "Investigation: are the big model-vs-market gaps value or error?", reproducible
with `python -m model.gap_analysis`): over 2020-2025 the model's disagreements with the closing line
carried no information. Outcomes followed the market in every size of gap, shrinking the model toward
the market only helped as the weight on the model went to zero, and no feature explained outcomes
beyond the price. So the system's probability is the market's, and a "pick" can only come from a
price that beats the market's own consensus, i.e. line shopping, not from out-predicting the line.

`MODEL_WEIGHT` is how much of the model-minus-market gap is added to the market probability. Raise it
only if `model.gap_analysis` shows a model adding information beyond the price.
"""
from __future__ import annotations

MODEL_WEIGHT = 0.0
AGREE_GAP = 0.03  # |model - market| below this counts as agreement
LATE_SEASON_WEEK = 17  # from this week on (and in the playoffs) teams rest starters or have clinched

AGREES = "agrees"
DISAGREES = "model_disagrees"  # history says the market is right in these cases
LATE_SEASON = "late_season_model_unreliable"  # the market prices rest/clinch situations; the model cannot


def estimate(market_p: float, model_p: float, weight: float = MODEL_WEIGHT) -> float:
    """The system's probability for a side: market plus `weight` times the disagreement."""
    return market_p + weight * (model_p - market_p)


def assessment(market_p: float, model_p: float, week: int, game_type: str) -> str:
    """How much to trust the model's view of a game relative to the market."""
    if week >= LATE_SEASON_WEEK or game_type != "REG":
        return LATE_SEASON
    return AGREES if abs(model_p - market_p) < AGREE_GAP else DISAGREES
