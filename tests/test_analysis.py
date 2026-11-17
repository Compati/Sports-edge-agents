"""The judging agents' claims are checked against the run's own tool results, and two rules bind the orchestrator."""
from __future__ import annotations

import itertools
import json

import pytest

from agents import analysis
from agents.decision_log import DecisionLog
from agents.predictions import (
    DraftPrediction,
    DraftSlate,
    build_analysis,
    build_predictions,
    store_analysis,
    store_predictions,
)
from contracts.verdict import ContextVerdict, KeyPlayer, Objection
from data.db import connect, init_schema

_RUNS = itertools.count()
DOC = {"doc_id": "inj-1", "body": "MIN injury report: starting quarterback Smith is out for Sunday."}
ROW = dict(game_id="g1", home_team="MIN", away_team="BUF", kickoff="2026-11-08T18:00:00Z", market_side="home",
           market_team="MIN", market_p=0.70, basis="books", book_p=0.69, n_books=4, exchange_p=0.71, kalshi_p=0.71,
           polymarket_p=None, model_p=0.60, flags=[], base_confidence=5, confidence_cap=10)


def _call(log, run_id, cid, tool, result, agent="orchestrator"):
    log.tool_started(cid, tool, {}, agent=agent)
    log.tool_finished(run_id, cid, [{"type": "text", "text": json.dumps(result)}])


def _run(tmp_path, skeptic_tools=("get_rest_days",), candidates=True, doc=DOC):
    """A logged run: the slate, one retrieved document, the evidence call, and the skeptic's own tool calls."""
    db = str(tmp_path / f"a{next(_RUNS)}.duckdb")  # a test may build several runs
    log = DecisionLog(db)
    run_id = log.start_run("q")
    _call(log, run_id, "c1", "mcp__model__predict_slate",
          {"season": 2026, "week": 9, "model_version": "logreg_v3", "n_games": 1, "rows": [ROW]})
    _call(log, run_id, "c2", "mcp__context__get_game_context", {"docs": [doc]}, agent="context_analyst")
    evidence = {"rows": [{"game_id": "g1", "skeptic_candidate": candidates, "candidate_reasons": ["toss_up"]}]}
    _call(log, run_id, "c3", "mcp__model__get_game_evidence", evidence)
    for i, tool in enumerate(skeptic_tools):
        _call(log, run_id, f"s{i}", f"mcp__stats__{tool}", {"ok": 1}, agent="skeptic")
    return db, run_id, None


def _calls(db, run_id):
    from agents.guardrail import load_run_calls

    return load_run_calls(db, run_id)


def _verdict(**kw):
    base = dict(home_impact="none", away_impact="none", doc_ids=["inj-1"])
    base.update(kw)
    return ContextVerdict(**base)


def _smith(doc_id="inj-1", name="Smith"):
    return KeyPlayer(name=name, team="MIN", position="QB", status="out", doc_id=doc_id)


# ---------------------------------------------------------------- verdict checks


def test_a_player_the_document_names_is_kept_and_an_invented_one_is_dropped(tmp_path):
    db, rid, _ = _run(tmp_path)
    v = _verdict(home_impact="major", confidence_delta=-3, key_players=[_smith(), _smith(name="Mahomes")])
    out = analysis.check_verdict(v, _calls(db, rid))
    assert [p["name"] for p in out["key_players"]] == ["Smith"] and out["verified"]
    assert any("Mahomes" in n and "does not name" in n for n in out["check_notes"])
    assert out["home_impact"] == "major" and out["confidence_delta"] == -3  # still backed by Smith


def test_a_verdict_citing_an_unretrieved_document_is_reset_to_no_effect(tmp_path):
    db, rid, _ = _run(tmp_path)
    v = ContextVerdict(home_impact="major", confidence_delta=-3, flip_plausible=True, favours="away",
                       doc_ids=["inj-99"], key_players=[_smith(doc_id="inj-99")])
    out = analysis.check_verdict(v, _calls(db, rid))
    assert not out["verified"] and out["key_players"] == [] and out["doc_ids"] == []
    assert (out["home_impact"], out["confidence_delta"], out["flip_plausible"], out["favours"]) == (
        "none", 0, False, "neither")
    assert any("was not returned by any tool" in n for n in out["check_notes"])


def test_a_verdict_that_claims_nothing_needs_no_document(tmp_path):
    db, rid, _ = _run(tmp_path)
    out = analysis.check_verdict(ContextVerdict(unknowns=["no report returned"]), _calls(db, rid))
    assert out["verified"] and out["check_notes"] == []


def test_surname_matching_is_a_whole_word():
    assert analysis._mentions("starting quarterback Smith is out", "Sam Smith")
    assert not analysis._mentions("blacksmith report", "Smith")  # not inside another word
    assert not analysis._mentions("anything", "  ")


# ---------------------------------------------------------------- objection checks


