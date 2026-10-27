"""Thin DuckDB access layer. Everything else goes through here so the backend can be swapped later."""
from __future__ import annotations

import os
from pathlib import Path

import duckdb

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "contracts" / "schema.sql"
DEFAULT_DB_PATH = "var/sea.duckdb"


def connect(path: str | None = None, read_only: bool = False) -> duckdb.DuckDBPyConnection:
    """Open the database. `:memory:` is allowed for tests. Defaults to $DB_PATH."""
    path = path or os.environ.get("DB_PATH", DEFAULT_DB_PATH)
    if path != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    return duckdb.connect(path, read_only=read_only)


def init_schema(conn: duckdb.DuckDBPyConnection) -> None:
    """Create all tables/views (idempotent)."""
    conn.execute(SCHEMA_PATH.read_text(encoding="utf-8"))
