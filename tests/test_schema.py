import duckdb
import pytest

from contracts.pick import Pick
from data.db import connect, init_schema

TABLES = {
    "games", "team_stats", "player_logs", "game_qbs", "game_injuries", "slate_snapshots", "name_map", "odds", "model_versions", "features",
    "predictions", "rag_docs", "agent_runs", "tool_calls", "picks", "pick_outcomes", "lessons",
}  # fmt: skip


@pytest.fixture()
def conn():
    c = connect(":memory:")
    init_schema(c)
    yield c
    c.close()


def columns(conn, table):
    return {r[0] for r in conn.execute(f"DESCRIBE {table}").fetchall()}


def test_all_tables_and_view_exist(conn):
    names = {r[0] for r in conn.execute("SHOW TABLES").fetchall()}
    assert TABLES | {"line_history"} <= names


def test_init_is_idempotent(conn):
    init_schema(conn)


def test_pick_model_fields_are_columns_of_picks(conn):
    # pick_id is assigned on insert; everything else must have a column.
    assert set(Pick.model_fields) <= columns(conn, "picks")


def test_check_constraints_reject_bad_rows(conn):
    with pytest.raises(duckdb.ConstraintException):
        conn.execute(
            "INSERT INTO odds VALUES ('o1','g','dk','moneyline','home',NULL,50,now(),false,'x',true)"
        )
    with pytest.raises(duckdb.ConstraintException):
        conn.execute(
            "INSERT INTO odds VALUES ('o2','g','dk','parlay','home',NULL,-110,now(),false,'x',true)"
        )


def test_line_history_view_orders_by_time(conn):
    ins = "INSERT INTO odds VALUES (?,'g','dk','spread','home',-3.5,-110,?,false,'synthetic',true)"
    conn.execute(ins, ["o2", "2024-10-05 12:00:00"])
    conn.execute(ins, ["o1", "2024-10-04 12:00:00"])
    rows = conn.execute("SELECT captured_at FROM line_history").fetchall()
    assert rows[0][0] < rows[1][0]