def test_objections_are_grounded_only_by_real_documents_and_tools_the_skeptic_called(tmp_path):
    db, rid, _ = _run(tmp_path, skeptic_tools=("get_rest_days",))
    calls = _calls(db, rid)
    ok = analysis.check_objection(Objection(claim="a", evidence_ids=["inj-1", "get_rest_days"]), calls)
    fake_doc = analysis.check_objection(Objection(claim="b", evidence_ids=["inj-404"]), calls)
    never_called = analysis.check_objection(Objection(claim="c", evidence_ids=["get_line_history"]), calls)
    bare = analysis.check_objection(Objection(claim="d"), calls)
    assert ok["grounded"] and not (fake_doc["grounded"] or never_called["grounded"] or bare["grounded"])
    assert any("inj-404" in n for n in fake_doc["check_notes"]) and "no evidence cited" in bare["check_notes"]


def test_a_tool_called_by_someone_else_does_not_ground_an_objection(tmp_path):
    db, rid, _ = _run(tmp_path, skeptic_tools=())  # the skeptic made no calls
    out = analysis.check_objection(Objection(claim="x", evidence_ids=["get_game_context"]), _calls(db, rid))
    assert not out["grounded"]  # the context_analyst called get_game_context, not the skeptic


# ---------------------------------------------------------------- the two rules


def _predict(tmp_path, draft_pred, **run_kw):
    db, rid, _ = _run(tmp_path, **run_kw)
    return build_predictions(DraftSlate(summary="s", predictions=[draft_pred]), rid, db, 2026, 9), db, rid


def _draft(**kw):
    base = dict(game_id="g1", pick_side="home", confidence=5, reasoning="r", factors=["f"])
    base.update(kw)
    return DraftPrediction(**base)


def test_picking_against_the_market_needs_a_justification_the_code_can_verify(tmp_path):
    (preds, notes), *_ = _predict(tmp_path, _draft(pick_side="away", confidence=3))
    assert not preds[0].flipped and any("baseline pick stands" in n for n in notes)  # nothing justifies it
    flip_verdict = _verdict(home_impact="major", flip_plausible=True, key_players=[_smith()], confidence_delta=-3)
    (preds, _), *_ = _predict(tmp_path, _draft(pick_side="away", confidence=3, context_verdict=flip_verdict))
    assert preds[0].flipped and preds[0].pick_side == "away"


def test_an_invented_verdict_cannot_justify_a_flip(tmp_path):
    fake = ContextVerdict(home_impact="major", flip_plausible=True, doc_ids=["inj-99"],
                          key_players=[_smith(doc_id="inj-99")])
    (preds, notes), *_ = _predict(tmp_path, _draft(pick_side="away", confidence=3, context_verdict=fake))
    assert not preds[0].flipped and any("baseline pick stands" in n for n in notes)


@pytest.mark.parametrize(("accepted", "evidence", "flips"), [
    (True, ["inj-1"], True),  # accepted and grounded: allowed
    (False, ["inj-1"], False),  # grounded but the orchestrator rejected it
    (True, ["inj-404"], False),  # accepted but the evidence is invented
])
def test_a_flip_can_rest_on_an_accepted_grounded_high_objection(tmp_path, accepted, evidence, flips):
    obj = Objection(claim="QB out", kind="injury", severity="high", evidence_ids=evidence, accepted=accepted,
                    response="r")
    (preds, _), *_ = _predict(tmp_path, _draft(pick_side="away", confidence=3, objections=[obj]))
    assert preds[0].flipped is flips


def test_confidence_cannot_rise_above_the_baseline_when_the_favourite_is_hurt(tmp_path):
    hurt = _verdict(home_impact="major", key_players=[_smith()], confidence_delta=-2)
    (preds, notes), *_ = _predict(tmp_path, _draft(confidence=8, context_verdict=hurt))
    assert preds[0].confidence == 5 and any("major impact on the favourite" in n for n in notes)
    (preds, _), *_ = _predict(tmp_path, _draft(confidence=8))  # nothing against it: allowed to rise
    assert preds[0].confidence == 8


def test_a_grounded_high_objection_also_blocks_raising_confidence_even_if_rejected(tmp_path):
    obj = Objection(claim="line moved against", kind="line_move", severity="high", evidence_ids=["get_rest_days"],
                    accepted=False, response="small")
    (preds, notes), *_ = _predict(tmp_path, _draft(confidence=8, objections=[obj]))
    assert preds[0].confidence == 5 and any("high-severity objection" in n for n in notes)
    weak = obj.model_copy(update={"severity": "low"})
    (preds, _), *_ = _predict(tmp_path, _draft(confidence=8, objections=[weak]))
    assert preds[0].confidence == 8  # a low-severity objection does not block


def test_lowering_confidence_is_never_blocked(tmp_path):
    hurt = _verdict(home_impact="major", key_players=[_smith()])
    (preds, _), *_ = _predict(tmp_path, _draft(confidence=2, context_verdict=hurt))
    assert preds[0].confidence == 2


# ---------------------------------------------------------------- the stored record


