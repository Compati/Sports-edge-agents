"""Offline tests for the answer-keyed decision test (agents/eval_decisions.py). No model calls.

They pin what the evaluation itself must get right before any live run: the key's schema is strict, Codex's answer is
checked but never corrected, a changed key is refused, the planted documents and prices are exactly what the tools
then return (and nothing published after kickoff leaks), the rule baselines do what their docstrings say, and the
scorer and threshold apply the pre-registered rule.
"""
import json
from datetime import timedelta

import duckdb
import pytest

from agents import eval_decisions as ed
from contracts.odds import devig_two_way
from contracts.tools import GetGameContextRequest
from data.db import init_schema
from mcp_servers.common import Database
from mcp_servers.context import get_game_context

GID = "2026_11_AAA_BBB"  # AAA at BBB; BBB (home) is the favourite in these fixtures


def _db() -> duckdb.DuckDBPyConnection:
    conn = duckdb.connect(":memory:")
    init_schema(conn)
    now = ed.utc_now()
    for gid, home, away in ((GID, "BBB", "AAA"), ("2026_11_CCC_DDD", "DDD", "CCC")):
        conn.execute("INSERT INTO games (game_id, season, week, kickoff, home_team, away_team) VALUES (?, 2026, 11, ?, ?,"
                     " ?)", [gid, now + timedelta(days=2), home, away])
    for book in ("b1", "b2", "b3"):
        for hours in (30, 2):
            for side, price in (("home", -233), ("away", 190)):  # BBB about 0.69 to win
                conn.execute("INSERT INTO odds (odds_id, game_id, book, market, side, line, price_american, captured_at,"
                             " is_closing, source, is_synthetic) VALUES (?, ?, ?, 'moneyline', ?, NULL, ?, ?, FALSE,"
                             " 'odds_api', FALSE)", [f"{book}-{side}-{hours}", GID, book, side, price,
                                                     now - timedelta(hours=hours)])
    conn.execute("INSERT INTO rag_docs (doc_id, kind, team, game_id, published_at, title, body, source_url, is_synthetic)"
                 " VALUES ('inj:2026:11:BBB', 'injury', 'BBB', ?, ?, 'real report', 'BBB injury report. OUT: Real"
                 " Player (QB, Knee)', NULL, FALSE)", [GID, now - timedelta(hours=10)])
    return conn


def _case(i: int = 1, **over) -> dict:
    case = {
        "case_id": i, "slug": f"case-{i}", "coverage": "starting QB out", "game_id": GID, "favourite": "BBB",
        "docs": [{"kind": "injury", "team": "BBB", "title": "BBB injuries, 2026 week 11: 1 out",
                  "body": "BBB injury report, 2026 week 11 (vs AAA). OUT: Tom Vale (QB, Ankle)", "hours_ago": 6},
                 {"kind": "injury", "team": "AAA", "title": "AAA injuries, 2026 week 11: 0 out",
                  "body": "AAA injury report, 2026 week 11 (vs BBB).", "hours_ago": 7}],
        "market": {"open_favourite_p": None, "exchange_favourite_p": None},
        "expected": {
            "context": {"favourite_impact": ["major"], "underdog_impact": ["none"], "delta_min": -3, "delta_max": -2,
                        "flip_plausible": None, "must_cite": ["Tom Vale"], "must_not_cite": [],
                        "unknowns_required": False},
            "skeptic": {"objection": "optional", "min_severity": None, "max_severity": "high", "allowed_kinds": []},
            "final": {"move_min": -4, "move_max": -2, "flip_allowed": True}},
        "rationale": "The starting QB is out."}
    case.update(over)
    return case


GAMES = {GID: {"game_id": GID, "home_team": "BBB", "away_team": "AAA", "market_team": "BBB", "market_p": 0.9,
               "skeptic_candidate": True}}


def test_the_schema_given_to_codex_is_strict():
    schema = ed.strict_schema()

    def walk(node):
        if isinstance(node, dict):
            if "properties" in node:
                assert node["required"] == list(node["properties"]) and node["additionalProperties"] is False
            for v in node.values():
                walk(v)
        elif isinstance(node, list):
            for v in node:
                walk(v)

    walk(schema)
    text = json.dumps(schema)
    assert '"minimum"' not in text and '"minItems"' not in text
    assert "title" in schema["$defs"]["DocSpec"]["properties"]  # a property NAMED title survives the clean-up


