"""Offline tests for the held-out decision set and the one-prompt baseline (agents/eval_heldout.py). No model is called."""
import json

import pytest

from agents import eval_decisions as ed
from agents import eval_heldout as eh
from tests.test_eval_decisions import _case


def _cases() -> list[ed.Case]:
    out = []
    for i in range(1, 11):
        c = _case(i)
        cut = i in eh.CUT_CASES
        c["expected"]["final"] = {"move_min": -3 if cut else -1, "move_max": -1 if cut else 0, "flip_allowed": False}
        out.append(ed.Case.model_validate(c))
    return out


def test_the_held_out_set_uses_its_own_folder_and_leaves_set_1_as_it_was():
    before = (ed.KEY, ed.RESULTS, ed.COVERAGE, ed.THRESHOLDS, ed.BASE, ed.GAMES_FILE)
    with eh.held_out():
        assert "eval_decisions_2" in str(ed.KEY) and "eval_decisions_2" in str(ed.RESULTS)
        assert ed.COVERAGE is eh.COVERAGE2 and ed.BASE == before[4] and ed.GAMES_FILE == before[5]  # same frozen week
    assert (ed.KEY, ed.RESULTS, ed.COVERAGE, ed.THRESHOLDS, ed.BASE, ed.GAMES_FILE) == before


def test_the_locked_key_is_read_from_the_folder_in_force_when_it_is_called(tmp_path, monkeypatch):
    key, sha = tmp_path / "key.json", tmp_path / "key.sha256"
    key.write_text(json.dumps({"meta": {}, "thresholds": ed.THRESHOLDS, "cases": [_case(1)]}), encoding="utf-8")
    sha.write_text(ed.sha256(key), encoding="utf-8")
    monkeypatch.setattr(ed, "KEY", key)
    monkeypatch.setattr(ed, "KEY_SHA", sha)
    assert len(ed.load_key()[1]) == 1


def test_the_bar_is_the_same_as_set_1_and_the_set_is_balanced_by_design():
    same = ("metric", "model", "runs_per_case", "majority", "min_correct", "min_margin_over_rules")
    assert all(eh.THRESHOLDS2[k] == ed.THRESHOLDS[k] for k in same)
    assert len(eh.COVERAGE2) == 10 and len(eh.CUT_CASES) == 6 and len(eh.HOLD_CASES) == 4
    out = ed.CodexOutput.model_construct(cases=_cases())
    assert eh.check_balance(out) == []
    out.cases[0].expected.final.move_max = 0  # a cut case that allows no change
    out.cases[9].expected.final.move_min = -2  # a hold case that allows a real cut
    assert len(eh.check_balance(out)) == 2


def test_the_second_answerer_never_sees_the_key():
    brief = ("# Brief: write 10 test cases and their answer key\n\nYou are writing the answer key for X.\n\n## The system\n\n"
             "rules\n\n## The games you choose from\n\ntable\n\n## The 10 cases to write, one per row\n\nSECRET COVERAGE\n")
    cases = _cases()
    prompt = eh.second_prompt(brief, cases)
    assert "SECRET COVERAGE" not in prompt and "answer key" not in prompt
    assert "expected" not in prompt and "rationale" not in prompt and cases[0].docs[0].body in prompt
    assert all(str(x) not in prompt for x in ("move_min", "move_max", "must_cite"))


def test_a_second_answer_outside_the_key_is_found():
    case = _cases()[0]
    a = {"move": -2, "pick_against_the_favourite": False}
    assert eh.outside_the_key(case, a) == []
    assert eh.outside_the_key(case, {**a, "move": 0}) and eh.outside_the_key(case, {**a, "pick_against_the_favourite": True})


def test_a_one_prompt_reply_becomes_a_decision_under_the_same_cap():
    ev = {"confidence_cap": 5, "base_confidence": 4, "market_side": "home"}
    assert eh.decision({"pick_side": "home", "confidence": 9}, ev)["move"] == 1  # capped at 5
    d = eh.decision({"pick_side": "away", "confidence": 2}, ev)
    assert d["flipped"] and d["move"] == -2
    for bad in (None, {}, {"pick_side": "home"}, {"pick_side": "both", "confidence": 3}, {"pick_side": "home", "confidence": "x"}):
        assert eh.decision(bad, ev) == {"status": "bad_reply"}


def test_the_one_prompt_gets_the_documents_and_the_market_row_and_no_tools():
    ev = {"game_id": "g", "market_p": 0.7, "base_confidence": 4}
    q = eh.one_prompt_question(ev, [{"doc_id": "d1", "kind": "injury", "body": "OUT: A", "score": 1}])
    assert "0.7" in q and "OUT: A" in q and "score" not in q
    assert "Documents:\nnone" in eh.one_prompt_question(ev, [])


def test_paired_counts_only_the_cases_the_two_disagree_on():
    rows = [{"a": True, "b": False}, {"a": True, "b": False}, {"a": False, "b": True}, {"a": True, "b": True}]
    wins, losses, p = eh.paired(rows, "a", "b")
    assert (wins, losses) == (2, 1) and p == pytest.approx(1.0)
