"""Public hosting: a cold start builds the database, visitors cannot spend credit, replays stay isolated."""
from __future__ import annotations

import gzip
from pathlib import Path

import pytest
from streamlit.testing.v1 import AppTest

from data import bootstrap
from data.db import connect, init_schema

ROOT = Path(__file__).resolve().parent.parent
APP = str(ROOT / "app" / "main.py")
PASSCODE = "correct horse battery staple"


def _source_db(path: Path) -> str:
    conn = connect(str(path))
    init_schema(conn)
    conn.execute(
        "INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status, is_synthetic)"
        " VALUES ('g1', 2025, 1, 'REG', 'KC', 'BAL', '2025-09-05 00:20:00', 'final', FALSE)")
    for book, source in (("nflverse", "nflverse"), ("dk", "odds_api")):
        conn.execute("INSERT INTO odds VALUES (?, 'g1', ?, 'moneyline', 'home', NULL, -150, '2025-09-04 12:00:00',"
                     " TRUE, ?, FALSE)", [f"o:{book}", book, source])
    conn.execute("INSERT INTO rag_docs VALUES ('inj:1', 'injury', 'KC', 'g1', '2025-09-03 12:00:00', 't', 'b', NULL, FALSE)")
    conn.execute("INSERT INTO rag_docs VALUES ('news:1', 'news', 'KC', 'g1', '2025-09-03 12:00:00', 't', 'b', NULL, FALSE)")
    conn.execute("INSERT INTO agent_runs (run_id, started_at, question) VALUES ('r1', now(), 'private question')")
    conn.close()
    return str(path)


def test_snapshot_keeps_history_only_and_restores_it(tmp_path):
    out = tmp_path / "h.duckdb.gz"
    counts = bootstrap.build_snapshot(_source_db(tmp_path / "src.duckdb"), out)
    assert counts["games"] == 1 and counts["odds"] == 1 and counts["rag_docs"] == 1  # nflverse odds, injury docs only
    with gzip.open(out) as f:
        assert f.read(8)  # a real gzip file
    db = str(tmp_path / "restored.duckdb")
    assert not bootstrap.database_ready(db)
    bootstrap.restore_snapshot(db, out)
    assert bootstrap.database_ready(db)
    conn = connect(db, read_only=True)
    assert conn.execute("SELECT count(*) FROM agent_runs").fetchone()[0] == 0  # nothing private travels
    assert conn.execute("SELECT kind FROM rag_docs").fetchall() == [("injury",)]


def test_the_committed_snapshot_restores_and_has_history(tmp_path):
    db = str(tmp_path / "boot.duckdb")
    log = bootstrap.bootstrap(db, refresh=False)  # no network: snapshot plus collected/ only
    assert "restored the history snapshot" in log and "imported collected/" in log
    conn = connect(db, read_only=True)
    seasons = {r[0] for r in conn.execute("SELECT DISTINCT season FROM games").fetchall()}
    assert {2018, 2025} <= seasons
    assert conn.execute("SELECT count(*) FROM odds WHERE source = 'odds_api'").fetchone()[0] > 0


def test_requirements_txt_matches_pyproject():
    import re
    import tomllib

    declared = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]["dependencies"]
    names = {re.split(r"[<>=!~\[ ]", d, maxsplit=1)[0].lower().replace("_", "-") for d in declared}
    listed = {re.split(r"[<>=!~\[ ]", ln.strip(), maxsplit=1)[0].lower().replace("_", "-")
              for ln in (ROOT / "requirements.txt").read_text(encoding="utf-8").splitlines()
              if ln.strip() and not ln.startswith("#")}
    assert names == listed, f"requirements.txt and pyproject.toml disagree: {names ^ listed}"


