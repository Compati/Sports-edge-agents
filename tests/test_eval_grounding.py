"""Tests for the rule judge in agents/eval_grounding.py and the offline parts of checking the model judges (the model
calls themselves are live and not tested here)."""
import pytest

from agents import eval_grounding as eg
from agents.eval_grounding import rule_label

HEADLINE = ("Sauce Gardner questionable, Charvarius Ward ruled out for Thursday vs. Texans. The Colts may be thin in "
            "the secondary.")


@pytest.mark.parametrize(("name", "status", "want"), [
    ("Charvarius Ward", "out", "supported"),
    ("Sauce Gardner", "questionable", "supported"),
    ("Sauce Gardner", "out", "contradicted"),        # the "ruled out" belongs to Ward, not Gardner
    ("Charvarius Ward", "questionable", "contradicted"),
    ("Kenny Moore", "out", "not_stated"),            # not in the document
])
def test_status_is_read_next_to_the_players_own_name(name, status, want):
    assert rule_label(name, status, HEADLINE) == want


def test_a_healthy_player_contradicts_an_out_claim():
    text = "David Montgomery has no injury designation for Thursday; Woody Marks ruled out."
    assert rule_label("David Montgomery", "out", text) == "contradicted"
    assert rule_label("Woody Marks", "out", text) == "supported"


def test_a_name_ending_in_a_full_stop_is_found():
    """'Jr.' has no word boundary after its full stop; the judge must still find the player (and fall back to the
    surname, not to 'Jr.')."""
    text = "Marvin Harrison Jr. was ruled out on Friday with a hamstring injury."
    assert rule_label("Marvin Harrison Jr.", "out", text) == "supported"
    assert rule_label("Marvin Harrison Jr", "out", "Harrison ruled out, the team said.") == "supported"


def test_other_statuses_are_not_checked():
    assert rule_label("Darren Waller", "other", "Darren Waller is listed.") == "not_checked"


def _claim(name, status="out", text="X ruled out.", doc="d1"):
    return {"name": name, "team": "XYZ", "status": status, "doc_id": doc, "text": text}


def test_a_judge_label_counts_only_when_it_names_the_player_of_its_item():
    batch = [_claim("Andre Fields"), _claim("Cole Brandt")]
    labels = [{"i": 0, "player": "Andre Fields (XYZ)", "label": "supported"},
              {"i": 1, "player": "Andre Fields", "label": "contradicted"},   # misnumbered: names the wrong player
              {"i": 5, "player": "Cole Brandt", "label": "supported"}]       # no such item
    got = eg.accept(batch, labels)
    assert got == {eg._key(batch[0]): "supported"}


def test_distinct_keeps_one_claim_per_player_status_and_document_and_skips_unchecked_statuses():
    claims = [_claim("A B"), _claim("A B"), _claim("A B", status="other"), _claim("A B", doc="d2")]
    assert len(eg.distinct(claims)) == 2


def test_the_blind_sheet_has_no_labels_and_reads_back_only_graded_rows(tmp_path):
    path = tmp_path / "blind.csv"
    claims = [_claim("Andre Fields"), _claim("Cole Brandt", status="doubtful")]
    assert eg.write_blind(claims, path) == 2
    text = path.read_text(encoding="utf-8")
    assert "supported" not in text and "contradicted" not in text  # no judge's answer leaks into the sheet
    lines = text.splitlines()
    lines[1] = lines[1] + "Supported"  # the person grades one row (any case), leaves the other blank
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    assert list(eg.read_human(path).values()) == ["supported"]


def test_agreement_counts_only_claims_both_sources_labelled():
    assert eg.agree({"a": "supported", "b": "not_stated"}, {"a": "supported", "b": "supported", "c": "x"}) == (1, 2)
    assert eg.agree({}, {"a": "supported"}) == (0, 0)


def test_the_known_claims_hold_three_bad_and_three_good():
    wants = [k["want"] for k in eg.KNOWN]
    assert wants.count("supported") == 3 and len(wants) == 6
    assert {"contradicted", "not_stated"} <= set(wants)
