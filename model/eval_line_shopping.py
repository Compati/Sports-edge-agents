"""Did the line-shopping "value" tiers have real value? Replay of every pre-kickoff market state, graded.

The headline product flags a side when one book's price beats the market's no-vig consensus (EV >= 1% lean,
>= 3% with 3+ books strong; `contracts/tiers.py`). The interactive agent's picks are rarely stored, so this module
rebuilds the tier rule from the collected Odds API quotes, with no model and no agent, and asks the questions that
decide whether such a signal is worth anything:

  * closing-line value (CLV): was the flagged price still better than the LAST pre-kickoff consensus? A real edge
    usually is; a stale quote at one slow book usually is not.
  * realised result: flat-stake ROI and hit rate (tiny samples, reported for completeness only).
  * where the value came from: which books, whether the same book still offered the price at the next capture, and
    whether the flagged state was an ARBITRAGE (the best home and best away prices imply less than 100% together).
    Between licensed books an arbitrage is rare and small; a big one usually means one quote is stale or wrong, so a
    "value" flag born in an arbitrage state is more likely a data artefact than an edge.

Limit: `odds.captured_at` is when WE fetched the quote, not when the book last changed it, so quote staleness at
the book cannot be measured from this data (the Odds API's `last_update` field is not stored).

Market state at time t = each book's latest two-sided quote captured at or before t (what `scan_slate` sees).
One signal per game and side: the FIRST pre-kickoff state in which the side reaches a tier (what a user acting
on the first alert would have taken). The consensus is the mean of per-book proportional de-vig, as in the tools.

Run:  python -m model.eval_line_shopping [--db var/nfl.duckdb] [--season 2026]
"""
from __future__ import annotations

import argparse
from collections import Counter
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

import duckdb
import numpy as np

from contracts.odds import american_to_decimal, devig_two_way
from contracts.tiers import tier_for
from data.db import connect

OFFSHORE = {"betonlineag", "mybookieag", "bovada", "betus", "lowvig"}  # not licensed by any US state regulator


@dataclass
class State:
    at: datetime
    fair_home: float
    n_books: int
    best: dict[str, tuple[str, int, datetime]]  # side -> (book, price, captured_at of that quote)


def load_quotes(conn: duckdb.DuckDBPyConnection, season: int) -> dict[str, dict[str, Any]]:
    """game_id -> {kickoff, home_score, away_score, status, quotes: [(captured_at, book, side, price)]}."""
    rows = conn.execute(
        "SELECT o.game_id, o.captured_at, o.book, o.side, o.price_american, g.kickoff, g.home_score, g.away_score,"
        " g.status, g.week FROM odds o JOIN games g USING (game_id)"
        " WHERE o.source = 'odds_api' AND o.market = 'moneyline' AND g.season = ? AND NOT o.is_synthetic"
        " AND o.captured_at < g.kickoff ORDER BY o.game_id, o.captured_at", [season]).fetchall()
    games: dict[str, dict[str, Any]] = {}
    for gid, at, book, side, price, kick, hs, as_, status, week in rows:
        g = games.setdefault(gid, {"kickoff": kick, "home_score": hs, "away_score": as_, "status": status,
                                   "week": week, "quotes": []})
        g["quotes"].append((at, book, side, int(price)))
    return games


def states(quotes: list[tuple[datetime, str, str, int]]) -> list[State]:
    """The market as it stood after each capture time."""
    latest: dict[tuple[str, str], tuple[int, datetime]] = {}
    out: list[State] = []
    times = sorted({q[0] for q in quotes})
    i = 0
    for t in times:
        while i < len(quotes) and quotes[i][0] <= t:
            at, book, side, price = quotes[i]
            latest[(book, side)] = (price, at)
            i += 1
        books = sorted({b for b, _ in latest if (b, "home") in latest and (b, "away") in latest})
        if not books:
            continue
        fair = float(np.mean([devig_two_way(latest[(b, "home")][0], latest[(b, "away")][0])[0] for b in books]))
        best = {}
        for side in ("home", "away"):
            b = max(books, key=lambda bk, s=side: american_to_decimal(latest[(bk, s)][0]))
            best[side] = (b, latest[(b, side)][0], latest[(b, side)][1])
        out.append(State(t, fair, len(books), best))
    return out


