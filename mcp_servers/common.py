"""Shared plumbing for the MCP servers: database access and row helpers.

Servers only READ the database. Every tool takes one Pydantic request model and returns one
Pydantic response model from `contracts.tools`. Expected errors are raised as ValueError and turned
into ToolError by @tool_errors so the calling agent can read the reason.
"""
from __future__ import annotations

import os
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from functools import wraps
from typing import Any

import duckdb
from mcp.server.mcpserver.exceptions import ToolError

from contracts.types import ResultSource
from data.db import connect


class Database:
    """Hands out read-only connections. Pass `conn` to reuse one (tests, :memory: databases)."""

    def __init__(self, path: str | None = None, conn: duckdb.DuckDBPyConnection | None = None):
        self._path = path
        self._conn = conn

    @contextmanager
    def session(self) -> Iterator[duckdb.DuckDBPyConnection]:
        if self._conn is not None:
            yield self._conn
            return
        try:
            conn = connect(self._path, read_only=True)
        except duckdb.IOException as exc:
            raise ValueError(
                "Database not found or locked. Create it with: python -m data.synthetic "
                f"(path: {self._path or os.environ.get('DB_PATH', 'var/sea.duckdb')})"
            ) from exc
        try:
            yield conn
        finally:
            conn.close()


def rows(conn: duckdb.DuckDBPyConnection, sql: str, params: list[Any] | None = None) -> list[dict]:
    cur = conn.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def source_of(records: list[dict]) -> ResultSource:
    """FIXTURE if the data is synthetic, otherwise CACHE (served from the local database)."""
    if records and all(r.get("is_synthetic") for r in records):
        return ResultSource.FIXTURE
    return ResultSource.CACHE


def require_game(conn: duckdb.DuckDBPyConnection, game_id: str) -> dict:
    found = rows(conn, "SELECT * FROM games WHERE game_id = ?", [game_id])
    if not found:
        raise ValueError(f"Unknown game_id '{game_id}'")
    return found[0]


def tool_errors(fn: Callable[..., Any]) -> Callable[..., Any]:
    """Make expected errors (ValueError, incl. pydantic validation) readable by the calling agent.

    The MCP SDK hides the message of any other exception behind a generic "Error executing tool".
    """

    @wraps(fn)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return fn(*args, **kwargs)
        except ValueError as exc:
            raise ToolError(str(exc)) from exc

    return wrapper
