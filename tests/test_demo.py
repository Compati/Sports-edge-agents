"""Demo mode replays a recording offline, and the guardrail still bites on it."""
import copy
import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from agents import demo
from agents.orchestrator import run

APP = str(Path(__file__).resolve().parent.parent / "app" / "main.py")


def _golden() -> dict:
    return json.loads(demo.GOLDEN_PATH.read_text(encoding="utf-8"))


def test_replay_is_offline_and_keeps_the_real_pick(tmp_path):
    db = str(tmp_path / "d.duckdb")
    ans = demo.replay(db)
    assert ans.demo_mode and [p.tier for p in ans.picks] == ["strong", "lean", "lean"]
    pick = ans.picks[0]  # strong first, then lean by EV
    assert pick.game_id == "2026_09_NYJ_KC" and pick.price_american == 450
    assert not any("Dropped by guardrail" in c for c in ans.caveats)
    from data.db import connect

    conn = connect(db, read_only=True)
    assert conn.execute("SELECT demo_mode, prompt_version FROM agent_runs").fetchall() == [
        (True, demo.PROMPT_VERSION)]
    agents = {r[0] for r in conn.execute("SELECT DISTINCT agent FROM tool_calls").fetchall()}
    assert {"orchestrator", "stats_analyst"} <= agents  # the sub-agent attribution is preserved


def test_replay_rebuilds_the_database_each_time(tmp_path):
    db = str(tmp_path / "d.duckdb")
    demo.replay(db)
    demo.replay(db)  # same call ids again: must not collide
    from data.db import connect

    assert connect(db, read_only=True).execute("SELECT count(*) FROM picks").fetchone() == (3,)


def test_fabricated_price_is_dropped_and_reported(tmp_path):
    g = copy.deepcopy(_golden())
    g["draft"]["picks"][0]["price_american"] = 777  # no tool ever returned this price
    ans = demo.replay(str(tmp_path / "d.duckdb"), golden=g)
    assert [p.tier for p in ans.picks] == ["lean", "lean"]  # the other two picks are unaffected
    assert any(c.startswith("Dropped by guardrail: 2026_09_NYJ_KC") for c in ans.caveats)


def test_fabricated_probability_is_dropped_and_reported(tmp_path):
    g = copy.deepcopy(_golden())
    g["draft"]["picks"][0]["fair_p"] = 0.35  # real price, invented market probability
    g["draft"]["picks"][0]["estimate_p"] = 0.35
    ans = demo.replay(str(tmp_path / "d.duckdb"), golden=g)
    assert "2026_09_NYJ_KC" not in {p.game_id for p in ans.picks}
    assert any("Dropped by guardrail" in c for c in ans.caveats)


def test_invented_document_id_is_not_cited(tmp_path):
    g = copy.deepcopy(_golden())
    g["draft"]["picks"][0]["context_doc_ids"] = ["news:doesnotexist:NYJ"]
    ans = demo.replay(str(tmp_path / "d.duckdb"), golden=g)
    assert len(ans.picks) == 3 and ans.picks[0].context_doc_ids == []


def test_failed_tool_call_cannot_back_a_pick(tmp_path):
    g = copy.deepcopy(_golden())
    for c in g["tool_calls"]:
        c["error"] = "boom"
    ans = demo.replay(str(tmp_path / "d.duckdb"), golden=g)
    assert ans.picks == []


def test_orchestrator_run_replays_when_demo_mode_is_set(tmp_path, monkeypatch):
    import asyncio

    monkeypatch.setenv("DEMO_MODE", "1")
    ans = asyncio.run(run("anything", str(tmp_path / "d.duckdb")))
    assert ans.demo_mode and ans.picks


def test_app_demo_mode_shows_badge_and_replays(tmp_path, monkeypatch):
    monkeypatch.setenv("DEMO_MODE", "1")
    monkeypatch.chdir(tmp_path)  # the demo database lands in ./var/demo.duckdb
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception and any("DEMO MODE" in w.value for w in at.warning)
    at.button[0].click().run()
    assert not at.exception
    assert any("2026_09_NYJ_KC" in m.value for m in at.markdown)
