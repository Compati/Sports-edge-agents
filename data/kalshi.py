"""Kalshi NFL game-winner contracts (public market data, no account or key needed).

Series KXNFLGAME holds one event per game with two binary markets, "<team> wins", each paying $1 if
that team wins. A tie settles both at $0.50. Prices are quoted in dollars, so a price is a probability.
Rows go to `exchange_quotes` (see data/exchange.py). Games already under way are skipped.

Run:  python -m data.kalshi --db var/nfl.duckdb
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
from typing import Any

import duckdb
import httpx

from data.db import connect, init_schema
from data.exchange import Quote, find_game, prob, store, team_code, unplayed_games, utcnow

VENUE = "kalshi"
URL = "https://api.elections.kalshi.com/trade-api/v2/markets"
SERIES = "KXNFLGAME"
# `occurrence_datetime` is the expected settlement time, about three hours after kickoff.
SETTLES_AFTER_KICKOFF = timedelta(hours=3)


def fetch(client: httpx.Client | None = None) -> list[dict[str, Any]]:
    """Every open game-winner market (follows the cursor)."""
    markets, cursor = [], None
    http = client or httpx
    for _ in range(20):
        params: dict[str, Any] = {"series_ticker": SERIES, "status": "open", "limit": 200}
        if cursor:
            params["cursor"] = cursor
        resp = http.get(URL, params=params, timeout=30)
        resp.raise_for_status()
        body = resp.json()
        markets += body.get("markets", [])
        cursor = body.get("cursor")
        if not cursor:
            break
    return markets


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s).replace(tzinfo=None)


def build_quotes(
    markets: list[dict], games: list[tuple[str, str, str, datetime]], now: datetime
) -> tuple[list[Quote], list[str]]:
    """Quotes for events that match a stored, unplayed game; plus a note per skipped event."""
    events: dict[str, list[dict]] = {}
    for m in markets:
        if m.get("status") in (None, "active", "open"):
            events.setdefault(m["event_ticker"], []).append(m)
    out, skipped = [], []
    for event, ms in sorted(events.items()):
        teams = {team_code(m["ticker"].rsplit("-", 1)[-1]) for m in ms}
        if len(ms) != 2 or len(teams) != 2:
            skipped.append(f"{event}: expected two team markets, got {len(ms)}")
            continue
        start = _utc(ms[0]["occurrence_datetime"]) - SETTLES_AFTER_KICKOFF
        if start <= now:
            skipped.append(f"{event}: already started")
            continue
        game = find_game(games, teams, start)
        if game is None:
            skipped.append(f"{event}: no matching game")
            continue
        gid, home, _away = game
        for m in ms:
            code = team_code(m["ticker"].rsplit("-", 1)[-1])
            bid, ask, last = (prob(m.get(k)) for k in
                              ("yes_bid_dollars", "yes_ask_dollars", "last_price_dollars"))
            if bid is None and ask is None and last is None:
                continue
            out.append(Quote(
                game_id=gid, venue=VENUE, side="home" if code == home else "away", bid=bid, ask=ask,
                last=last, volume=float(m.get("volume_fp") or 0) or None, liquidity=None,
                market_ref=m["ticker"]))
    return out, skipped


def load(conn: duckdb.DuckDBPyConnection, markets: list[dict], now: datetime | None = None) -> dict:
    now = now or utcnow()
    quotes, skipped = build_quotes(markets, unplayed_games(conn), now)
    return {"markets": len(markets), "quotes": len(quotes), "new": store(conn, quotes, now),
            "skipped": skipped}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    args = ap.parse_args()
    conn = connect(args.db)
    try:
        init_schema(conn)
        res = load(conn, fetch())
    finally:
        conn.close()
    print(f"kalshi: {res['markets']} markets, {res['quotes']} quotes, {res['new']} new")
    for s in res["skipped"]:
        print(f"  skipped {s}")


if __name__ == "__main__":
    main()
