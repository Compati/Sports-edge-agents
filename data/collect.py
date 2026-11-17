"""Append-only data that cannot be rebuilt, kept as small CSV files in the repo.

Most of the database can be rebuilt from nflverse at any time. Five tables cannot:
  - news stories (RSS only shows the latest items), and
  - pre-kickoff slate snapshots (the market and model view at the time), and
  - live multi-book odds quotes from The Odds API (past prices are not available on the free tier), and
  - Kalshi and Polymarket prices (only the current price is public; history needs their trade feeds), and
  - the weekly game picks (agents.predictor); their grades and the lessons are rebuilt from them.
A scheduled GitHub Actions run (.github/workflows/refresh.yml) rebuilds the rest, collects both, and
commits them to `collected/`. Locally you only ever import:

    git pull
    python -m data.collect import --db var/nfl.duckdb

Only the workflow exports and commits, so the files never conflict. Both directions are idempotent
and skip synthetic rows.

    python -m data.collect export --db var/ci.duckdb   (the workflow)
    python -m data.collect import --db var/nfl.duckdb  (you)
"""
from __future__ import annotations

import argparse
from pathlib import Path

import duckdb

from data.db import connect, init_schema

COLLECTED_DIR = Path("collected")

# name -> (table, filter, key columns, column list with SQL types for reading the CSV back)
NEWS_COLUMNS = {
    "doc_id": "VARCHAR", "kind": "VARCHAR", "team": "VARCHAR", "game_id": "VARCHAR",
    "published_at": "TIMESTAMP", "title": "VARCHAR", "body": "VARCHAR", "source_url": "VARCHAR",
    "is_synthetic": "BOOLEAN",
}
SNAPSHOT_COLUMNS = {
    "snapshot_at": "TIMESTAMP", "game_id": "VARCHAR", "side": "VARCHAR", "season": "INTEGER",
    "week": "INTEGER", "kickoff": "TIMESTAMP", "model_version": "VARCHAR", "book": "VARCHAR",
    "price_american": "INTEGER", "fair_p": "DOUBLE", "model_p": "DOUBLE", "gap": "DOUBLE",
    "assessment": "VARCHAR", "estimate_p": "DOUBLE", "ev": "DOUBLE", "ev_if_model_right": "DOUBLE",
    "is_synthetic": "BOOLEAN",
}
ODDS_COLUMNS = {
    "odds_id": "VARCHAR", "game_id": "VARCHAR", "book": "VARCHAR", "market": "VARCHAR",
    "side": "VARCHAR", "line": "DOUBLE", "price_american": "INTEGER", "captured_at": "TIMESTAMP",
    "is_closing": "BOOLEAN", "source": "VARCHAR", "is_synthetic": "BOOLEAN",
}
EXCHANGE_COLUMNS = {
    "quote_id": "VARCHAR", "game_id": "VARCHAR", "venue": "VARCHAR", "side": "VARCHAR",
    "bid": "DOUBLE", "ask": "DOUBLE", "last": "DOUBLE", "volume": "DOUBLE", "liquidity": "DOUBLE",
    "market_ref": "VARCHAR", "captured_at": "TIMESTAMP", "is_synthetic": "BOOLEAN",
}
PREDICTION_COLUMNS = {
    "prediction_id": "VARCHAR", "run_id": "VARCHAR", "game_id": "VARCHAR", "season": "INTEGER",
    "week": "INTEGER", "kickoff": "TIMESTAMP", "pick_side": "VARCHAR", "pick_team": "VARCHAR",
    "confidence": "INTEGER", "market_side": "VARCHAR", "base_confidence": "INTEGER", "basis": "VARCHAR",
    "market_home_p": "DOUBLE", "book_home_p": "DOUBLE", "exchange_home_p": "DOUBLE",
    "kalshi_home_p": "DOUBLE", "polymarket_home_p": "DOUBLE", "model_home_p": "DOUBLE",
    "n_books": "INTEGER", "flags": "VARCHAR", "factors": "VARCHAR", "reasoning": "VARCHAR",
    "context_doc_ids": "VARCHAR", "trace_call_ids": "VARCHAR", "source": "VARCHAR",
    "model_version": "VARCHAR", "created_at": "TIMESTAMP", "is_synthetic": "BOOLEAN",
}
ANALYSIS_COLUMNS = {
    "analysis_id": "VARCHAR", "prediction_id": "VARCHAR", "run_id": "VARCHAR", "game_id": "VARCHAR",
    "season": "INTEGER", "week": "INTEGER", "context_verdict": "VARCHAR", "objections": "VARCHAR",
    "skeptic_candidate": "BOOLEAN", "candidate_reasons": "VARCHAR", "skeptic_consulted": "BOOLEAN",
    "created_at": "TIMESTAMP", "is_synthetic": "BOOLEAN", "move_backing": "VARCHAR",
}
FILES = {
    "news.csv": ("rag_docs", "kind = 'news'", ["doc_id"], NEWS_COLUMNS),
    "odds_api.csv": ("odds", "source = 'odds_api'", ["odds_id"], ODDS_COLUMNS),
    "game_predictions.csv": ("game_predictions", "TRUE", ["prediction_id"], PREDICTION_COLUMNS),
    "game_analysis.csv": ("game_analysis", "TRUE", ["analysis_id"], ANALYSIS_COLUMNS),
    "exchange_quotes.csv": ("exchange_quotes", "TRUE", ["quote_id"], EXCHANGE_COLUMNS),
    "slate_snapshots.csv": ("slate_snapshots", "TRUE", ["snapshot_at", "game_id", "side"], SNAPSHOT_COLUMNS),
}