@pytest.fixture
def public(tmp_path, monkeypatch):
    st_cache_clear()
    db = str(tmp_path / "live.duckdb")
    bootstrap.bootstrap(db, refresh=False)
    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.setenv("APP_PASSCODE", PASSCODE)
    monkeypatch.setenv("DB_PATH", db)
    monkeypatch.chdir(tmp_path)  # replay databases land in ./var/replays
    monkeypatch.delenv("DEMO_MODE", raising=False)
    return db


def st_cache_clear():
    import streamlit as st

    st.cache_resource.clear()
    st.cache_data.clear()


def _buttons(at):
    return [b.label for b in at.button]


def test_visitor_sees_replay_and_no_live_run_button(public):
    at = AppTest.from_file(APP, default_timeout=60).run()
    assert not at.exception
    assert "Replay recorded run" in _buttons(at) and "Run agents" not in _buttons(at)
    assert any("passcode-gated" in c.value for c in at.caption)
    assert not any(public in c.value for c in at.caption)  # the database path is not shown publicly


def test_visitor_replay_does_not_touch_the_live_database(public):
    before = Path(public).stat().st_size
    at = AppTest.from_file(APP, default_timeout=60).run()
    at.button[[b.label for b in at.button].index("Replay recorded run")].click().run()
    assert not at.exception
    assert any("2026_09_NYJ_KC" in m.value for m in at.markdown)  # the replay answer and picks are shown
    assert at.session_state["run_db"].startswith("var/replays/")
    conn = connect(public, read_only=True)
    assert conn.execute("SELECT count(*) FROM agent_runs WHERE demo_mode").fetchone()[0] == 0
    conn.close()
    assert Path(public).stat().st_size == before


def test_wrong_passcode_stays_locked_and_right_one_unlocks(public):
    at = AppTest.from_file(APP, default_timeout=60).run()
    next(t for t in at.text_input if t.label == "Passcode").set_value("guess").run()
    next(b for b in at.button if b.label == "Unlock live runs").click().run()
    assert any("Wrong passcode" in e.value for e in at.error) and "Run agents" not in _buttons(at)
    box = next(x for x in at.expander if x.label == "Instructor / owner access")
    assert box.proto.expanded  # stays open, so the message is visible (it collapsed once, hiding the error)
    next(t for t in at.text_input if t.label == "Passcode").set_value(PASSCODE).run()
    next(b for b in at.button if b.label == "Unlock live runs").click().run()
    assert not at.exception and "Run agents" in _buttons(at)


def test_passcode_attempts_are_limited_per_session(public, monkeypatch):
    at = AppTest.from_file(APP, default_timeout=60).run()
    for _ in range(6):
        next(t for t in at.text_input if t.label == "Passcode").set_value("nope").run()
        next(b for b in at.button if b.label == "Unlock live runs").click().run()
    assert any("Too many attempts" in e.value for e in at.error)
    next(t for t in at.text_input if t.label == "Passcode").set_value(PASSCODE).run()
    next(b for b in at.button if b.label == "Unlock live runs").click().run()
    assert "Run agents" not in _buttons(at)  # even the right passcode is refused after the limit


def test_no_passcode_configured_means_nobody_can_unlock(public, monkeypatch):
    monkeypatch.delenv("APP_PASSCODE")
    at = AppTest.from_file(APP, default_timeout=60).run()
    next(t for t in at.text_input if t.label == "Passcode").set_value("").run()
    next(b for b in at.button if b.label == "Unlock live runs").click().run()
    assert "Run agents" not in _buttons(at)


def test_public_start_builds_a_missing_database(tmp_path, monkeypatch):
    st_cache_clear()
    db = tmp_path / "var" / "fresh.duckdb"
    monkeypatch.setenv("PUBLIC_MODE", "1")
    monkeypatch.setenv("DB_PATH", str(db))
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEMO_MODE", raising=False)
    from data import refresh

    monkeypatch.setattr(refresh, "default_steps", lambda *a, **k: [])  # no network in tests
    at = AppTest.from_file(APP, default_timeout=120).run()
    assert not at.exception and bootstrap.database_ready(str(db))