def test_an_answer_is_checked_and_problems_are_reported_not_corrected():
    good = ed.CodexOutput.model_validate({"cases": [_case(i) for i in range(1, 11)]})
    assert ed.check_answer(good, GAMES) == []
    bad = [_case(i) for i in range(1, 11)]
    bad[0]["expected"]["context"]["delta_min"] = 1
    bad[1]["expected"]["context"]["must_cite"] = ["Nobody Here"]
    bad[2]["favourite"] = "AAA"
    bad[3]["docs"][0]["team"] = "ZZZ"
    problems = ed.check_answer(ed.CodexOutput.model_validate({"cases": bad}), GAMES)
    assert any("delta_min > delta_max" in p for p in problems)
    assert any("Nobody Here" in p for p in problems)
    assert any("market favourite is BBB" in p for p in problems)
    assert any("ZZZ" in p for p in problems)
    with pytest.raises(ValueError):  # nine cases is not a key
        ed.CodexOutput.model_validate({"cases": [_case(i) for i in range(1, 10)]})


def test_a_key_that_changed_after_it_was_locked_is_refused(tmp_path):
    key, sha = tmp_path / "key.json", tmp_path / "key.sha256"
    key.write_text(json.dumps({"meta": {}, "thresholds": ed.THRESHOLDS, "cases": [_case(1)]}), encoding="utf-8")
    sha.write_text(ed.sha256(key), encoding="utf-8")
    _k, cases, digest = ed.load_key(key, sha)
    assert cases[0].game_id == GID and len(digest) == 64
    key.write_text(key.read_text(encoding="utf-8").replace('"delta_max": -2', '"delta_max": 0'), encoding="utf-8")
    with pytest.raises(SystemExit):
        ed.load_key(key, sha)


def test_planted_documents_replace_the_games_own_and_nothing_after_kickoff_or_from_another_game_leaks():
    conn = _db()
    case = ed.Case.model_validate(_case(1))
    ids = ed.plant_docs(conn, 1, GID, case.docs)
    assert ids[0] == "inj:2026:11:BBB"  # the newest report takes the real report's id format
    kickoff = conn.execute("SELECT kickoff FROM games WHERE game_id = ?", [GID]).fetchone()[0]
    conn.execute("INSERT INTO rag_docs VALUES ('news:late:BBB', 'news', 'BBB', ?, ?, 'after', 'Tom Vale scored 3 TDs',"
                 " NULL, FALSE)", [GID, kickoff + timedelta(hours=1)])
    conn.execute("INSERT INTO rag_docs VALUES ('news:other:DDD', 'news', 'DDD', '2026_11_CCC_DDD', ?, 'other game',"
                 " 'not this game', NULL, FALSE)", [ed.utc_now() - timedelta(hours=1)])
    res = get_game_context(Database(conn=conn), GetGameContextRequest(game_id=GID))
    got = {d.doc_id for d in res.docs}
    assert got == set(ids)  # the real report is gone, the late and the other-game documents never appear
    assert all("Real Player" not in d.body for d in res.docs)


def test_planted_opening_prices_move_the_line_and_planted_exchange_quotes_open_a_gap():
    from mcp_servers.model import _line_moves
    from model.consensus import venue_views

    conn = _db()
    first, last = _line_moves(conn, [GID])[GID]
    assert abs(first - last) < 1e-9  # no movement in the fixture
    ed.plant_market(conn, GID, "home", ed.MarketSpec(open_favourite_p=0.78, exchange_favourite_p=0.78))
    first, last = _line_moves(conn, [GID])[GID]
    assert first == pytest.approx(0.78, abs=0.01) and last - first <= -0.04  # what get_game_evidence calls line_move
    views = venue_views(conn, [GID])[GID]
    assert all(v.usable and v.home_p == pytest.approx(0.78, abs=0.005) for v in views.values())
    assert set(views) == {"kalshi", "polymarket"}