def export_all(conn: duckdb.DuckDBPyConnection, directory: Path = COLLECTED_DIR) -> dict[str, int]:
    """Write the full tables (minus synthetic rows) to CSV, in key order so diffs stay small."""
    directory.mkdir(parents=True, exist_ok=True)
    counts = {}
    for name, (table, where, keys, columns) in FILES.items():
        cols = ", ".join(columns)
        query = (f"SELECT {cols} FROM {table} WHERE {where} AND NOT is_synthetic "
                 f"ORDER BY {', '.join(keys)}")
        counts[name] = conn.execute(f"SELECT count(*) FROM ({query})").fetchone()[0]
        path = (directory / name).as_posix()
        conn.execute(f"COPY ({query}) TO '{path}' (HEADER, DELIMITER ',', QUOTE '\"')")
    return counts


def import_all(conn: duckdb.DuckDBPyConnection, directory: Path = COLLECTED_DIR) -> dict[str, int]:
    """Insert rows that are not in the database yet. Returns the number of new rows per file."""
    counts = {}
    for name, (table, _where, keys, columns) in FILES.items():
        path = directory / name
        if not path.exists():
            counts[name] = 0
            continue
        types = ", ".join(f"'{c}': '{t}'" for c, t in columns.items())
        cols = ", ".join(columns)
        match = " AND ".join(f"t.{k} = c.{k}" for k in keys)
        before = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
        conn.execute(
            f"INSERT INTO {table} ({cols}) SELECT {', '.join('c.' + k for k in columns)} "
            f"FROM read_csv('{path.as_posix()}', header = true, columns = {{{types}}}) c "
            f"WHERE NOT EXISTS (SELECT 1 FROM {table} t WHERE {match})"
        )
        counts[name] = conn.execute(f"SELECT count(*) FROM {table}").fetchone()[0] - before
    return counts


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["import", "export"])
    ap.add_argument("--db", default=None)
    ap.add_argument("--dir", default=str(COLLECTED_DIR))
    args = ap.parse_args()
    conn = connect(args.db)
    try:
        init_schema(conn)
        fn = import_all if args.action == "import" else export_all
        for name, n in fn(conn, Path(args.dir)).items():
            print(f"{args.action} {name}: {n:,} rows")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
