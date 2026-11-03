"""One probability per game from every source: sportsbooks, prediction markets and the model.

  book_p      mean no-vig home win probability over books quoting both sides (live books replace the
              nflverse line, as in scan_slate)
  exchange_p  mean of the usable exchange venues' home win probability (Kalshi, Polymarket)
  baseline    the market view a prediction starts from: books, else usable exchanges, else the model

An exchange quote is a binary contract price, so it needs no de-vig; the two team contracts are
normalized to sum to 1 and the mid of bid and ask is used. A venue is only usable when both sides have
a bid and an ask, the spread is at most MAX_SPREAD and there is real depth (the far-dated Polymarket
books are empty and quote 0.05 / 0.95, which is noise, not a view).

Exchanges are NOT blended into the baseline. The agents read them through the exchange tools and decide
how much to trust them; model/memory.py then reports whether books, exchanges or the model had the
lower Brier score on graded games, which is the evidence for any future fixed weight.
"""
from __future__ import annotations

from dataclasses import dataclass

import duckdb

from contracts.odds import devig_two_way

MAX_SPREAD = 0.06  # per side: ask - bid
MIN_KALSHI_VOLUME = 500.0  # contracts traded
MIN_POLYMARKET_LIQUIDITY = 5000.0  # USD resting in the book
DISAGREE_GAP = 0.05  # books vs exchange gap that is worth flagging


@dataclass(frozen=True)
class VenueView:
    venue: str
    home_p: float | None  # normalized mid for the home team; None when unusable
    spread: float | None  # the wider of the two sides
    volume: float | None
    liquidity: float | None
    usable: bool
    note: str  # why it is unusable, or ''
    captured_at: object
    home_bid: float | None = None
    home_ask: float | None = None
    away_bid: float | None = None
    away_ask: float | None = None


def _mid(bid: float | None, ask: float | None) -> float | None:
    return None if bid is None or ask is None else (bid + ask) / 2


def venue_views(
    conn: duckdb.DuckDBPyConnection, game_ids: list[str]
) -> dict[str, dict[str, VenueView]]:
    """Latest quote pair per game and venue."""
    if not game_ids:
        return {}
    marks = ", ".join("?" * len(game_ids))
    found = conn.execute(
        f"SELECT game_id, venue, side, bid, ask, volume, liquidity, captured_at FROM exchange_quotes"
        f" WHERE game_id IN ({marks}) AND NOT is_synthetic"
        f" QUALIFY row_number() OVER (PARTITION BY game_id, venue, side"
        f" ORDER BY captured_at DESC) = 1", game_ids).fetchall()
    sides: dict[tuple[str, str], dict[str, tuple]] = {}
    for gid, venue, side, bid, ask, volume, liquidity, at in found:
        sides.setdefault((gid, venue), {})[side] = (bid, ask, volume, liquidity, at)
    out: dict[str, dict[str, VenueView]] = {}
    for (gid, venue), s in sides.items():
        out.setdefault(gid, {})[venue] = _view(venue, s)
    return out


def _view(venue: str, s: dict[str, tuple]) -> VenueView:
    home, away = s.get("home"), s.get("away")
    volume = max((x[2] or 0.0 for x in s.values()), default=0.0) or None
    liquidity = max((x[3] or 0.0 for x in s.values()), default=0.0) or None
    at = max(x[4] for x in s.values())

    raw = (home[0] if home else None, home[1] if home else None,
           away[0] if away else None, away[1] if away else None)

    def bad(note: str, spread: float | None = None) -> VenueView:
        return VenueView(venue, None, spread, volume, liquidity, False, note, at, *raw)

    if home is None or away is None:
        return bad("only one side quoted")
    h_mid, a_mid = _mid(home[0], home[1]), _mid(away[0], away[1])
    if h_mid is None or a_mid is None:
        return bad("empty bid or ask")
    spread = max(home[1] - home[0], away[1] - away[0])
    if spread > MAX_SPREAD:
        return bad(f"spread {spread:.2f} is wider than {MAX_SPREAD:.2f}", spread)
    if venue == "kalshi" and (volume or 0) < MIN_KALSHI_VOLUME:
        return bad(f"volume under {MIN_KALSHI_VOLUME:g} contracts", spread)
    if venue == "polymarket" and (liquidity or 0) < MIN_POLYMARKET_LIQUIDITY:
        return bad(f"liquidity under ${MIN_POLYMARKET_LIQUIDITY:g}", spread)
    return VenueView(venue, h_mid / (h_mid + a_mid), spread, volume, liquidity, True, "", at, *raw)


def book_views(
    conn: duckdb.DuckDBPyConnection, game_ids: list[str]
) -> dict[str, tuple[float, int, str]]:
    """game_id -> (no-vig home probability, books quoting both sides, 'live' | 'nflverse')."""
    if not game_ids:
        return {}
    marks = ", ".join("?" * len(game_ids))
    quotes = conn.execute(
        f"SELECT game_id, book, side, price_american, source FROM odds WHERE market = 'moneyline'"
        f" AND game_id IN ({marks}) AND NOT is_synthetic"
        f" QUALIFY row_number() OVER (PARTITION BY game_id, book, side"
        f" ORDER BY captured_at DESC) = 1", game_ids).fetchall()
    live = {q[0] for q in quotes if q[4] != "nflverse"}
    by_game: dict[str, dict[str, dict[str, int]]] = {}
    for gid, book, side, price, source in quotes:
        if gid in live and source == "nflverse":
            continue  # a stale consensus line next to real quotes
        by_game.setdefault(gid, {}).setdefault(book, {})[side] = price
    out = {}
    for gid, books in by_game.items():
        two_sided = [s for s in books.values() if "home" in s and "away" in s]
        if two_sided:
            fair = sum(devig_two_way(s["home"], s["away"])[0] for s in two_sided) / len(two_sided)
            out[gid] = (fair, len(two_sided), "live" if gid in live else "nflverse")
    return out


def disagree(book_home_p: float, exchange_home_p: float) -> bool:
    """Books and exchanges differ by DISAGREE_GAP or more, or favour opposite teams."""
    return (abs(exchange_home_p - book_home_p) >= DISAGREE_GAP
            or (exchange_home_p - 0.5) * (book_home_p - 0.5) < 0)


def baseline(
    book_p: float | None, exchange_p: float | None, model_p: float | None
) -> tuple[float | None, str]:
    """(market baseline home win probability, basis): books, else usable exchanges, else the model.

    The exchanges are never mixed into the books' number here: the agents weigh them themselves, with
    the exchange tools, and memory records whether that helped.
    """
    if book_p is not None:
        return book_p, "books"
    if exchange_p is not None:
        return exchange_p, "exchange"
    if model_p is not None:
        return model_p, "model"
    return None, "none"


def exchange_mean(views: dict[str, VenueView]) -> tuple[float | None, int]:
    """(mean home probability over usable venues, number of usable venues)."""
    ps = [v.home_p for v in views.values() if v.usable and v.home_p is not None]
    return (sum(ps) / len(ps) if ps else None), len(ps)