def test_the_checked_record_is_stored_with_the_trigger_and_whether_the_skeptic_ran(tmp_path):
    verdict = _verdict(home_impact="major", key_players=[_smith(), _smith(name="Nobody")], confidence_delta=-2)
    good = Objection(claim="rest", kind="rest", severity="medium", evidence_ids=["get_rest_days"], accepted=True,
                     response="real")
    bad = Objection(claim="vibes", evidence_ids=[], accepted=False, response="no evidence")
    draft = DraftSlate(summary="s", predictions=[_draft(confidence=3, context_verdict=verdict, objections=[good, bad])])
    db, rid, _ = _run(tmp_path)
    preds, _ = build_predictions(draft, rid, db, 2026, 9)
    stored = store_predictions(preds, db)
    analyses = build_analysis(draft, stored, rid, db)
    assert store_analysis(analyses, db) == 1
    a = analyses[0]
    assert a.prediction_id == stored[0].prediction_id and a.skeptic_candidate and a.candidate_reasons == ["toss_up"]
    assert a.skeptic_consulted and a.context_verdict["verified"]
    assert [p["name"] for p in a.context_verdict["key_players"]] == ["Smith"]
    assert [o["grounded"] for o in a.objections] == [True, False]
    row = connect(db, read_only=True).execute(
        "SELECT skeptic_candidate, skeptic_consulted, context_verdict, objections FROM game_analysis").fetchone()
    assert row[0] and row[1] and json.loads(row[2])["verified"] and len(json.loads(row[3])) == 2


def test_consulted_is_per_game_not_per_run(tmp_path):
    """The skeptic ran for the run, but a game the code never flagged was not sent to it."""
    db, rid, _ = _run(tmp_path, skeptic_tools=("get_rest_days",), candidates=False)
    draft = DraftSlate(summary="s", predictions=[])
    preds, _ = build_predictions(draft, rid, db, 2026, 9)
    a = build_analysis(draft, store_predictions(preds, db), rid, db)[0]
    assert not a.skeptic_candidate and not a.skeptic_consulted  # ran in the run, but not for this game
    obj = Objection(claim="x", evidence_ids=["get_rest_days"], accepted=False, response="r")
    draft = DraftSlate(summary="s", predictions=[_draft(confidence=5, objections=[obj])])
    a = build_analysis(draft, store_predictions(preds, db), rid, db)[0]
    assert a.skeptic_consulted  # it returned an objection for the game, so it was consulted
    db, rid, _ = _run(tmp_path, skeptic_tools=("get_rest_days",), candidates=True)
    preds, _ = build_predictions(DraftSlate(summary="s", predictions=[]), rid, db, 2026, 9)
    a = build_analysis(DraftSlate(summary="s", predictions=[]), store_predictions(preds, db), rid, db)[0]
    assert a.skeptic_candidate and a.skeptic_consulted  # flagged and the skeptic ran


def test_a_game_the_skeptic_was_never_sent_is_recorded_as_not_consulted(tmp_path):
    db, rid, _ = _run(tmp_path, skeptic_tools=(), candidates=False)
    draft = DraftSlate(summary="s", predictions=[])
    preds, _ = build_predictions(draft, rid, db, 2026, 9)
    a = build_analysis(draft, store_predictions(preds, db), rid, db)[0]
    assert not a.skeptic_candidate and not a.skeptic_consulted and a.context_verdict is None and a.objections == []


def test_analysis_notes_report_what_the_code_could_not_back(tmp_path):
    from agents.predictor import analysis_notes

    bad_verdict = ContextVerdict(home_impact="major", doc_ids=["inj-99"])
    ungrounded = Objection(claim="x", evidence_ids=["inj-404"], accepted=True, response="r")
    draft = DraftSlate(summary="s", predictions=[_draft(confidence=3, context_verdict=bad_verdict,
                                                        objections=[ungrounded])])
    db, rid, _ = _run(tmp_path)
    preds, _ = build_predictions(draft, rid, db, 2026, 9)
    notes = analysis_notes(build_analysis(draft, store_predictions(preds, db), rid, db))
    assert any("did not back" in n and "g1" in n for n in notes)
    assert any("1 skeptic objection(s) cited evidence" in n for n in notes)


def test_game_analysis_survives_the_collect_round_trip(tmp_path):
    from data import collect

    db, rid, _ = _run(tmp_path)
    draft = DraftSlate(summary="s", predictions=[_draft(confidence=3, context_verdict=_verdict(
        home_impact="major", key_players=[_smith()]))])
    preds, _ = build_predictions(draft, rid, db, 2026, 9)
    store_analysis(build_analysis(draft, store_predictions(preds, db), rid, db), db)
    src = connect(db)
    out = tmp_path / "collected"
    assert collect.export_all(src, out)["game_analysis.csv"] == 1
    dst = connect(":memory:")
    init_schema(dst)
    assert collect.import_all(dst, out)["game_analysis.csv"] == 1
    assert collect.import_all(dst, out)["game_analysis.csv"] == 0  # idempotent
    verdict = json.loads(dst.execute("SELECT context_verdict FROM game_analysis").fetchone()[0])
    assert verdict["verified"] and verdict["home_impact"] == "major"
