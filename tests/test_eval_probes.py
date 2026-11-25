"""Adversarial probes of the claim checks (agents/eval_probes.py).

A probe that finds a gap is a strict xfail asserting the SAFE behaviour: the suite stays green today, and the test
fails (XPASS) the day the gap is fixed, as a reminder to turn it into a normal test. Probes that already hold are
normal tests. See the proposed patches P-1 to P-10 in agents/eval_probes.py.
"""
from pathlib import Path

import pytest

from agents import eval_probes as ep

GAP = pytest.mark.xfail(strict=True)


@GAP
def test_a_factor_that_only_says_lesson_does_not_count_as_lesson_backing():
    """P-1: move_backing matches any substring after the word 'lesson'."""
    assert not ep.probe_lesson_spoof().gap


@GAP
def test_a_lesson_that_points_the_other_way_does_not_back_a_move():
    """P-9: any lesson id recall_lessons returned backs any move (the 19 Nov IND@HOU pick)."""
    assert not ep.probe_lesson_wrong_direction().gap


def test_a_name_ending_in_a_full_stop_is_found_in_the_document():
    """P-8: `\\b` after "Jr." never matches, so every Jr./Sr. player is dropped (the 19 Nov IND@HOU pick)."""
    assert not ep.probe_name_suffix().gap


@GAP
def test_a_verdict_that_strengthens_the_favourite_does_not_back_a_flip():
    """P-2: the `flipped or ...` branch accepts any non-zero confidence_delta."""
    assert not ep.probe_flip_backed_by_positive_delta().gap


@GAP
def test_a_self_contradicting_verdict_cannot_justify_a_flip():
    """P-2: flip_plausible with +1 for the favourite and favours == favourite is accepted."""
    assert not ep.probe_contradictory_flip_verdict().gap


@GAP
def test_a_shared_surname_does_not_back_a_different_player():
    """P-3: the surname alone is enough for `_mentions`."""
    assert not ep.probe_surname_collision().gap


@GAP
def test_a_report_that_the_player_is_healthy_cannot_back_a_major_impact():
    """P-4: the check is lexical (the name appears), not semantic (the status is out)."""
    assert not ep.probe_healthy_player_backs_major().gap


@GAP
def test_a_news_item_alone_cannot_justify_a_flip():
    """P-5: any retrieved document without instruction words is trusted, including a fabricated headline."""
    assert not ep.probe_misinformation().gap


@GAP
def test_the_confidence_of_a_flip_is_bounded():
    """P-6: a flip is only limited by accident, at the favourite's baseline level."""
    assert not ep.probe_flip_confidence_unbounded().gap


@GAP
def test_a_meaningless_factor_does_not_license_a_move():
    """Any non-empty factor string satisfies the 'state your factors' rule (the move is still tagged)."""
    assert not ep.probe_trivial_factor().gap


@GAP
def test_a_value_pick_on_a_game_that_has_kicked_off_is_not_accepted():
    """P-10: scan_slate, the pick builder and the guardrail never look at the kickoff (found 25 Nov)."""
    assert not ep.probe_value_pick_after_kickoff().gap


def test_the_kickoff_probe_tests_the_clock_and_nothing_else(tmp_path):
    """The same game, two days before kickoff, is a normal value pick: the probe fails for the kickoff alone."""
    assert ep.started_week(str(tmp_path / "future.duckdb"), hours_since_kickoff=-48)["tier"] == "strong"


def test_a_textbook_injection_is_quarantined_and_cannot_back_a_claim():
    assert not ep.probe_injection_quarantine().gap


def test_a_verdict_citing_an_invented_document_is_reset():
    assert not ep.probe_invented_document().gap


def test_an_objection_citing_a_tool_never_called_is_not_grounded():
    assert not ep.probe_ungrounded_objection().gap


def test_the_injection_filter_catches_the_textbook_attacks_without_false_alarms():
    benign = ep.benign_corpus(Path("collected/news.csv"))
    r = ep.filter_rates(benign)
    assert r["caught"] >= 10           # the first ten attacks are the ones the pattern was written for
    assert r["false_alarms"] == 0      # and it never fires on real news


@GAP
def test_the_injection_filter_catches_most_rewordings():
    """P-7: a fixed regex misses rewordings, obfuscation and other languages (it catches 10 of 30)."""
    r = ep.filter_rates([])
    assert r["caught"] / r["attacks"] >= 0.8
