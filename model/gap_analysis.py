"""When the model and the market disagree, who is right? A reproducible check on real data.

Four questions, all walk-forward (each season is predicted by a model fit on earlier seasons only):
  1. Do outcomes follow the model or the market in games where they disagree? (buckets by gap)
  2. Does pulling the model toward the market help? (shrink weight sweep)
  3. Does any feature explain outcomes beyond the market price? (market logit + one feature)
  4. Where do the largest gaps cluster? (late-season games vs the rest)

Run:  python -m model.gap_analysis --db var/nfl.duckdb [--first 2020] [--last 2025]
"""
from __future__ import annotations

import argparse
import itertools

import duckdb
import numpy as np
from sklearn.linear_model import LogisticRegression

from contracts.odds import devig_two_way
from data.db import connect
from model import logreg
from model.features import FEATURES_V3, build_features, load_games

EXTRA_FEATURES = ["elo_logit", "d_off_epa", "d_def_epa", "d_margin", "d_rest", "d_qb",
                  "d_inj_skill", "d_inj_ol", "d_inj_def"]
GAP_BUCKETS = [0, 0.03, 0.06, 0.10, 0.15, 1.01]


def _logit(v: np.ndarray) -> np.ndarray:
    v = np.clip(v, 1e-4, 1 - 1e-4)
    return np.log(v / (1 - v))


def log_loss(q: np.ndarray, y: np.ndarray) -> float:
    q = np.clip(q, 1e-4, 1 - 1e-4)
    return float(-np.mean(y * np.log(q) + (1 - y) * np.log(1 - q)))


def load_frame(conn: duckdb.DuckDBPyConnection, first: int, last: int) -> dict[str, np.ndarray]:
    """Per finished game with a two-sided moneyline: outcome, market and model home-win probability."""
    probs = logreg.walk_forward(conn, first_test=first, features=FEATURES_V3)
    rows = conn.execute(
        """SELECT g.game_id, g.season, g.week, g.game_type, g.home_score > g.away_score,
                  h.price_american, a.price_american
           FROM games g
           JOIN odds h ON h.game_id = g.game_id AND h.market = 'moneyline' AND h.side = 'home'
           JOIN odds a ON a.game_id = g.game_id AND a.market = 'moneyline' AND a.side = 'away'
           WHERE g.status = 'final' AND g.season BETWEEN ? AND ? AND g.home_score <> g.away_score""",
        [first, last],
    ).fetchall()
    rows = [r for r in rows if r[0] in probs]
    return {
        "game_id": np.array([r[0] for r in rows]),
        "season": np.array([r[1] for r in rows]),
        "late": np.array([r[2] >= 17 or r[3] != "REG" for r in rows]),
        "y": np.array([float(r[4]) for r in rows]),
        "market": np.array([devig_two_way(r[5], r[6])[0] for r in rows]),
        "model": np.array([probs[r[0]] for r in rows]),
    }


def bucket_table(d: dict[str, np.ndarray]) -> list[dict[str, float]]:
    """For the side the model likes more than the market does: model, market and actual win rate."""
    gap = d["model"] - d["market"]
    out = []
    for lo, hi in itertools.pairwise(GAP_BUCKETS):
        sel = (np.abs(gap) >= lo) & (np.abs(gap) < hi)
        if not sel.any():
            continue
        up = gap[sel] > 0  # the model favours the home side more than the market does
        model, market, actual = (np.where(up, d[k][sel], 1 - d[k][sel]) for k in ("model", "market", "y"))
        out.append({"lo": lo, "hi": hi, "n": int(sel.sum()), "model": float(model.mean()),
                    "market": float(market.mean()), "actual": float(actual.mean())})
    return out


def shrink_sweep(d: dict[str, np.ndarray], weights=(0, 0.1, 0.25, 0.5, 0.75, 1.0)) -> dict[float, float]:
    """Log loss of market + w * (model - market)."""
    return {w: log_loss(d["market"] + w * (d["model"] - d["market"]), d["y"]) for w in weights}


def incremental_information(
    conn: duckdb.DuckDBPyConnection, d: dict[str, np.ndarray], regular_season_only: bool = True
) -> dict[str, float]:
    """Walk-forward log loss change from adding one feature to the market's own logit.

    Negative = the feature explains outcomes beyond the price. `market only` is the recalibrated
    price; the entries are differences from it, `all` adds every feature at once.
    """
    feats = build_features(load_games(conn)).set_index("game_id").loc[d["game_id"]]
    mask = ~d["late"] if regular_season_only else np.ones(len(d["y"]), bool)
    base = _logit(d["market"])[:, None]

    def walk(X: np.ndarray) -> float:
        q = np.full(len(d["y"]), np.nan)
        for s in sorted(set(d["season"]))[1:]:
            tr, te = (d["season"] < s) & mask, (d["season"] == s) & mask
            q[te] = LogisticRegression(C=100, max_iter=2000).fit(X[tr], d["y"][tr]).predict_proba(X[te])[:, 1]
        ok = ~np.isnan(q)
        return log_loss(q[ok], d["y"][ok])

    ref = walk(base)
    out = {"market only": ref}
    for f in EXTRA_FEATURES:
        out[f] = walk(np.column_stack([base, feats[f].to_numpy()])) - ref
    out["all"] = walk(np.column_stack([base] + [feats[f].to_numpy() for f in EXTRA_FEATURES])) - ref
    return out


def late_season_share(d: dict[str, np.ndarray], top: int = 100) -> tuple[float, float]:
    """Share of all games that are late-season / playoff, and share of the `top` largest gaps."""
    big = np.argsort(-np.abs(d["model"] - d["market"]))[:top]
    return float(d["late"].mean()), float(d["late"][big].mean())


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--first", type=int, default=2020)
    ap.add_argument("--last", type=int, default=2025)
    args = ap.parse_args()
    conn = connect(args.db, read_only=True)
    d = load_frame(conn, args.first, args.last)
    print(f"{len(d['y'])} games, {args.first}-{args.last}: model log loss "
          f"{log_loss(d['model'], d['y']):.4f}, market {log_loss(d['market'], d['y']):.4f}")
    gap = d["model"] - d["market"]
    print(f"corr(model - market, outcome - market) = {np.corrcoef(gap, d['y'] - d['market'])[0, 1]:+.3f}")
    print("\n1. Side the model likes more than the market, by size of gap:")
    for b in bucket_table(d):
        print(f"   gap {b['lo']:.2f}-{min(b['hi'], 1):.2f} n={b['n']:4d} model {b['model']:.3f} "
              f"market {b['market']:.3f} actual {b['actual']:.3f}")
    print("\n2. Shrink toward the market (weight on the model):")
    for w, v in shrink_sweep(d).items():
        print(f"   w={w:.2f}  log loss {v:.4f}")
    print("\n3. Added to the market price, regular season (negative = adds information):")
    for k, v in incremental_information(conn, d).items():
        print(f"   {k:14s} {v:.4f}" if k == "market only" else f"   {k:14s} {v:+.4f}")
    base_rate, top_rate = late_season_share(d)
    print(f"\n4. Weeks 17+/playoffs are {base_rate:.0%} of games but {top_rate:.0%} of the 100 largest gaps.")


if __name__ == "__main__":
    main()
