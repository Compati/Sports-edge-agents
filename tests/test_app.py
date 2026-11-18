import json
from pathlib import Path

from streamlit.testing.v1 import AppTest

from agents.decision_log import DecisionLog
from agents.picks import DraftAnswer, DraftPick, build_picks, store_picks

APP = str(Path(__file__).resolve().parent.parent / "app" / "main.py")


def test_app_renders_empty_and_with_picks(tmp_path, monkeypatch):
    db = str(tmp_path / "a.duckdb")
    monkeypatch.setenv("DB_PATH", db)
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception and at.info  # no database yet

    log = DecisionLog(db)
    run_id = log.start_run("q")
    for cid, res in (("a", {"game_id": "G1", "home_win_prob": 0.4}),
                     ("b", {"game_id": "G1", "side": "away", "price_american": 150, "fair_p": 0.45,
                           "tier": "strong"})):
        log.tool_started(cid, "t", {})
        log.tool_finished(run_id, cid, [{"type": "text", "text": json.dumps(res)}])
    log.finish_run(run_id, "ok", "done")
    draft = DraftAnswer(summary="s", picks=[DraftPick(
        game_id="G1", market="moneyline", side="away", price_american=150, estimate_p=0.6,
        fair_p=0.45, tier="strong", reasoning="because")], )
    picks, _ = build_picks(draft, run_id, db, is_synthetic=True)
    store_picks(picks, db)

    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert any("DEMO DATA" in w.value for w in at.warning)
    assert any("G1" in m.value for m in at.markdown)


def test_app_reads_dotenv(tmp_path, monkeypatch):
    (tmp_path / ".env").write_text("DEMO_MODE=1\n")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("DEMO_MODE")
    at = AppTest.from_file(APP, default_timeout=30).run()
    assert not at.exception
    assert any("DEMO MODE" in w.value for w in at.warning)
