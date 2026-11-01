import pytest

from model import anchor


def test_estimate_defaults_to_the_market():
    assert anchor.estimate(0.55, 0.70) == 0.55
    assert anchor.estimate(0.55, 0.70, weight=0.5) == pytest.approx(0.625)
    assert anchor.estimate(0.55, 0.70, weight=1.0) == pytest.approx(0.70)


def test_assessment_labels():
    assert anchor.assessment(0.55, 0.57, week=8, game_type="REG") == anchor.AGREES
    assert anchor.assessment(0.55, 0.70, week=8, game_type="REG") == anchor.DISAGREES
    assert anchor.assessment(0.30, 0.20, week=8, game_type="REG") == anchor.DISAGREES  # either direction
    assert anchor.assessment(0.55, 0.56, week=17, game_type="REG") == anchor.LATE_SEASON
    assert anchor.assessment(0.55, 0.56, week=19, game_type="WC") == anchor.LATE_SEASON