def side_p(fair_home: float, side: str) -> float:
    return fair_home if side == "home" else 1 - fair_home


def overround(s: State) -> float:
    """Sum of the implied probabilities of the best home and best away prices minus 1 (negative = arbitrage)."""
    return sum(1 / american_to_decimal(s.best[side][1]) for side in ("home", "away")) - 1


def arbitrage_report(games: dict[str, dict[str, Any]]) -> dict[str, Any]:
    """How often the best prices across books formed an arbitrage, and how big the biggest ones were."""
    all_states = [(gid, s) for gid, g in games.items() for s in states(g["quotes"])]
    arbs = sorted(((overround(s), gid, s.best["home"][0], s.best["away"][0]) for gid, s in all_states
                   if overround(s) < 0))
    return {"states": len(all_states), "arbitrage_states": len(arbs),
            "games_with_arbitrage": len({a[1] for a in arbs}), "worst": arbs[:5]}


def signals(games: dict[str, dict[str, Any]], now: datetime | None = None) -> list[dict[str, Any]]:
    """First tiered state per game and side, with its closing value and result. CLV is only defined for a game
    that has kicked off (its last pre-kickoff state IS the close); for a game still to be played the last state is
    just the latest price, so `closed` is False and the summary leaves it out of every CLV figure."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    out = []
    for gid, g in games.items():
        st = states(g["quotes"])
        if len(st) < 2:
            continue  # no later state to compare with
        close = st[-1]
        for side in ("home", "away"):
            for k, s in enumerate(st[:-1]):
                book, price, _quoted_at = s.best[side]
                dec = american_to_decimal(price)
                ev = side_p(s.fair_home, side) * dec - 1
                tier = tier_for(ev, s.n_books)
                if tier is None:
                    continue
                nxt = st[k + 1].best[side]
                result = None
                if g["status"] == "final" and g["home_score"] is not None and g["home_score"] != g["away_score"]:
                    won = (g["home_score"] > g["away_score"]) == (side == "home")
                    result = dec - 1 if won else -1.0
                out.append({
                    "game_id": gid, "week": g["week"], "side": side, "tier": tier, "book": book, "price": price,
                    "n_books": s.n_books, "ev": ev, "fair_p": side_p(s.fair_home, side),
                    "close_p": side_p(close.fair_home, side), "clv_ev": side_p(close.fair_home, side) * dec - 1,
                    "hours_before": (g["kickoff"] - s.at).total_seconds() / 3600,
                    "arbitrage": overround(s) < 0, "closed": g["kickoff"] <= now,
                    "still_best_next": nxt[0] == book and nxt[1] == price, "profit": result,
                    "offshore": book in OFFSHORE})
                break
    return out


def game_bootstrap(sig: list[dict[str, Any]], n_boot: int = 4000, seed: int = 7) -> tuple[float, float, float]:
    """(mean CLV-EV, 95% low, high), resampling GAMES, not signals: both sides of one game share a market and are
    not independent observations."""
    by_game: dict[str, list[float]] = {}
    for s in sig:
        by_game.setdefault(s["game_id"], []).append(s["clv_ev"])
    groups = list(by_game.values())
    mean = float(np.mean([v for g in groups for v in g]))
    if len(groups) < 2:
        return mean, mean, mean
    rng = np.random.default_rng(seed)
    means = []
    for _ in range(n_boot):
        pick = rng.integers(0, len(groups), len(groups))
        vals = [v for i in pick for v in groups[i]]
        means.append(float(np.mean(vals)))
    return mean, float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


def summarise(sig: list[dict[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {"n": len(sig), "by_tier": [], "books": Counter(s["book"] for s in sig)}
    for tier in ("strong", "lean", "all"):
        sel = [s for s in sig if tier == "all" or s["tier"] == tier]
        if not sel:
            continue
        closed = [s for s in sel if s["closed"]]
        clv = np.array([s["clv_ev"] for s in closed])
        mean, lo, hi = game_bootstrap(closed) if closed else (float("nan"),) * 3
        settled = [s["profit"] for s in sel if s["profit"] is not None]
        out["by_tier"].append({
            "tier": tier, "n": len(sel), "closed": len(closed), "mean_ev": float(np.mean([s["ev"] for s in sel])),
            "mean_clv": mean, "clv_low": lo, "clv_high": hi, "clv_positive": int((clv > 0).sum()),
            "persisted": sum(s["still_best_next"] for s in sel),
            "offshore": sum(s["offshore"] for s in sel),
            "arbitrage": sum(s["arbitrage"] for s in sel),
            "clv_without_arbitrage": float(np.mean([s["clv_ev"] for s in closed if not s["arbitrage"]]))
            if any(not s["arbitrage"] for s in closed) else None,
            "settled": len(settled), "roi": float(np.mean(settled)) if settled else None,
            "wins": sum(1 for p in settled if p > 0)})
    return out


def print_report(rep: dict[str, Any], sig: list[dict[str, Any]], arb: dict[str, Any]) -> None:
    print(f"LINE-SHOPPING SIGNALS (first tiered state per game and side): {rep['n']}")
    print("  CLV only for games already kicked off ('closed'); the interval resamples games, not signals.")
    print("  tier     n closed  mean EV  mean CLV-EV [95% bootstrap]   CLV>0  still best next  offshore  in arb  "
          "CLV w/o arb  settled  wins  ROI")
    for t in rep["by_tier"]:
        roi = "  n/a" if t["roi"] is None else f"{t['roi']:+.1%}"
        clean = "  n/a" if t["clv_without_arbitrage"] is None else f"{t['clv_without_arbitrage']:+.2%}"
        print(f"  {t['tier']:<6} {t['n']:>3} {t['closed']:>6}  {t['mean_ev']:+.2%}  {t['mean_clv']:+.2%} [{t['clv_low']:+.2%}, "
              f"{t['clv_high']:+.2%}]  {t['clv_positive']:>3}/{t['closed']:<3} {t['persisted']:>6}/{t['n']:<6}  "
              f"{t['offshore']:>3}/{t['n']:<4} {t['arbitrage']:>3}/{t['n']:<3} {clean:>9}  {t['settled']:>6}  "
              f"{t['wins']:>4}  {roi}")
    print("  books supplying the flagged price: " + ", ".join(f"{b} {n}" for b, n in rep["books"].most_common()))
    print(f"\n  ARBITRAGE: {arb['arbitrage_states']} of {arb['states']} market states "
          f"({arb['arbitrage_states'] / max(arb['states'], 1):.0%}) in {arb['games_with_arbitrage']} games had best "
          "prices implying under 100%. Biggest: " + "; ".join(
              f"{gid} {-o:.1%} ({h} home / {a} away)" for o, gid, h, a in arb["worst"]))
    print("\n  game              side  tier    book          price  books  EV      close-p  CLV-EV   h before  result")
    for s in sorted(sig, key=lambda s: (s["week"], s["game_id"], s["side"])):
        res = "  open" if s["profit"] is None else f"{s['profit']:+.2f}"
        print(f"  {s['game_id']:<17} {s['side']:<5} {s['tier']:<7} {s['book']:<13} {s['price']:>+6}  {s['n_books']:>4}"
              f"  {s['ev']:+.2%}  {s['close_p']:.3f}   {s['clv_ev']:+.2%}  {s['hours_before']:>7.1f}  {res}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--db", default="var/nfl.duckdb")
    ap.add_argument("--season", type=int, default=2026)
    args = ap.parse_args()
    conn = connect(args.db, read_only=True)
    try:
        games = load_quotes(conn, args.season)
    finally:
        conn.close()
    sig = signals(games)
    print_report(summarise(sig), sig, arbitrage_report(games))


if __name__ == "__main__":
    main()
