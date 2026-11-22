"""Tests for the rule judge in agents/eval_grounding.py (the model judge is live and not tested here)."""
import pytest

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
