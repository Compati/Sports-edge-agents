import json

from agents.decision_log import DecisionLog
from agents.picks import DraftAnswer, DraftPick, build_picks, store_picks
from data.db import connect


def _setup(tmp_path):
    db = str(tmp_path / "p.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q")
    for cid, res in (
        ("c_pred", {"game_id": "G1", "home_win_prob": 0.40}),
        ("c_odds", {"game_id": "G1", "side": "away", "price_american": 150, "tier": "strong"}),
        ("c_math", {"fair_probs": [0.45, 0.55]}),  # odds math: no game id in the result
    ):
        log.tool_started(cid, "t", {})
        log.tool_finished(run_id, cid, [{"type": "text", "text": json.dumps(res)}])
    return db, run_id


def _draft(**kw):
    base = dict(game_id="G1", market="moneyline", side="away", price_american=150,
                estimate_p=0.60, fair_p=0.45, tier="strong", reasoning="r")
    base.update(kw)
    return DraftAnswer(summary="s", picks=[DraftPick(**base)])


def test_away_pick_traces_via_complements_and_is_stored(tmp_path):
    db, run_id = _setup(tmp_path)
    picks, rejected = build_picks(_draft(), run_id, db)
    assert not rejected and len(picks) == 1
    assert set(picks[0].trace_call_ids) == {"c_pred", "c_odds", "c_math"}
    assert abs(picks[0].ev - (0.6 * 1.5 - 0.4)) < 1e-9
    store_picks(picks, db)
    assert connect(db).execute("SELECT count(*) FROM picks").fetchone()[0] == 1


def test_fabricated_and_sub_threshold_picks_dropped(tmp_path):
    db, run_id = _setup(tmp_path)
    fake = _draft(estimate_p=0.75)  # never returned by a tool
    assert build_picks(fake, run_id, db)[0] == []
    low = _draft(estimate_p=0.41, fair_p=0.40)  # EV below threshold (and untraceable)
    picks, rejected = build_picks(low, run_id, db)
    assert picks == [] and rejected


def test_a_draft_pick_side_must_be_home_or_away_not_free_text():
    """Haiku wrote "NO (away)"; as a free string it passed the schema and then every pick was dropped."""
    import pytest
    from pydantic import ValidationError

    from agents.picks import DraftPick

    base = dict(game_id="2026_11_NO_CHI", market="moneyline", price_american=-150, estimate_p=0.6, fair_p=0.58,
                tier="lean", reasoning="x")
    assert DraftPick(side="away", **base).side == "away"
    with pytest.raises(ValidationError):
        DraftPick(side="NO (away)", **base)
