import json
from datetime import datetime

from agents.decision_log import DecisionLog
from agents.guardrail import check_picks
from contracts.odds import expected_value
from contracts.pick import Pick


def _pick(run_id, call_id, **kw):
    model_p, fair_p, price = 0.60, 0.52, 100
    base = dict(
        run_id=run_id, game_id="2023_05_DEN_LV", market="moneyline", side="home",
        price_american=price, model_p=model_p, fair_p=fair_p, edge=model_p - fair_p,
        ev=expected_value(model_p, price), threshold=0.03, reasoning="r",
        trace_call_ids=[call_id], model_version="elo_v1", created_at=datetime(2024, 1, 1),
    )
    base.update(kw)
    return Pick(**base)


def _logged(tmp_path, result, error=None):
    db = str(tmp_path / "g.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q")
    log.tool_started("c1", "mcp__model__predict", {})
    log.tool_finished(run_id, "c1", [{"type": "text", "text": json.dumps(result)}], error)
    return db, run_id


def test_accepts_traceable_pick(tmp_path):
    db, run_id = _logged(tmp_path, {"model_p": 0.6, "fair_p": 0.52, "price_american": 100})
    (v,) = check_picks([_pick(run_id, "c1")], db)
    assert v.ok, v.problems


def test_rejects_fabricated_number(tmp_path):
    db, run_id = _logged(tmp_path, {"model_p": 0.6, "fair_p": 0.52, "price_american": 100})
    p = _pick(run_id, "c1", model_p=0.66, edge=0.66 - 0.52, ev=expected_value(0.66, 100))
    (v,) = check_picks([p], db)
    assert not v.ok and "model_p" in v.problems[0]


def test_rejects_unknown_and_failed_calls(tmp_path):
    db, run_id = _logged(tmp_path, {"model_p": 0.6}, error="boom")
    assert not check_picks([_pick(run_id, "c1")], db)[0].ok
    assert not check_picks([_pick(run_id, "nope")], db)[0].ok
