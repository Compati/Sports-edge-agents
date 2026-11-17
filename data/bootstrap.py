"""Build a ready-to-use database on a host that only has the repo (public hosting).

The database file is never committed (see .gitignore), and rebuilding eight seasons of play-by-play on a
small free host runs out of memory. But history does not change: 2018-2025 are final. So a compact
snapshot of the history tables lives in the repo (`deploy/history.duckdb.gz`, about 1 MB), and a cold start is:

  1. restore the snapshot,
  2. import `collected/` (prices, exchange quotes, news, picks: the scheduled runs keep it current),
  3. run only the FREE refresh steps for the current season (results, injuries, news, grading, lessons).

The paid steps (Odds API, Kalshi, Polymarket, snapshot) never run here: a public app must not spend credit
on every cold start. Prices come from `collected/`.

    python -m data.bootstrap snapshot --src var/nfl.duckdb     (rebuild the snapshot after a big change)
    python -m data.bootstrap build --db var/nfl.duckdb         (what the hosted app does on start)
"""
from __future__ import annotations

import argparse
import gzip
import shutil
import sys
from pathlib import Path

from data.db import connect, init_schema

SNAPSHOT = Path(__file__).resolve().parent.parent / "deploy" / "history.duckdb.gz"

# (table, WHERE clause on the source). Only history that nflverse can re-supply identically: no picks,
# agent runs, tool calls, lessons or exchange quotes (those come from collected/ or are rebuilt).
HISTORY_TABLES: list[tuple[str, str]] = [
    ("games", ""),
    ("team_stats", ""),
    ("player_logs", ""),
    ("game_qbs", ""),
    ("name_map", ""),
    ("game_injuries", ""),
    ("odds", " WHERE source = 'nflverse'"),
    ("rag_docs", " WHERE kind = 'injury'"),
]

# data.refresh steps that cost nothing: results, injuries and news in, then grading and lessons.
FREE_STEPS = ("nflverse", "injuries", "injury_load", "news", "grade", "grade_predictions", "lessons")


def build_snapshot(src: str, out: Path = SNAPSHOT) -> dict[str, int]:
    """Copy the history tables of `src` into a fresh database and gzip it to `out`."""
    tmp = Path(str(out) + ".build.duckdb")
    for f in (tmp, Path(str(tmp) + ".wal")):
        f.unlink(missing_ok=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    conn = connect(str(tmp))
    counts: dict[str, int] = {}
    try:
        init_schema(conn)
        conn.execute(f"ATTACH '{Path(src).as_posix()}' AS src (READ_ONLY)")
        catalog = conn.execute("SELECT current_database()").fetchone()[0]
        for table, where in HISTORY_TABLES:
            # Name the destination's columns: an older source database may carry extra ones.
            cols = ", ".join(r[0] for r in conn.execute(
                "SELECT column_name FROM information_schema.columns WHERE table_catalog = ?"
                " AND table_schema = 'main' AND table_name = ? ORDER BY ordinal_position",
                [catalog, table]).fetchall())
            conn.execute(f"INSERT INTO {table} ({cols}) SELECT {cols} FROM src.{table}{where}")
            counts[table] = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        conn.execute("DETACH src")
        conn.execute("CHECKPOINT")
    finally:
        conn.close()
    with tmp.open("rb") as a, gzip.open(out, "wb", compresslevel=9) as b:
        shutil.copyfileobj(a, b)
    tmp.unlink(missing_ok=True)
    Path(str(tmp) + ".wal").unlink(missing_ok=True)
    return counts


def restore_snapshot(db: str, snapshot: Path = SNAPSHOT) -> None:
    """Unpack the snapshot to `db`, replacing whatever is there."""
    if not snapshot.exists():
        raise FileNotFoundError(f"No history snapshot at {snapshot}. Build it: python -m data.bootstrap snapshot")
    Path(db).parent.mkdir(parents=True, exist_ok=True)
    for f in (Path(db), Path(db + ".wal")):
        f.unlink(missing_ok=True)
    with gzip.open(snapshot, "rb") as a, open(db, "wb") as b:
        shutil.copyfileobj(a, b)


def database_ready(db: str) -> bool:
    """True when `db` exists and already holds games."""
    if not Path(db).exists():
        return False
    try:
        conn = connect(db, read_only=True)
    except Exception:  # noqa: BLE001 - locked or unreadable: let the caller rebuild or fail loudly
        return False
    try:
        return conn.execute("SELECT count(*) FROM games").fetchone()[0] > 0
    except Exception:  # noqa: BLE001 - schema missing
        return False
    finally:
        conn.close()


def bootstrap(db: str, refresh: bool = True, snapshot: Path = SNAPSHOT) -> str:
    """Restore history, import collected/, refresh for free. Returns a short log; a failed refresh step is
    reported there but never stops the build (the app still shows the snapshot plus collected data)."""
    from data import collect
    from data.refresh import current_season, default_steps, format_summary, run_steps

    restore_snapshot(db, snapshot)
    lines = ["restored the history snapshot"]
    conn = connect(db)
    try:
        init_schema(conn)
        imported = collect.import_all(conn, collect.COLLECTED_DIR)
        lines.append("imported collected/: " + ", ".join(f"{k} {v:,}" for k, v in imported.items()))
    finally:
        conn.close()
    if refresh:
        from datetime import UTC, datetime

        season = current_season()
        steps = [s for s in default_steps(db, season) if s[0] in FREE_STEPS]
        lines.append(format_summary(run_steps(steps), season, datetime.now(UTC)))
    return "\n".join(lines)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["snapshot", "build"])
    ap.add_argument("--src", default="var/nfl.duckdb", help="snapshot: the database to copy history from")
    ap.add_argument("--db", default="var/nfl.duckdb", help="build: where to create the database")
    ap.add_argument("--no-refresh", action="store_true", help="build: skip the free refresh steps")
    args = ap.parse_args()
    if args.action == "snapshot":
        counts = build_snapshot(args.src)
        print(f"wrote {SNAPSHOT} ({SNAPSHOT.stat().st_size / 1e6:.1f} MB): "
              + ", ".join(f"{k} {v:,}" for k, v in counts.items()))
        return 0
    print(bootstrap(args.db, refresh=not args.no_refresh))
    return 0


if __name__ == "__main__":
    sys.exit(main())
