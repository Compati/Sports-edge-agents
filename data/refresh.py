"""Weekly refresh: bring the real database up to date in one command.

Steps, in order (each runs on its own, so one failing feed never blocks the others):
  1. nflverse     schedules, results, odds, team stats (EPA), QB logs, starting QBs
  2. injuries     injury-report documents for the context server
  3. injury_load  snap-share-weighted injury burden per team per game
  4. news         public RSS feeds into the context server (cannot be backfilled: run often)
  5. odds         live multi-book moneylines from The Odds API (skipped without ODDS_API_KEY)
  6. kalshi       Kalshi game-winner prices (public, no key)
  7. polymarket   Polymarket game-winner prices (public, no key)
  8. grade        score stored picks whose games are final
  9. grade_predictions  score stored game predictions whose games are final
 10. lessons      write lessons from the graded picks (active at once; a person can reject one)
 11. snapshot     record the market and model view of upcoming games (model.slate_log)

Run the same day each week and again before each slate (e.g. Thursday and Sunday morning); the news
archive and the pre-kickoff snapshots only exist if this has run. A summary line is appended to
`var/refresh.log`; the exit code is 1 if any step failed.

Run:  python -m data.refresh --db var/nfl.duckdb [--season 2026] [--from-season 2018] [--only news,snapshot]

The scheduled GitHub Actions run (.github/workflows/refresh.yml) does this for you; see data/collect.py.
"""
from __future__ import annotations

import argparse
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from data.db import connect, init_schema

LOG_PATH = Path("var/refresh.log")


@dataclass
class StepResult:
    name: str
    ok: bool
    detail: str
    seconds: float


def current_season(today: datetime | None = None) -> int:
    """The NFL season in progress: it starts in September and its playoffs end by February."""
    today = today or datetime.now(UTC)
    return today.year if today.month >= 3 else today.year - 1


def run_steps(steps: list[tuple[str, Callable[[], str]]]) -> list[StepResult]:
    """Run every step; a raised exception becomes a failed result, never an abort."""
    results = []
    for name, fn in steps:
        t0 = time.time()
        try:
            results.append(StepResult(name, True, fn(), time.time() - t0))
        except Exception as exc:  # noqa: BLE001 - isolate steps; the failure is reported below
            results.append(StepResult(name, False, f"{exc.__class__.__name__}: {exc}", time.time() - t0))
    return results


