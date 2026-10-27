"""Basic odds conversions and EV. Pure functions, no I/O.

This is the single source of truth the Pick validator, odds-mcp and the backtest all use.
"""
from __future__ import annotations


def _check_american(price: int) -> None:
    if -100 < price < 100:
        raise ValueError(f"American odds must be <= -100 or >= +100, got {price}")


def american_to_decimal(price: int) -> float:
    """Decimal odds (total return per 1 staked): +150 -> 2.5, -110 -> 1.9091."""
    _check_american(price)
    return 1 + price / 100 if price > 0 else 1 + 100 / -price


def american_to_implied(price: int) -> float:
    """Raw implied probability, vig included: -110 -> 0.5238, +150 -> 0.4."""
    return 1 / american_to_decimal(price)


def devig_two_way(price_a: int, price_b: int) -> tuple[float, float, float]:
    """Remove the margin from a two-way market by proportional scaling.

    Returns (fair_a, fair_b, overround) where overround = raw_a + raw_b - 1.
    """
    raw_a, raw_b = american_to_implied(price_a), american_to_implied(price_b)
    total = raw_a + raw_b
    return raw_a / total, raw_b / total, total - 1


def expected_value(win_prob: float, price: int) -> float:
    """Expected profit per 1 unit staked, given our win probability. Pushes are ignored."""
    if not 0 < win_prob < 1:
        raise ValueError(f"win_prob must be in (0, 1), got {win_prob}")
    profit_if_win = american_to_decimal(price) - 1
    return win_prob * profit_if_win - (1 - win_prob)
