"""The price-freshening helpers used by the drills and the live evaluation must work on a machine not set to UTC.

The database stores naive UTC timestamps. DuckDB's `now()` cast to TIMESTAMP is LOCAL time, so shifting prices to
"now" with it lands them hours in the past on a machine in America/Chicago (6 hours: exactly the stale-price limit,
so every confidence gets capped at 3, which is what freshening was meant to prevent). Found when the first live
evaluation plan was capped from its second run on; the drills never showed it because they ran in a UTC container.
"""
from datetime import UTC, datetime, timedelta

import duckdb
import pytest

from data.db import init_schema


def _db() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    init_schema(conn)
    conn.execute("SET TimeZone = 'America/Chicago'")
    conn.execute("INSERT INTO games (game_id, season, week, kickoff, home_team, away_team) VALUES"
                 " ('2026_11_AAA_BBB', 2026, 11, ?, 'BBB', 'AAA')", [datetime(2026, 11, 22, 18)])
    old = datetime(2026, 11, 15, 21, 54)
    for side, price in (("home", -150), ("away", 130)):
        conn.execute("INSERT INTO odds VALUES (?, '2026_11_AAA_BBB', 'fd', 'moneyline', ?, NULL, ?, ?, FALSE,"
                     " 'odds_api', FALSE)", [f"o-{side}", side, price, old])
    return conn


def _age(conn) -> timedelta:
    newest = conn.execute("SELECT max(captured_at) FROM odds").fetchone()[0]
    return datetime.now(UTC).replace(tzinfo=None) - newest


def test_the_live_evaluation_freshens_prices_to_utc_now():
    from agents.eval_live import freshen_each_feed

    conn = _db()
    freshen_each_feed(conn, 2026, 11)
    assert abs(_age(conn)) < timedelta(minutes=5)


@pytest.mark.xfail(strict=True, reason="failure_drills.freshen_prices shifts to DuckDB's local now(), not UTC: on a "
                                       "machine in America/Chicago the prices end up 6 hours old (the stale limit)")
def test_the_drills_freshen_prices_to_utc_now():
    from agents.failure_drills import freshen_prices

    conn = _db()
    freshen_prices(conn, 2026, 11)
    assert abs(_age(conn)) < timedelta(minutes=5)
