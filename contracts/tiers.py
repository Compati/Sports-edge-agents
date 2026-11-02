"""Confidence tiers for a pick, decided in code from numbers the tools return (never by the model).

  strong  EV >= 3% against the market consensus and at least 3 books quoting the game
  lean    EV >= 1%, or a bigger edge on a thin consensus (fewer than 3 books): a smaller or
          less certain edge, worth a look but sized and trusted accordingly
  None    below 1%: not a pick

EV here is line-shopping value: the best book's price against the market's no-vig probability.
"""
from __future__ import annotations

from typing import Literal

Tier = Literal["strong", "lean"]

STRONG_EV = 0.03
LEAN_EV = 0.01
MIN_BOOKS_FOR_STRONG = 3

FLOOR: dict[str, float] = {"strong": STRONG_EV, "lean": LEAN_EV}
RANK = {"strong": 2, "lean": 1}


def tier_for(ev: float, n_books: int) -> Tier | None:
    if ev >= STRONG_EV:
        return "strong" if n_books >= MIN_BOOKS_FOR_STRONG else "lean"
    return "lean" if ev >= LEAN_EV else None
