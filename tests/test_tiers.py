"""Confidence tiers: assigned in code, and the agent can lower a tier but never raise it."""
import copy
import json

import pytest

from agents import demo
from contracts.tiers import tier_for


@pytest.mark.parametrize("ev, books, tier", [
    (0.057, 5, "strong"), (0.03, 3, "strong"), (0.057, 2, "lean"),  # thin consensus caps at lean
    (0.028, 5, "lean"), (0.01, 4, "lean"), (0.0099, 4, None), (-0.04, 6, None),
])
def test_tier_for(ev, books, tier):
    assert tier_for(ev, books) == tier


def _golden():
    return json.loads(demo.GOLDEN_PATH.read_text(encoding="utf-8"))


def _pick(g, game):
    return next(p for p in g["draft"]["picks"] if p["game_id"].endswith(game))


def test_recorded_run_has_strong_and_lean_picks_with_floors(tmp_path):
    ans = demo.replay(str(tmp_path / "d.duckdb"))
    assert [(p.tier, round(p.threshold, 2)) for p in ans.picks] == [
        ("strong", 0.03), ("lean", 0.01), ("lean", 0.01)]
    assert all(p.ev >= p.threshold for p in ans.picks)


def test_a_pick_cannot_claim_a_higher_tier_than_its_ev(tmp_path):
    g = copy.deepcopy(_golden())
    _pick(g, "TB_CHI")["tier"] = "strong"  # EV is about 2.8%: lean at best
    ans = demo.replay(str(tmp_path / "d.duckdb"), golden=g)
    assert "2026_09_TB_CHI" not in {p.game_id for p in ans.picks}
    assert any("does not support a strong pick" in c for c in ans.caveats)


def test_a_tier_the_tools_never_reported_is_dropped(tmp_path):
    g = copy.deepcopy(_golden())
    _pick(g, "NYJ_KC")["tier"] = "lean"  # real EV supports it, but the scan said strong
    ans = demo.replay(str(tmp_path / "d.duckdb"), golden=g)
    assert "2026_09_NYJ_KC" not in {p.game_id for p in ans.picks}
    assert any("does not appear in any tool result" in c for c in ans.caveats)


def test_below_the_lean_floor_is_not_a_pick(tmp_path):
    g = copy.deepcopy(_golden())
    p = _pick(g, "LA_WAS")
    p["estimate_p"] = p["fair_p"] = 0.2  # EV at +215 would be negative
    ans = demo.replay(str(tmp_path / "d.duckdb"), golden=g)
    assert "2026_09_LA_WAS" not in {x.game_id for x in ans.picks}
