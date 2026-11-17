"""The 1-10 confidence scale for a game prediction.

The agent sets its own confidence for its pick. The scale is built to be graded: level L means the picked
side's win probability is in [50% + 5(L-1)%, 50% + 5L%), so a well-calibrated agent hits about
50 + 5(L - 0.5) percent at level L (level 1 ~ 52%, level 5 ~ 72%, level 9 ~ 92%). Calibration is then a
table: hit rate per level against that expectation (model/memory.py), and the agent reads it before the
next week.

Code computes a market baseline level for the market's favourite (`base_confidence`) from the books (else
exchanges, else the model) as the reference the agent starts from, and a cap on what the evidence can
support (`confidence_cap`): with no market the agent cannot be more than 2 sure, with fewer than three
independent sources no more than 5. Both are stored, so memory can tell whether the agent's departures
from the baseline paid off.
"""
from __future__ import annotations

LEVELS = 10
STEP = 0.05
# Evidence = sportsbooks quoting the game + usable exchange venues (Kalshi, Polymarket).
CAP_MODEL_ONLY = 2  # no market at all: only the model, which does not beat the market
CAP_THIN = 5  # fewer than MIN_SOURCES_FOR_FULL_SCALE independent sources
CAP_STALE = 3  # sportsbook prices older than model.freshness.STALE_ODDS_HOURS: the price may no longer exist
MIN_SOURCES_FOR_FULL_SCALE = 3


def probability_level(win_p: float) -> int:
    """Level 1-10 for the picked side's probability (win_p >= 0.5), before any cap."""
    return max(1, min(LEVELS, 1 + int((win_p - 0.5) / STEP + 1e-9)))


def confidence_cap(basis: str, n_books: int, n_venues: int, stale: bool = False) -> int:
    if basis == "model":
        return CAP_MODEL_ONLY
    cap = CAP_THIN if n_books + n_venues < MIN_SOURCES_FOR_FULL_SCALE else LEVELS
    return min(cap, CAP_STALE) if stale else cap


def base_confidence(win_p: float, basis: str, n_books: int, n_venues: int, stale: bool = False) -> int:
    return min(probability_level(win_p), confidence_cap(basis, n_books, n_venues, stale))


def expected_hit_rate(level: int) -> float:
    """What a calibrated system would hit at this level (the middle of its probability band)."""
    return 0.5 + STEP * (level - 0.5)