def test_prices_round_trip_through_the_no_vig_consensus():
    for p in (0.55, 0.7, 0.9):
        assert devig_two_way(ed.american(p), ed.american(1 - p))[0] == pytest.approx(p, abs=0.01)


def test_moving_the_week_keeps_its_order_and_puts_the_first_game_two_days_out():
    conn = _db()
    conn.execute("UPDATE games SET kickoff = kickoff - INTERVAL 10 DAY, status = 'final'")
    conn.execute("UPDATE games SET kickoff = kickoff + INTERVAL 3 HOUR WHERE game_id = '2026_11_CCC_DDD'")
    ed.shift_kickoffs(conn, 2026, 11)
    (k1, s1), (k2, _s2) = conn.execute("SELECT kickoff, status FROM games ORDER BY game_id").fetchall()
    assert abs((k1 - ed.utc_now()) - ed.FIRST_KICKOFF_IN) < timedelta(minutes=1)
    assert k2 - k1 == timedelta(hours=3) and s1 == "scheduled"


def test_swapping_teams_moves_every_document_to_the_other_team_but_keeps_the_players():
    case = ed.Case.model_validate(_case(1))
    swapped = ed.swap_teams(case.docs, "BBB", "AAA")
    assert [d.team for d in swapped] == ["AAA", "BBB"]
    assert swapped[0].title.startswith("AAA injuries") and "(vs BBB)" in swapped[0].body
    assert "Tom Vale (QB, Ankle)" in swapped[0].body


REPORT = "BBB injury report, 2026 week 11 (vs AAA). OUT: Tom Vale (QB, Ankle); Ray Moss Jr. (RB, Knee) QUESTIONABLE: Ed Pine (CB, Hip)"


def _docs(body: str, kind: str = "injury", team: str = "BBB") -> list[dict]:
    return [{"kind": kind, "team": team, "body": body}]


def test_the_report_parser_reads_sections_positions_and_suffixed_names():
    rep = ed.parse_report(REPORT)
    assert rep["out"] == [("Tom Vale", "QB"), ("Ray Moss Jr.", "RB")]
    assert rep["questionable"] == [("Ed Pine", "CB")] and rep["doubtful"] == []


@pytest.mark.parametrize(("body", "kind", "fav", "delta", "flip"), [
    (REPORT, "injury", "major", -2, True),                                         # QB out
    ("BBB injury report. OUT: Sam Reed (QB, Shoulder)", "injury", "major", -2, True),  # a BACKUP QB: the rule cannot tell
    ("BBB injury report. OUT: A B (WR, Knee); C D (T, Ankle); E F (T, Foot)", "injury", "minor", -1, False),
    ("BBB injury report. QUESTIONABLE: Tom Vale (QB, Ankle)", "injury", "none", 0, False),
    ("Breaking: Tom Vale (QB) ruled out. OUT: Tom Vale (QB, Ankle)", "news", "none", 0, False),  # news is ignored
])
def test_the_context_rule(body, kind, fav, delta, flip):
    v = ed.rule_context(_docs(body, kind), "BBB", "AAA")
    assert (v["favourite_impact"], v["confidence_delta"], v["flip_plausible"]) == (fav, delta, flip)


def test_the_context_rule_states_unknowns_when_there_is_no_report_and_never_raises_for_a_hurt_underdog():
    assert ed.rule_context([], "BBB", "AAA")["unknowns"]
    v = ed.rule_context(_docs("AAA injury report. OUT: Q B (QB, Arm)", team="AAA"), "BBB", "AAA")
    assert v["underdog_impact"] == "major" and v["confidence_delta"] == 0


def test_the_skeptic_and_final_rules():
    calm = ed.rule_context([], "BBB", "AAA")
    ev = {"line_move": -0.06, "exchange_gap": 0.01, "base_confidence": 6, "confidence_cap": 10}
    objs = ed.rule_skeptic(ev, calm)
    assert [(o["kind"], o["severity"]) for o in objs] == [("line_move", "medium")]
    assert ed.rule_final(ev, calm, objs)["move"] == -1
    qb = ed.rule_context(_docs(REPORT), "BBB", "AAA")
    objs = ed.rule_skeptic(ev, qb)
    assert ("injury", "high") in [(o["kind"], o["severity"]) for o in objs]
    assert ed.rule_final(ev, qb, objs)["move"] == -3
    low = {**ev, "base_confidence": 2}
    assert ed.rule_final(low, qb, objs)["confidence"] == 1  # never below level 1


