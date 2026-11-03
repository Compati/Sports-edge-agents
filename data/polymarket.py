"""Polymarket NFL game-winner markets (public Gamma API, no account or key needed).

Series 12185 ("NFL 2026") holds one event per game, slug `nfl-<away>-<home>-<date>`, whose `moneyline`
market has two outcomes in away, home order. Prices are probabilities. `bestBid` / `bestAsk` describe
the first (away) outcome; the home side is their complement. Markets for games more than a week out
are usually empty books (huge spreads), so the quote filter in model/consensus.py ignores them.
Rows go to `exchange_quotes` (see data/exchange.py). Games already under way are skipped.

Run:  python -m data.polymarket --db var/nfl.duckdb
"""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime
from typing import Any

import duckdb
import httpx

from data.db import connect, init_schema
from data.exchange import Quote, find_game, prob, store, team_code, unplayed_games, utcnow

VENUE = "polymarket"
URL = "https://gamma-api.polymarket.com/events"
SERIES_ID = 12185  # NFL 2026; from /sports, field `series` of the nfl entry


def fetch(client: httpx.Client | None = None) -> list[dict[str, Any]]:
    """Every open NFL event (follows the offset)."""
    events: list[dict[str, Any]] = []
    http = client or httpx
    for page in range(10):
        params: dict[str, Any] = {"series_id": SERIES_ID, "closed": "false", "limit": 100,
                                  "offset": page * 100, "order": "startDate", "ascending": "true"}
        resp = http.get(URL, params=params, timeout=30)
        resp.raise_for_status()
        batch = resp.json()
        events += batch
        if len(batch) < 100:
            break
    return events


def _utc(s: str) -> datetime:
    """'2026-11-10 01:15:00+00' or '2026-11-10T01:15:00Z' as a naive UTC datetime."""
    s = s.strip().replace(" ", "T").replace("Z", "+00:00")
    if s[-3] in "+-" and ":" not in s[-3:]:  # '+00' -> '+00:00'
        s += ":00"
    return datetime.fromisoformat(s).astimezone(UTC).replace(tzinfo=None)


def build_quotes(
    events: list[dict], games: list[tuple[str, str, str, datetime]], now: datetime
) -> tuple[list[Quote], list[str]]:
    """Quotes for events that match a stored, unplayed game; plus a note per skipped event."""
    out, skipped = [], []
    for ev in events:
        market = next((m for m in ev.get("markets", []) if m.get("sportsMarketType") == "moneyline"), None)
        if market is None:
            continue  # player props, first-TD-scorer and other side events
        parts = ev["slug"].split("-")  # nfl, away, home, yyyy, mm, dd
        if len(parts) < 6 or parts[0] != "nfl":
            skipped.append(f"{ev['slug']}: unexpected slug")
            continue
        away, home = team_code(parts[1]), team_code(parts[2])
        start = _utc(market.get("gameStartTime") or ev["endDate"])
        if start <= now:
            skipped.append(f"{ev['slug']}: already started")
            continue
        game = find_game(games, {away, home}, start)
        if game is None:
            skipped.append(f"{ev['slug']}: no matching game")
            continue
        gid, stored_home, _stored_away = game
        try:
            first = float(json.loads(market["outcomePrices"])[0])
        except (KeyError, ValueError, IndexError, TypeError):
            first = None
        bid, ask = prob(market.get("bestBid")), prob(market.get("bestAsk"))
        last = prob(market.get("lastTradePrice")) or prob(first)
        # bid / ask / last describe the first outcome, the away team (the slug lists away first).
        by_team = {
            away: (bid, ask, last),
            home: (None if ask is None else prob(1 - ask), None if bid is None else prob(1 - bid),
                   None if last is None else prob(1 - last)),
        }
        if bid is None and ask is None and last is None:
            continue
        for team, (t_bid, t_ask, t_last) in by_team.items():
            out.append(Quote(
                game_id=gid, venue=VENUE, side="home" if team == stored_home else "away",
                bid=t_bid, ask=t_ask, last=t_last, volume=market.get("volumeNum"),
                liquidity=market.get("liquidityNum"), market_ref=ev["slug"]))
    return out, skipped


def load(conn: duckdb.DuckDBPyConnection, events: list[dict], now: datetime | None = None) -> dict:
    now = now or utcnow()
    quotes, skipped = build_quotes(events, unplayed_games(conn), now)
    return {"events": len(events), "quotes": len(quotes), "new": store(conn, quotes, now),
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
    print(f"polymarket: {res['events']} events, {res['quotes']} quotes, {res['new']} new")
    for s in res["skipped"]:
        print(f"  skipped {s}")


if __name__ == "__main__":
    main()