def default_steps(
    db: str | None, season: int, first_season: int | None = None
) -> list[tuple[str, Callable[[], str]]]:
    """Steps for `first_season`..`season` (just `season` by default; a fresh database needs 2018 on)."""
    first = first_season or season
    shared: dict = {}

    def nflverse() -> str:
        from data import nflverse as nv

        sched, pbp, weekly = nv.fetch(first, season)
        conn = connect(db)
        try:
            init_schema(conn)
            return ", ".join(f"{k} {v:,}" for k, v in nv.load(conn, sched, pbp, weekly).items())
        finally:
            conn.close()

    def injuries() -> str:
        from data import injuries as inj

        shared["inj"] = inj.fetch(first, season)
        conn = connect(db)
        try:
            init_schema(conn)
            return f"{inj.load(conn, shared['inj']):,} documents"
        finally:
            conn.close()

    def injury_load() -> str:
        import nfl_data_py as nfl

        from data import injury_load as il
        from data.injuries import fetch as fetch_injuries

        inj = shared.get("inj")
        if inj is None:
            inj = fetch_injuries(first, season)
        snaps = il.fetch_snaps(first - 1, season)  # one earlier season so week 1 has history
        conn = connect(db)
        try:
            init_schema(conn)
            games = conn.execute(
                "SELECT game_id, season, week, home_team, away_team FROM games"
                " WHERE NOT is_synthetic AND season BETWEEN ? AND ?", [first, season]).df()
            return f"{il.load(conn, il.build_load(inj, snaps, nfl.import_ids(), games)):,} rows"
        finally:
            conn.close()

    def news() -> str:
        from data import news as nw

        items = nw.fetch()
        if not items:
            raise RuntimeError("no feed returned any items")
        conn = connect(db)
        try:
            init_schema(conn)
            games = conn.execute(
                "SELECT game_id, kickoff, home_team, away_team FROM games WHERE NOT is_synthetic").df()
            docs = nw.build_docs(items, games)
            return f"{len(items)} items, {nw.load(conn, docs)} new documents"
        finally:
            conn.close()

    def odds() -> str:
        import os

        from data import odds_api

        if not os.environ.get("ODDS_API_KEY"):
            return "skipped (no ODDS_API_KEY)"
        events = odds_api.fetch()
        conn = connect(db)
        try:
            init_schema(conn)
            res = odds_api.load(conn, events)
        finally:
            conn.close()
        return f"{res['events']} events, {res['new']} new quotes, {len(res['skipped'])} skipped"

    def exchange(name: str) -> Callable[[], str]:
        def step() -> str:
            from data import kalshi, polymarket

            feed = {"kalshi": kalshi, "polymarket": polymarket}[name]
            data = feed.fetch()
            conn = connect(db)
            try:
                init_schema(conn)
                res = feed.load(conn, data)
            finally:
                conn.close()
            return f"{res['new']} new quotes, {len(res['skipped'])} skipped"

        return step

    def grade() -> str:
        from model.grading import grade_all

        return f"{grade_all(db)} picks graded"

    def grade_predictions() -> str:
        from model.prediction_grading import grade_all

        return f"{grade_all(db)} predictions graded"

    def grade_lines() -> str:
        from model.line_grading import grade_all

        return f"{grade_all(db)} line picks graded"

    def lessons() -> str:
        from model.memory import refresh_lessons

        conn = connect(db)
        try:
            init_schema(conn)
            return f"{len(refresh_lessons(conn))} active lessons"
        finally:
            conn.close()

    def snapshot() -> str:
        from model.slate_log import snapshot as take

        return f"{take(db)} snapshot rows"

    return [("nflverse", nflverse), ("injuries", injuries), ("injury_load", injury_load),
            ("news", news), ("odds", odds), ("kalshi", exchange("kalshi")),
            ("polymarket", exchange("polymarket")), ("grade", grade),
            ("grade_predictions", grade_predictions), ("grade_lines", grade_lines), ("lessons", lessons), ("snapshot", snapshot)]


def format_summary(results: list[StepResult], season: int, when: datetime) -> str:
    lines = [f"refresh {when:%Y-%m-%d %H:%M} UTC, season {season}"]
    for r in results:
        lines.append(f"  {'ok  ' if r.ok else 'FAIL'} {r.name:12s} {r.seconds:5.1f}s  {r.detail}")
    return "\n".join(lines)


def main() -> int:
    from dotenv import load_dotenv

    load_dotenv(".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--season", type=int, default=None)
    ap.add_argument("--from-season", type=int, default=None,
                    help="rebuild from this season (a fresh database needs 2018)")
    ap.add_argument("--only", default=None, help="comma-separated step names")
    args = ap.parse_args()
    season = args.season or current_season()
    steps = default_steps(args.db, season, args.from_season)
    if args.only:
        wanted = set(args.only.split(","))
        unknown = wanted - {n for n, _ in steps}
        if unknown:
            print(f"unknown steps: {', '.join(sorted(unknown))}", file=sys.stderr)
            return 2
        steps = [s for s in steps if s[0] in wanted]
    when = datetime.now(UTC)
    summary = format_summary(run_steps(steps), season, when)
    print(summary)
    LOG_PATH.parent.mkdir(parents=True, exist_ok=True)
    with LOG_PATH.open("a", encoding="utf-8") as f:
        f.write(summary + "\n")
    return 1 if "FAIL" in summary else 0


if __name__ == "__main__":
    sys.exit(main())
