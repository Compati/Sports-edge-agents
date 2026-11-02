"""Weekly feedback report: how did the pre-kickoff snapshots do once the games were played?

Uses the LAST snapshot taken before kickoff for each game (the freshest view that was still
pre-game), home side only so each game counts once. Reports, per model version:
  - log loss of the model and of the market on the same games (the bar to beat),
  - outcomes by size of model-vs-market gap (does the market win when they disagree?),
  - outcomes by assessment label,
  - the realised result of any stored picks.

Run:  python -m model.slate_report [--db var/nfl.duckdb] [--since-season 2026]
"""
from __future__ import annotations

import argparse
from typing import Any

import duckdb
import numpy as np

from data.db import connect
from model.gap_analysis import bucket_table, log_loss, shrink_sweep

MIN_GAMES_FOR_VERDICT = 50


def graded_frame(conn: duckdb.DuckDBPyConnection, since_season: int | None = None) -> dict[str, Any]:
    """Last pre-kickoff home-side snapshot per game and model version, joined to final results."""
    rows = conn.execute(
        """SELECT * FROM (
             SELECT s.model_version, s.game_id, s.season, s.week, s.assessment, s.fair_p, s.model_p,
                    g.home_score > g.away_score AS home_won,
                    row_number() OVER (PARTITION BY s.game_id, s.model_version
                                       ORDER BY s.snapshot_at DESC) AS rn
             FROM slate_snapshots s JOIN games g USING (game_id)
             WHERE s.side = 'home' AND s.snapshot_at < s.kickoff AND g.status = 'final'
               AND g.home_score <> g.away_score AND s.season >= ? AND NOT s.is_synthetic
           ) WHERE rn = 1 ORDER BY season, week, game_id""",
        [since_season or 0],
    ).fetchall()
    return {
        "model_version": np.array([r[0] for r in rows]),
        "game_id": np.array([r[1] for r in rows]),
        "week": np.array([r[3] for r in rows]),
        "assessment": np.array([r[4] for r in rows]),
        "market": np.array([r[5] for r in rows], dtype=float),
        "model": np.array([r[6] for r in rows], dtype=float),
        "y": np.array([float(r[7]) for r in rows]),
    }


def evaluate(conn: duckdb.DuckDBPyConnection, since_season: int | None = None) -> dict[str, Any]:
    """Structured report per model version."""
    frame = graded_frame(conn, since_season)
    out: dict[str, Any] = {"versions": {}}
    for version in sorted({str(v) for v in frame["model_version"]}):
        sel = frame["model_version"] == version
        d = {k: v[sel] for k, v in frame.items()}
        n = len(d["y"])
        by_label = {}
        for label in sorted(set(d["assessment"])):
            m = d["assessment"] == label
            by_label[label] = {"n": int(m.sum()), "model_ll": log_loss(d["model"][m], d["y"][m]),
                               "market_ll": log_loss(d["market"][m], d["y"][m])}
        out["versions"][version] = {
            "n_games": n, "weeks": sorted({int(w) for w in d["week"]}),
            "model_log_loss": log_loss(d["model"], d["y"]),
            "market_log_loss": log_loss(d["market"], d["y"]),
            "buckets": bucket_table(d), "shrink": shrink_sweep(d), "by_assessment": by_label,
            "enough_games": n >= MIN_GAMES_FOR_VERDICT,
        }
    picks = conn.execute(
        "SELECT count(*), sum(profit_units), sum((result = 'win')::int) FROM pick_outcomes").fetchone()
    out["picks"] = {"n": int(picks[0]), "profit_units": float(picks[1] or 0.0), "wins": int(picks[2] or 0)}
    by_tier = conn.execute(
        "SELECT coalesce(p.tier, 'strong'), count(*), sum((o.result = 'win')::int), sum(o.profit_units),"
        " avg(o.clv) FROM pick_outcomes o JOIN picks p USING (pick_id) GROUP BY 1").fetchall()
    out["picks_by_tier"] = {
        t: {"n": int(n), "wins": int(w or 0), "profit_units": float(pr or 0.0),
            "avg_clv": None if clv is None else float(clv)}
        for t, n, w, pr, clv in by_tier
    }
    pending = conn.execute(
        "SELECT count(DISTINCT game_id) FROM slate_snapshots s WHERE NOT is_synthetic AND NOT EXISTS"
        " (SELECT 1 FROM games g WHERE g.game_id = s.game_id AND g.status = 'final')").fetchone()[0]
    out["pending_games"] = int(pending)
    return out


def format_report(rep: dict[str, Any]) -> str:
    lines = []
    if not rep["versions"]:
        lines.append("No graded snapshots yet: games must be played after their pre-kickoff snapshot.")
    for version, v in rep["versions"].items():
        lines.append(f"{version}: {v['n_games']} games, weeks {v['weeks']}")
        lines.append(f"  log loss  model {v['model_log_loss']:.4f}   market {v['market_log_loss']:.4f}"
                     f"   ({'model better' if v['model_log_loss'] < v['market_log_loss'] else 'market better'})")
        for b in v["buckets"]:
            lines.append(f"  gap {b['lo']:.2f}-{min(b['hi'], 1):.2f} n={b['n']:3d} model {b['model']:.3f} "
                         f"market {b['market']:.3f} actual {b['actual']:.3f}")
        for label, s in v["by_assessment"].items():
            lines.append(f"  {label:30s} n={s['n']:3d} model ll {s['model_ll']:.4f} market ll {s['market_ll']:.4f}")
        if not v["enough_games"]:
            lines.append(f"  (fewer than {MIN_GAMES_FOR_VERDICT} games: too few to draw a conclusion)")
    p = rep["picks"]
    lines.append(f"Picks graded: {p['n']}, wins {p['wins']}, profit {p['profit_units']:+.2f} units")
    for tier in ("strong", "lean"):
        t = rep.get("picks_by_tier", {}).get(tier)
        if t:
            clv = "n/a" if t["avg_clv"] is None else f"{t['avg_clv']:+.1%}"
            lines.append(f"  {tier:6s} n={t['n']} wins {t['wins']} profit {t['profit_units']:+.2f} units, avg CLV {clv}")
    lines.append(f"Snapshotted games still to be played: {rep['pending_games']}")
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--since-season", type=int, default=None)
    args = ap.parse_args()
    conn = connect(args.db, read_only=True)
    try:
        print(format_report(evaluate(conn, args.since_season)))
    finally:
        conn.close()


if __name__ == "__main__":
    main()
