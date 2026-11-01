"""Prospective slate log: what the market and the model said BEFORE kickoff, kept for grading.

`python -m model.slate_log` (also a step of `data.refresh`) records, for every unplayed game kicking
off within the next HORIZON_DAYS, both sides of the moneyline as `scan_slate` sees them: the market's
no-vig probability, the model's, the gap, the label and the best price. Rows are append-only. After the
games are played, `model.slate_report` joins the last pre-kickoff snapshot of each game to the result.

Why it exists: odds are overwritten by every nflverse refresh and a backtest cannot show how the system
behaves on games it has not seen. This log is the out-of-sample test of the gap finding (does the
market beat the model when they disagree?) and the weekly feedback report. It cannot be backfilled.
"""
from __future__ import annotations

import argparse
from datetime import UTC, datetime, timedelta

from contracts.tools import ScanSlateRequest
from contracts.types import ResultSource
from data.db import connect, init_schema
from mcp_servers.common import Database
from mcp_servers.model import scan_slate

HORIZON_DAYS = 10


def snapshot(
    db_path: str | None = None,
    model_version: str | None = None,
    now: datetime | None = None,
    horizon_days: int = HORIZON_DAYS,
) -> int:
    """Append one snapshot of every upcoming game. Returns the number of rows written."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    conn = connect(db_path)
    try:
        init_schema(conn)
        weeks = conn.execute(
            "SELECT DISTINCT season, week FROM games WHERE status <> 'final' AND kickoff > ?"
            " AND kickoff <= ? ORDER BY season, week",
            [now, now + timedelta(days=horizon_days)],
        ).fetchall()
        written = 0
        for season, week in weeks:
            res = scan_slate(Database(conn=conn), ScanSlateRequest(
                season=season, week=week, model_version=model_version, limit=50))
            for r in res.rows:
                if r.kickoff is None or r.kickoff.replace(tzinfo=None) <= now:
                    continue  # started already: the price may no longer be pre-game
                conn.execute(
                    "INSERT INTO slate_snapshots (snapshot_at, game_id, side, season, week, kickoff,"
                    " model_version, book, price_american, fair_p, model_p, gap, assessment,"
                    " estimate_p, ev, ev_if_model_right, is_synthetic)"
                    " VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    [now, r.game_id, r.side, season, week, r.kickoff.replace(tzinfo=None),
                     res.model_version, r.book, r.price_american, r.fair_p, r.model_p, r.gap,
                     r.assessment, r.estimate_p, r.ev, r.ev_if_model_right,
                     res.result_source == ResultSource.FIXTURE],
                )
                written += 1
        return written
    finally:
        conn.close()


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--model", default=None)
    args = ap.parse_args()
    print(f"slate_snapshots +{snapshot(args.db, args.model)} rows")


if __name__ == "__main__":
    main()
