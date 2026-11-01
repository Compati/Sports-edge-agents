"""Walk-forward moneyline backtest for the Elo baseline.

Rules (kept simple and honest):
  * Every probability is point-in-time: only earlier games feed the ratings.
  * Bets are priced at the EARLIEST snapshot we have, best price across books (line shopping).
    If only a closing line exists, that is used and CLV is not reported.
  * One bet per game at most: the side with the higher EV, if EV >= threshold. Flat 1 unit.
  * ROI is profit per unit staked, with a 95% bootstrap interval over bets.
CLV = no-vig closing probability of the side bet minus the raw implied probability at bet time.
"""
from __future__ import annotations

import math

import duckdb
import numpy as np

from contracts.odds import american_to_decimal, devig_two_way
from contracts.tools import BacktestResponse
from contracts.types import ResultSource
from model.elo import MODEL_VERSION, walk_forward

BOOTSTRAP_N = 2000


def run_backtest(
    conn: duckdb.DuckDBPyConnection,
    start_season: int,
    end_season: int,
    ev_threshold: float = 0.03,
    seed: int = 0,
    probs: dict[str, float] | None = None,
    model_version: str = MODEL_VERSION,
) -> BacktestResponse:
    """Walk-forward backtest. `probs` maps game_id to a pre-game home-win probability (default: Elo)."""
    probs = walk_forward(conn) if probs is None else probs
    games = conn.execute(
        "SELECT game_id, home_score, away_score, is_synthetic FROM games "
        "WHERE status = 'final' AND season BETWEEN ? AND ? AND home_score IS NOT NULL",
        [start_season, end_season],
    ).fetchall()
    games = [g for g in games if g[0] in probs]
    if not games:
        raise ValueError(f"No finished games in seasons {start_season}-{end_season}")

    # --- probability quality (ties excluded)
    ll, br = [], []
    for gid, hs, as_, _syn in games:
        if hs == as_:
            continue
        y, p = (1.0 if hs > as_ else 0.0), probs[gid]
        ll.append(-(y * math.log(p) + (1 - y) * math.log(1 - p)))
        br.append((p - y) ** 2)

    # --- betting
    odds = conn.execute(
        "SELECT o.game_id, o.book, o.side, o.price_american, o.captured_at, o.is_closing "
        "FROM odds o JOIN games g USING (game_id) "
        "WHERE o.market = 'moneyline' AND g.status = 'final' AND g.season BETWEEN ? AND ?",
        [start_season, end_season],
    ).fetchall()
    by_game: dict[str, dict[str, dict[str, dict]]] = {}  # game -> book -> side -> {first, close}
    for gid, book, side, price, captured, is_close in odds:
        slot = by_game.setdefault(gid, {}).setdefault(book, {}).setdefault(side, {})
        if is_close:
            slot["close"] = price
        if "first" not in slot or captured < slot["first_at"]:
            slot["first"], slot["first_at"], slot["first_is_close"] = price, captured, is_close

    profits, clvs = [], []
    for gid, hs, as_, _syn in games:
        books = by_game.get(gid)
        if not books:
            continue
        best = None  # (ev, side, decimal, raw_implied, has_open)
        for side, p_side in (("home", probs[gid]), ("away", 1 - probs[gid])):
            quotes = [b[side] for b in books.values() if side in b]
            if not quotes:
                continue
            q = max(quotes, key=lambda s: american_to_decimal(s["first"]))
            dec = american_to_decimal(q["first"])
            ev = p_side * (dec - 1) - (1 - p_side)
            if best is None or ev > best[0]:
                best = (ev, side, dec, 1 / dec, not q["first_is_close"])
        if best is None or best[0] < ev_threshold:
            continue
        _ev, side, dec, raw, has_open = best
        won = (hs > as_) if side == "home" else (as_ > hs)
        profits.append(0.0 if hs == as_ else (dec - 1 if won else -1.0))
        if has_open:
            fair = []
            for b in books.values():
                if "close" in b.get("home", {}) and "close" in b.get("away", {}):
                    fh, fa, _ = devig_two_way(b["home"]["close"], b["away"]["close"])
                    fair.append(fh if side == "home" else fa)
            if fair:
                clvs.append(sum(fair) / len(fair) - raw)

    if profits:
        arr = np.array(profits)
        rng = np.random.default_rng(seed)
        means = rng.choice(arr, size=(BOOTSTRAP_N, len(arr)), replace=True).mean(axis=1)
        roi, lo, hi = float(arr.mean()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))
    else:
        roi = lo = hi = 0.0

    market_ll = _market_log_loss(games, by_game)
    all_synth = all(g[3] for g in games)
    return BacktestResponse(
        model_version=model_version,
        n_games=len(games),
        n_bets=len(profits),
        log_loss=float(np.mean(ll)),
        brier=float(np.mean(br)),
        market_log_loss=market_ll,
        roi=roi,
        roi_ci_low=lo,
        roi_ci_high=hi,
        avg_clv=float(np.mean(clvs)) if clvs else None,
        result_source=ResultSource.FIXTURE if all_synth else ResultSource.CACHE,
    )


def _market_log_loss(games: list[tuple], by_game: dict) -> float | None:
    """Log loss of the de-vigged closing moneyline (mean over books) on the games that have one."""
    losses = []
    for gid, hs, as_, _syn in games:
        if hs == as_:
            continue
        fair = []
        for b in by_game.get(gid, {}).values():
            if "close" in b.get("home", {}) and "close" in b.get("away", {}):
                fair.append(devig_two_way(b["home"]["close"], b["away"]["close"])[0])
        if fair:
            p = sum(fair) / len(fair)
            y = 1.0 if hs > as_ else 0.0
            losses.append(-(y * math.log(p) + (1 - y) * math.log(1 - p)))
    return float(np.mean(losses)) if losses else None