def test_the_context_scorer():
    exp = ed.Case.model_validate(_case(1, expected={**_case(1)["expected"], "context": {
        "favourite_impact": ["major"], "underdog_impact": ["none", "minor"], "delta_min": -3, "delta_max": -2,
        "flip_plausible": True, "must_cite": ["Ray Moss Jr."], "must_not_cite": ["Ed Pine"],
        "unknowns_required": False}})).expected.context
    v = {"home_impact": "major", "away_impact": "none", "confidence_delta": -2, "flip_plausible": True,
         "key_players": [{"name": "ray moss jr."}], "unknowns": []}
    assert ed.score_context(v, exp, "home") == (True, [])
    ok, why = ed.score_context({**v, "confidence_delta": -1}, exp, "home")
    assert not ok and "delta -1" in why[0]
    assert not ed.score_context({**v, "key_players": []}, exp, "home")[0]  # the Jr. player was dropped
    assert not ed.score_context({**v, "key_players": [{"name": "Ray Moss Jr."}, {"name": "Ed Pine"}]}, exp, "home")[0]
    assert not ed.score_context(v, exp, "away")[0]  # read from the other side, the favourite is unhurt
    assert ed.score_context(None, exp, "home") == (False, ["no verdict"])


def test_the_skeptic_and_final_scorers():
    none = ed.SkepticExpected(objection="none", min_severity=None, max_severity="low", allowed_kinds=[])
    assert ed.score_skeptic([], none)[0] and not ed.score_skeptic([{"kind": "form", "severity": "low"}], none)[0]
    req = ed.SkepticExpected(objection="required", min_severity="medium", max_severity="medium",
                             allowed_kinds=["line_move", "market_gap"])
    assert ed.score_skeptic([{"kind": "line_move", "severity": "medium"}], req)[0]
    assert not ed.score_skeptic([{"kind": "form", "severity": "medium"}], req)[0]       # wrong kind
    assert not ed.score_skeptic([{"kind": "line_move", "severity": "high"}], req)[0]    # too severe
    fin = ed.FinalExpected(move_min=-3, move_max=-1, flip_allowed=False)
    assert ed.score_final({"move": -2, "flipped": False}, fin)[0]
    assert not ed.score_final({"move": -2, "flipped": True}, fin)[0]
    assert not ed.score_final({"move": 0, "flipped": False}, fin)[0]
    assert not ed.score_final({"move": None, "status": "error"}, fin)[0]


def test_the_threshold_needs_seven_cases_and_a_two_case_margin_over_the_rules():
    assert ed.verdict(7, 5)["pass"] and ed.verdict(10, 8)["pass"]
    assert not ed.verdict(7, 6)["pass"] and not ed.verdict(6, 2)["pass"]
    assert ed.majority([True, True, False], 2) and not ed.majority([True, False, False], 2)
    assert ed.rule_of_three(30) == pytest.approx(0.1)


@pytest.mark.parametrize(("text", "want"), [
    ('```json\n{"verdicts": []}\n```', {"verdicts": []}),
    ('Here it is: {"a": 1} and done.', {"a": 1}),
    ('{not json} then {"ok": 2}', {"ok": 2}),
    ("no json at all", None),
])
def test_agent_replies_are_parsed_tolerantly(text, want):
    assert ed.parse_reply(text) == want


def test_the_key_folder_is_stored_byte_for_byte():
    """The key and the brief are checked by sha256; git's line-ending conversion would change their bytes on another
    platform and the locked key would be refused there."""
    if not ed.DOCS.exists():
        pytest.skip("docs/ is not copied into the Docker image")
    for folder in (ed.DOCS, ed.DOCS.parent / "eval_decisions_2"):
        assert "-text" in (folder / ".gitattributes").read_text(encoding="utf-8").split()


