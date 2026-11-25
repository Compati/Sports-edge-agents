"""The control audit's list must stay true: every rule's enforcing code is where the list says, exactly once, and the
break changes it (agents/eval_controls.py). The mutants themselves run with `python -m agents.eval_controls run`."""
import pytest

from agents import eval_controls as ec


@pytest.mark.parametrize("control", ec.CONTROLS, ids=lambda c: c.key)
def test_each_rules_enforcing_code_is_in_the_file_exactly_once(control):
    assert ec.occurrences(control) == 1, f"{control.key}: the code in {control.file} moved; update the audit"
    assert control.new not in ("", control.old) or control.key == "late_pick_not_graded"


def test_the_list_is_well_formed():
    keys = [c.key for c in ec.CONTROLS] + [d.key for d in ec.DESCRIBED]
    assert len(keys) == len(set(keys))
    assert {c.group for c in ec.CONTROLS} <= set(ec.GROUPS)


def test_the_audit_never_lets_its_own_test_judge_a_mutant():
    team, ours = ec.suites(ec.ROOT)
    assert ec.THIS_TEST not in team + ours
    assert team and ours and all(f.startswith("tests/test_eval") for f in ours)


def test_a_break_is_counted_once_and_apart_by_who_noticed_it():
    rows = {c.key: {"key": c.key, "caught_by": "team"} for c in ec.CONTROLS[:3]}
    rows[ec.CONTROLS[1].key]["caught_by"] = "evaluation"
    rows[ec.CONTROLS[2].key]["caught_by"] = None
    s = ec.summary(rows)
    assert (s["enforced"], s["caught_by_team"], s["caught_by_evaluation_only"], s["survived"]) == (3, 1, 1, 1)
    assert s["share"] == pytest.approx(2 / 3)
    assert ec.first_failure("x\nFAILED tests/test_a.py::test_b - assert 1 == 2\n") == "tests/test_a.py::test_b"
