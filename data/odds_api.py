"""Live multi-book moneylines, spreads and totals from The Odds API (https://the-odds-api.com).

One request (3 credits, one per market) returns every upcoming NFL game's prices at each US book. Rows go in the
`odds` table as append-only snapshots (`source = 'odds_api'`, `captured_at` = the book's own
last-update time), so line movement and closing-line value can be read back later. An unchanged
quote has the same id and is skipped, which makes a rerun free. Games already under way are skipped
(their prices are live, not pre-game). The nflverse refresh never touches these rows.

Run:  python -m data.odds_api --db var/nfl.duckdb        (needs ODDS_API_KEY in .env)
"""
from __future__ import annotations

import argparse
import os
from datetime import UTC, datetime
from typing import Any

import duckdb
import httpx

from data.db import connect, init_schema

SOURCE = "odds_api"
MARKETS = {"h2h": "moneyline", "spreads": "spread", "totals": "total"}
URL = "https://api.the-odds-api.com/v4/sports/americanfootball_nfl/odds"

TEAM_NAMES = {
    "Arizona Cardinals": "ARI", "Atlanta Falcons": "ATL", "Baltimore Ravens": "BAL",
    "Buffalo Bills": "BUF", "Carolina Panthers": "CAR", "Chicago Bears": "CHI",
    "Cincinnati Bengals": "CIN", "Cleveland Browns": "CLE", "Dallas Cowboys": "DAL",
    "Denver Broncos": "DEN", "Detroit Lions": "DET", "Green Bay Packers": "GB",
    "Houston Texans": "HOU", "Indianapolis Colts": "IND", "Jacksonville Jaguars": "JAX",
    "Kansas City Chiefs": "KC", "Las Vegas Raiders": "LV", "Los Angeles Chargers": "LAC",
    "Los Angeles Rams": "LA", "Miami Dolphins": "MIA", "Minnesota Vikings": "MIN",
    "New England Patriots": "NE", "New Orleans Saints": "NO", "New York Giants": "NYG",
    "New York Jets": "NYJ", "Philadelphia Eagles": "PHI", "Pittsburgh Steelers": "PIT",
    "San Francisco 49ers": "SF", "Seattle Seahawks": "SEA", "Tampa Bay Buccaneers": "TB",
    "Tennessee Titans": "TEN", "Washington Commanders": "WAS",
}


def fetch(api_key: str | None = None, client: httpx.Client | None = None) -> list[dict[str, Any]]:
    key = api_key or os.environ.get("ODDS_API_KEY")
    if not key:
        raise RuntimeError("ODDS_API_KEY is not set")
    params = {"apiKey": key, "regions": "us", "markets": ",".join(MARKETS), "oddsFormat": "american"}
    resp = (client or httpx).get(URL, params=params, timeout=30)
    resp.raise_for_status()
    return resp.json()


def _utc(s: str) -> datetime:
    return datetime.fromisoformat(s).astimezone(UTC).replace(tzinfo=None)


def build_rows(
    events: list[dict], games: list[tuple[str, str, str, datetime]], now: datetime
) -> tuple[list[tuple], list[str]]:
    """Odds rows for events that match a stored, unplayed game; plus a note per skipped event.

    `games` is (game_id, home, away, kickoff) for unplayed games. A match needs the same two teams
    and a kickoff within 36 hours (a team never plays the same opponent twice in a week).
    """
    rows, skipped = [], []
    for ev in events:
        home, away = TEAM_NAMES.get(ev["home_team"]), TEAM_NAMES.get(ev["away_team"])
        label = f"{ev['away_team']} at {ev['home_team']}"
        if home is None or away is None:
            skipped.append(f"{label}: unknown team name")
            continue
        start = _utc(ev["commence_time"])
        if start <= now:
            skipped.append(f"{label}: already started")
            continue
        match = [g for g in games if g[1] == home and g[2] == away
                 and abs((g[3] - start).total_seconds()) < 36 * 3600]
        if len(match) != 1:
            skipped.append(f"{label}: {len(match)} matching games")
            continue
        gid = match[0][0]
        for bk in ev.get("bookmakers", []):
            for m in bk.get("markets", []):
                market = MARKETS.get(m["key"])
                if market is None:
                    continue
                at = _utc(m.get("last_update") or bk["last_update"])
                for o in m["outcomes"]:
                    if market == "total":
                        side = {"Over": "over", "Under": "under"}.get(o["name"])
                    else:
                        side = {home: "home", away: "away"}.get(TEAM_NAMES.get(o["name"]))
                    price = o.get("price")
                    line = None if market == "moneyline" else o.get("point")
                    if side is None or price is None or -100 < price < 100:
                        continue  # draws/unknown names/invalid prices
                    if market != "moneyline" and line is None:
                        continue
                    rows.append((f"{gid}:{bk['key']}:{market}:{side}:{at:%Y%m%dT%H%M%S}", gid,
                                 bk["key"], market, side, line, int(price), at, False,
                                 SOURCE, False))
    return rows, skipped


def load(conn: duckdb.DuckDBPyConnection, events: list[dict], now: datetime | None = None) -> dict:
    now = now or datetime.now(UTC).replace(tzinfo=None)
    games = conn.execute(
        "SELECT game_id, home_team, away_team, kickoff FROM games"
        " WHERE status <> 'final' AND NOT is_synthetic").fetchall()
    rows, skipped = build_rows(events, games, now)
    before = conn.execute("SELECT count(*) FROM odds").fetchone()[0]
    conn.executemany(
        "INSERT INTO odds (odds_id, game_id, book, market, side, line, price_american, captured_at,"
        " is_closing, source, is_synthetic) VALUES (?,?,?,?,?,?,?,?,?,?,?)"
        " ON CONFLICT DO NOTHING", rows)
    new = conn.execute("SELECT count(*) FROM odds").fetchone()[0] - before
    return {"events": len(events), "quotes": len(rows), "new": new, "skipped": skipped}


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    args = ap.parse_args()
    conn = connect(args.db)
    try:
        init_schema(conn)
        res = load(conn, fetch())
    finally:
        conn.close()
    print(f"{res['events']} events, {res['quotes']} quotes, {res['new']} new")
    for s in res["skipped"]:
        print(f"  skipped {s}")


if __name__ == "__main__":
    main()