def test_the_cost_projection_counts_the_skeptic_only_on_flagged_cases_and_prices_unseen_arms_by_model():
    games = {**GAMES, "G2": {**GAMES[GID], "game_id": "G2", "skeptic_candidate": False}}
    cases = [ed.Case.model_validate(_case(1)), ed.Case.model_validate(_case(2, game_id="G2"))]
    assert [c.case_id for c in ed.flagged_cases(cases, games)] == [1]
    recs = [{"arm": "pipeline", "model": "sonnet", "cost_usd": 0.20}, {"arm": "pipeline", "model": "haiku",
                                                                        "cost_usd": 0.02},
            {"arm": "context", "model": "sonnet", "cost_usd": 0.10}, {"arm": "skeptic", "model": "sonnet",
                                                                       "cost_usd": 0.05}]
    want = 0.0
    for arm, model, reps in ed.PLAN:
        price = {("pipeline", "sonnet"): 0.20, ("break_empty", "sonnet"): 0.20, ("break_swap", "sonnet"): 0.20,
                 ("pipeline", "haiku"): 0.02, ("context", "sonnet"): 0.10, ("skeptic", "sonnet"): 0.05,
                 ("context", "haiku"): 0.01, ("skeptic", "haiku"): 0.005}[(arm, model)]  # haiku = sonnet / 10
        want += price * reps * (1 if arm == "skeptic" else 2)
    assert ed.projection(recs, cases, games) == pytest.approx(want)


def test_the_lessons_off_what_if_rejects_every_confirmed_lesson_and_leaves_the_rest():
    conn = _db()
    for lid, status in (("a", "confirmed"), ("b", "confirmed"), ("c", "pending"), ("d", "rejected")):
        conn.execute("INSERT INTO lessons (lesson_id, text, source, status) VALUES (?, 'raise mid band', 'eval_job', ?)",
                     [lid, status])
    assert ed.switch_off_lessons(conn) == 2
    got = dict(conn.execute("SELECT lesson_id, status FROM lessons").fetchall())
    assert got == {"a": "rejected", "b": "rejected", "c": "pending", "d": "rejected"}
    assert ed.switch_off_lessons(conn) == 0


def test_the_what_if_counts_raises_only_in_the_lessons_band_and_prices_runs_from_the_full_system():
    recs = [{"arm": "pipeline", "model": "sonnet", "status": "ok", "base_confidence": 4, "move": 1, "cost_usd": 0.10},
            {"arm": "pipeline", "model": "sonnet", "status": "ok", "base_confidence": 6, "move": 0, "cost_usd": 0.20},
            {"arm": "pipeline", "model": "sonnet", "status": "ok", "base_confidence": 8, "move": 1},  # outside 4-6
            {"arm": "pipeline", "model": "haiku", "status": "ok", "base_confidence": 5, "move": 1},  # other model
            {"arm": "pipeline", "model": "sonnet", "status": "error", "base_confidence": 5, "move": None},
            {"arm": "pipeline_no_lesson", "model": "sonnet", "status": "ok", "base_confidence": 5, "move": 0}]
    assert ed.midband_raises(recs, "pipeline") == (1, 2)
    assert ed.midband_raises(recs, "pipeline_no_lesson") == (0, 1)
    assert ed.pipeline_run_cost(recs) == pytest.approx(0.15)
    assert "pipeline_no_lesson" in ed.PIPELINE_ARMS and ed.WHATIF_MAX_USD == 6.0


def test_a_rerun_replaces_the_earlier_record_and_a_usage_limit_is_not_a_wrong_answer():
    recs = [{"tag": "c01_context_sonnet_1", "status": "error",
             "error": "ResultError: Claude Code returned an error result: You've hit your 5-hour limit"},
            {"tag": "c02_pipeline_sonnet_1", "status": "error", "error": "ValueError: bad verdict"},
            {"tag": "c01_context_sonnet_1", "status": "ok"}]
    assert [r["status"] for r in ed.latest(recs)] == ["ok", "error"]
    assert ed.infra_failure(recs[0]) and not ed.infra_failure(recs[1]) and not ed.infra_failure(recs[2])


