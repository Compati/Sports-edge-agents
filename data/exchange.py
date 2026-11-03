"""Shared plumbing for the prediction-market feeds (Kalshi, Polymarket).

Both feeds produce, per game, a bid / ask / last price for each team to win. This module matches an
exchange event to a stored unplayed game (same two teams, kickoff within 36 hours) and appends the
prices to `exchange_quotes`. A snapshot identical to the previous one is skipped, so a rerun is free.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, datetime, timedelta

import duckdb

# Venue abbreviations that differ from nflverse's (Kalshi: JAC, LAR; Polymarket sometimes the same).
TEAM_ALIASES = {"JAC": "JAX", "LAR": "LA", "WSH": "WAS", "OAK": "LV", "SD": "LAC", "STL": "LA"}

MATCH_WINDOW = timedelta(hours=36)


def team_code(raw: str) -> str:
    code = raw.strip().upper()
    return TEAM_ALIASES.get(code, code)


@dataclass(frozen=True)
class Quote:
    """One side of one game at one venue. Prices are probabilities (0-1); None = not available."""

    game_id: str
    venue: str
    side: str  # home | away
    bid: float | None
    ask: float | None
    last: float | None
    volume: float | None
    liquidity: float | None
    market_ref: str


def utcnow() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)


def find_game(
    games: list[tuple[str, str, str, datetime]], teams: set[str], start: datetime
) -> tuple[str, str, str] | None:
    """(game_id, home, away) of the one game between exactly `teams` kicking off near `start`."""
    match = [g for g in games if {g[1], g[2]} == teams and abs(g[3] - start) < MATCH_WINDOW]
    return (match[0][0], match[0][1], match[0][2]) if len(match) == 1 else None


def unplayed_games(conn: duckdb.DuckDBPyConnection) -> list[tuple[str, str, str, datetime]]:
    """(game_id, home, away, kickoff) of real games that have not been played."""
    return conn.execute(
        "SELECT game_id, home_team, away_team, kickoff FROM games"
        " WHERE status <> 'final' AND NOT is_synthetic AND kickoff IS NOT NULL").fetchall()


def prob(value: object) -> float | None:
    """A price field as a probability in (0, 1); empty books and bad values become None."""
    try:
        p = float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return None
    return p if 0.0 < p < 1.0 else None


def store(conn: duckdb.DuckDBPyConnection, quotes: list[Quote], now: datetime) -> int:
    """Append quotes whose bid/ask/last differ from the venue's latest stored row. Returns rows added."""
    added = 0
    for q in quotes:
        prev = conn.execute(
            "SELECT bid, ask, last FROM exchange_quotes WHERE game_id = ? AND venue = ? AND side = ?"
            " ORDER BY captured_at DESC LIMIT 1", [q.game_id, q.venue, q.side]).fetchone()
        if prev == (q.bid, q.ask, q.last):
            continue
        conn.execute(
            "INSERT INTO exchange_quotes (quote_id, game_id, venue, side, bid, ask, last, volume,"
            " liquidity, market_ref, captured_at, is_synthetic) VALUES (?,?,?,?,?,?,?,?,?,?,?,FALSE)"
            " ON CONFLICT DO NOTHING",
            [f"{q.game_id}:{q.venue}:{q.side}:{now:%Y%m%dT%H%M%S}", q.game_id, q.venue, q.side,
             q.bid, q.ask, q.last, q.volume, q.liquidity, q.market_ref, now])
        added += 1
    return added
