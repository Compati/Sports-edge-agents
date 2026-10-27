"""Shared enums and id helpers used by every contract."""
from __future__ import annotations

from enum import StrEnum


class Market(StrEnum):
    MONEYLINE = "moneyline"
    SPREAD = "spread"
    TOTAL = "total"


class Side(StrEnum):
    HOME = "home"
    AWAY = "away"
    OVER = "over"
    UNDER = "under"


# Which sides are legal for each market.
MARKET_SIDES: dict[Market, frozenset[Side]] = {
    Market.MONEYLINE: frozenset({Side.HOME, Side.AWAY}),
    Market.SPREAD: frozenset({Side.HOME, Side.AWAY}),
    Market.TOTAL: frozenset({Side.OVER, Side.UNDER}),
}

# Markets that carry a numeric line (moneyline does not).
LINE_MARKETS: frozenset[Market] = frozenset({Market.SPREAD, Market.TOTAL})


class ResultSource(StrEnum):
    """Where a tool result came from; recorded in tool_calls.result_source."""

    LIVE = "live"
    CACHE = "cache"
    FIXTURE = "fixture"
    REPLAY = "replay"


class AgentName(StrEnum):
    ORCHESTRATOR = "orchestrator"
    STATS = "stats"
    ODDS = "odds"
    MODEL = "model"
    CONTEXT = "context"


def make_game_id(season: int, week: int, away: str, home: str) -> str:
    """Canonical game id: '<season>_<week 2-digit>_<AWAY>_<HOME>', e.g. '2024_05_DEN_LV'."""
    return f"{season}_{week:02d}_{away.upper()}_{home.upper()}"
