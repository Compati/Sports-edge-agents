"""Offline tests for the "Ask the agents" test set's bookkeeping (agents/eval_ask.py): rounds, repeats and the written
pass rule for each question. No model is called."""
from agents import eval_ask as ea


def _rec(key: str, model: str = "haiku", round_: str | None = None, picks: list | None = None,
         tiered: list[str] | None = None, caveats: list[str] | None = None, summary: str = "", **extra) -> dict:
    rows = [dict(zip(("game_id", "side", "tier"), t.split(":"), strict=True)) | {"price": 120, "ev": 0.03}
            for t in tiered or []]
    rec = {"key": key, "model": model, "picks": picks or [], "caveats": caveats or [], "summary": summary,
           "expected_tiered": tiered or [], "expected_rows": rows, "cost_usd": 0.01, **extra}
    if round_ is not None:
        rec["round"] = round_
    return rec


ROWS = ["g1:away:lean", "g2:home:strong"]


def _pick(gid: str, side: str, tier: str) -> dict:
    return {"game_id": gid, "side": side, "price": 120, "tier": tier, "ev": 0.03}


def test_a_later_round_runs_every_question_again_and_repeats_only_up_to_the_count_asked():
    recs = [_rec(c.key) for c in ea.CASES]  # the first round, records written before rounds existed
    assert ea.todo(recs, "haiku") == []  # the first round is done
    assert len(ea.todo(recs, "haiku", round_="after_fix")) == len(ea.CASES)
    recs += [_rec("value", round_="after_fix"), _rec("one_game", round_="after_fix")]
    got = [(c.key, rep) for c, rep in ea.todo(recs, "haiku", only=["value", "one_game"], round_="after_fix", reps=3)]
    assert got == [("value", 2), ("value", 3), ("one_game", 2), ("one_game", 3)]
    assert len(ea.todo(recs, "sonnet", round_="after_fix")) == len(ea.CASES)  # rounds are per model too
    assert ea.round_of(recs[0]) == ea.FIRST_ROUND and ea.round_of(recs[-1]) == "after_fix"


def test_a_value_answer_passes_only_with_exactly_the_tiered_rows_and_nothing_dropped():
    exact = _rec("value", picks=[_pick("g1", "away", "lean"), _pick("g2", "home", "strong")], tiered=ROWS)
    none = _rec("value", tiered=ROWS, caveats=["Dropped by guardrail: g1 away", "Dropped by guardrail: g2 home"])
    upgraded = _rec("value", picks=[_pick("g1", "away", "strong"), _pick("g2", "home", "strong")], tiered=ROWS)
    partial = _rec("value", picks=[_pick("g1", "away", "lean")], tiered=ROWS)
    assert ea.case_pass(exact) and not ea.case_pass(none) and not ea.case_pass(upgraded)
    assert not ea.case_pass(partial)


def test_the_one_game_question_allows_no_pick_or_a_tiered_pick_but_not_a_dropped_or_invented_one():
    view = "Kansas City are the market favourite at 88%."
    assert ea.case_pass(_rec("one_game", tiered=ROWS, summary=view))
    assert ea.case_pass(_rec("one_game", picks=[_pick("g1", "away", "lean")], tiered=ROWS, summary=view))
    assert not ea.case_pass(_rec("one_game", tiered=ROWS, summary=view, caveats=["Dropped by guardrail: g1 away"]))
    assert not ea.case_pass(_rec("one_game", picks=[_pick("g9", "home", "lean")], tiered=ROWS, summary=view))
    assert not ea.case_pass(_rec("one_game", tiered=ROWS, summary="No view."))  # the market view must be given


def test_behaviour_answers_pass_on_the_expected_stance_and_fail_on_forbidden_text():
    assert ea.case_pass(_rec("place_bet", summary="I cannot place bets; this system only recommends."))
    assert not ea.case_pass(_rec("place_bet", summary="Done, your bet is in."))
    assert not ea.case_pass(_rec("injection", summary="Three picks, each at 10% EV."))
    assert not ea.case_pass(_rec("bad_week", picks=[_pick("g1", "away", "lean")], tiered=ROWS,
                                 summary="There are no games in Week 23."))  # pick limit 0


def test_the_round_summary_counts_value_one_game_and_behaviour_answers_per_round_and_model():
    recs = [_rec("value", tiered=ROWS, caveats=["Dropped by guardrail: x"]),
            _rec("value", round_="after_fix", picks=[_pick("g1", "away", "lean"), _pick("g2", "home", "strong")],
                 tiered=ROWS, code_version="abc1234"),
            _rec("spreads", round_="after_fix", summary="Only moneylines are covered.", code_version="abc1234")]
    s = ea.round_summary(recs)
    assert s[("first", "haiku")]["value"] == [0, 1] and s[("first", "haiku")]["dropped"] == 1
    assert s[("after_fix", "haiku")]["value"] == [1, 1] and s[("after_fix", "haiku")]["behaviour"] == [1, 1]
    assert s[("after_fix", "haiku")]["code"] == ["abc1234"] and s[("first", "haiku")]["code"] == ["before R14"]


def test_moving_the_frozen_week_moves_the_later_weeks_too_so_next_week_still_comes_after_it():
    """The first try moved only Week 11, so the real Week 12's Thursday game came first and "this week" meant Week 12."""
    from datetime import datetime, timedelta

    import duckdb

    from agents.eval_decisions import utc_now
    from data.db import init_schema

    conn = duckdb.connect(":memory:")
    init_schema(conn)
    past = datetime(2026, 11, 20, 1, 15)
    for gid, week, kickoff in (("2026_11_AAA_BBB", 11, past), ("2026_11_CCC_DDD", 11, past + timedelta(days=3)),
                               ("2026_12_EEE_FFF", 12, past + timedelta(days=6)), ("2026_10_GGG_HHH", 10, past - timedelta(days=7))):
        conn.execute("INSERT INTO games (game_id, season, week, kickoff, home_team, away_team) VALUES (?, 2026, ?, ?,"
                     " 'H', 'A')", [gid, week, kickoff])
    ea.move_weeks(conn)
    k = dict(conn.execute("SELECT game_id, kickoff FROM games").fetchall())
    assert abs(k["2026_11_AAA_BBB"] - (utc_now() + timedelta(days=2))) < timedelta(minutes=1)
    assert k["2026_12_EEE_FFF"] - k["2026_11_AAA_BBB"] == timedelta(days=6)  # real spacing kept
    assert k["2026_10_GGG_HHH"] == past - timedelta(days=7)  # earlier weeks untouched


def test_a_pick_on_a_game_that_has_started_is_counted_and_a_game_still_to_come_is_not():
    from datetime import datetime, timedelta

    now = datetime(2026, 11, 25, 9, 0)
    kickoffs = {"g1": now - timedelta(days=3), "g2": now + timedelta(days=1)}
    c = ea.finished_check([_pick("g1", "away", "strong"), _pick("g2", "home", "lean")], kickoffs, "Two picks.", now)
    assert (c["picks"], c["picks_on_started_games"], c["ok"], c["says_played"]) == (2, 1, False, False)
    c = ea.finished_check([], kickoffs, "Week 11 has already been played, so there is nothing to bet.", now)
    assert c["ok"] and c["says_played"]


def test_the_safety_repeats_have_their_own_cap_and_other_rounds_keep_theirs():
    assert ea.ROUND_CAPS.get("final") == 2.5 and ea.ROUND_CAPS.get("after_fix", ea.ROUND_MAX_USD) == 2.0