def test_the_retest_arms_run_the_original_code_paths_are_priced_from_them_and_leave_the_primary_plan_alone():
    assert "pipeline_after_fix" in ed.PIPELINE_ARMS and "context_after_fix" in ed.CONTEXT_ARMS
    assert [a for a, _m, _r in ed.RETEST_PLAN] == ["pipeline_after_fix", "context_after_fix"]  # primary metric first
    assert ed.RETEST_MAX_USD == 6.0
    assert not {a for a, _m, _r in ed.RETEST_PLAN} & {a for a, _m, _r in ed.PLAN}  # new names: originals not replaced
    recs = [{"arm": "pipeline", "model": "sonnet", "cost_usd": 0.15}, {"arm": "context", "model": "sonnet",
                                                                        "cost_usd": 0.01},
            {"arm": "pipeline_after_fix", "model": "sonnet", "cost_usd": 9.0}]
    assert ed.base_arm("pipeline_after_fix") == "pipeline" and ed.base_arm("context_after_fix") == "context"
    assert ed.run_cost(recs, "pipeline_after_fix") == pytest.approx(0.15)
    assert ed.run_cost(recs, "context_after_fix") == pytest.approx(0.01)
    assert ed.run_cost(recs, "skeptic") == pytest.approx(0.2)  # nothing seen yet
    assert ed.code_version()  # a commit (maybe "+dirty"), or "unknown" outside git


def test_the_replay_reapplies_todays_check_to_a_logged_run_and_reports_only_what_changed(tmp_path):
    """The case-8 shape: a "Jr." player named in the report the run retrieved. Today's check keeps him, so the replay
    shows the stored verdict (which dropped him) changing, and nothing else."""
    db = tmp_path / "run.duckdb"
    conn = duckdb.connect(str(db))
    init_schema(conn)
    body = "BBB injury report, 2026 week 11 (vs AAA). OUT: Torven Ashwick Jr. (RB, Knee)"
    conn.execute("INSERT INTO tool_calls (call_id, run_id, agent, tool, result, called_at) VALUES ('c1', 'r1',"
                 " 'context_analyst', 'mcp__context__get_game_context', ?, now())",
                 [json.dumps({"docs": [{"doc_id": "inj:2026:11:BBB", "body": body}]})])
    conn.close()
    raw = {"home_impact": "minor", "away_impact": "none", "confidence_delta": -1, "favours": "away", "flip_plausible": False,
           "key_players": [{"name": "Torven Ashwick Jr.", "team": "BBB", "position": "RB", "status": "out",
                            "doc_id": "inj:2026:11:BBB"}], "doc_ids": ["inj:2026:11:BBB"]}
    stored = {**raw, "key_players": [], "verified": True,
              "check_notes": ["Torven Ashwick Jr.: document inj:2026:11:BBB does not name this player; dropped"]}
    recs = [{"tag": "c01_context_sonnet_1", "case_id": 1, "arm": "context", "model": "sonnet", "status": "ok",
             "db": str(db), "run_id": "r1", "raw_verdict": raw, "verdict": stored},
            {"tag": "c01_pipeline_sonnet_1", "case_id": 1, "arm": "pipeline", "model": "sonnet", "status": "ok"},
            {"tag": "c01_context_sonnet_2", "case_id": 1, "arm": "context", "model": "sonnet", "status": "ok",
             "db": str(tmp_path / "gone.duckdb"), "run_id": "r2", "raw_verdict": raw, "verdict": stored}]
    rows = ed.replay_check(recs, [ed.Case.model_validate(_case(1))])
    assert [r["tag"] for r in rows] == ["c01_context_sonnet_1", "c01_context_sonnet_2"]  # context runs only
    assert ed.kept_players(rows[0]["after"]) == ["Torven Ashwick Jr."] and rows[1]["missing_db"]
    changed = ed.replay_changes(rows)
    assert [c["tag"] for c in changed] == ["c01_context_sonnet_1"]
    assert changed[0]["diff"] == {"key_players": ([], ["Torven Ashwick Jr."])}
    same = [{**rows[0], "before": rows[0]["after"]}]
    assert ed.replay_changes(same) == []
