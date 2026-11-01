from datetime import datetime

import pytest
from pydantic import ValidationError

from contracts.agents import DISCLAIMER, AgentRequest, OrchestratorAnswer
from contracts.pick import Pick
from contracts.tools import TOOLS
from contracts.types import AgentName, make_game_id

README_TOOLS = {
    "get_team_games", "get_player_logs", "get_rest_days",
    "get_current_odds", "get_line_history", "implied_prob",
    "predict", "backtest", "model_info",
}  # fmt: skip


def make_pick(**over):
    base = dict(
        run_id="r1", game_id="2024_05_DEN_LV", market="moneyline", side="home",
        price_american=-110, model_p=0.60, fair_p=0.52, edge=0.08,
        ev=0.60 * (100 / 110) - 0.40, threshold=0.03, reasoning="Model likes the home side.",
        trace_call_ids=["c1", "c2"], model_version="elo_v1", created_at=datetime(2024, 10, 6),
    )  # fmt: skip
    base.update(over)
    return Pick(**base)


def test_game_id():
    assert make_game_id(2024, 5, "den", "lv") == "2024_05_DEN_LV"


def test_readme_tools_all_registered():
    assert README_TOOLS <= set(TOOLS)
    assert {TOOLS[t].server for t in README_TOOLS} == {"stats", "odds", "model"}


def test_tool_models_generate_json_schema():
    for spec in TOOLS.values():
        spec.request.model_json_schema()
        spec.response.model_json_schema()


def test_valid_pick():
    assert make_pick().edge == pytest.approx(0.08)


@pytest.mark.parametrize(
    "over",
    [
        dict(side="over"),  # wrong side for moneyline
        dict(market="spread"),  # spread needs a line
        dict(line=-3.5),  # moneyline must not have a line
        dict(trace_call_ids=[]),  # untraced
        dict(edge=0.5),  # edge != model_p - fair_p
        dict(ev=0.30),  # ev inconsistent with model_p/price
        dict(price_american=50),  # not valid American odds
        dict(threshold=0.30),  # ev below threshold
        dict(model_p=1.0),
    ],
)
def test_invalid_picks_rejected(over):
    with pytest.raises((ValidationError, ValueError)):
        make_pick(**over)


def test_answer_carries_disclaimer():
    ans = OrchestratorAnswer(run_id="r1", question="Any value?", summary="None.")
    assert ans.disclaimer == DISCLAIMER and ans.picks == []


def test_agent_request():
    AgentRequest(run_id="r1", agent=AgentName.ODDS, task="Get odds", params={"week": 5})


def test_datetimes_are_serialised_with_an_explicit_utc_offset():
    """MCP clients (Claude Code) reject `date-time` strings without an offset."""
    import json
    from datetime import UTC, datetime

    from contracts.tools import GetCurrentOddsResponse, OddsQuote

    quote = OddsQuote(game_id="g", book="b", market="moneyline", side="home", line=None,
                      price_american=-110, captured_at=datetime(2024, 1, 2, 3, 4, 5),
                      is_closing=False, source="x", is_synthetic=False)
    resp = GetCurrentOddsResponse(quotes=[quote], fetched_at=datetime(2024, 1, 2, tzinfo=UTC),
                                  result_source="cache")
    out = json.loads(resp.model_dump_json())
    assert out["quotes"][0]["captured_at"] == "2024-01-02T03:04:05Z"
    assert out["fetched_at"] == "2024-01-02T00:00:00Z"
