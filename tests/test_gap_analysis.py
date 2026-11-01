import numpy as np
import pytest

from model.gap_analysis import bucket_table, late_season_share, log_loss, shrink_sweep


def _frame():
    # market 0.60 / model 0.80 home on all four games: the model likes the home side more.
    return {
        "game_id": np.array(["a", "b", "c", "d"]), "season": np.array([2021] * 4),
        "late": np.array([False, False, False, True]), "y": np.array([1.0, 0.0, 1.0, 0.0]),
        "market": np.full(4, 0.60), "model": np.full(4, 0.80),
    }


def test_bucket_table_orients_to_the_side_the_model_prefers():
    (b,) = bucket_table(_frame())
    assert b["n"] == 4 and b["lo"] == 0.15
    assert b["model"] == pytest.approx(0.8) and b["market"] == pytest.approx(0.6)
    assert b["actual"] == pytest.approx(0.5)
    flipped = _frame() | {"market": np.full(4, 0.80), "model": np.full(4, 0.60)}  # model prefers away
    (b,) = bucket_table(flipped)
    assert b["model"] == pytest.approx(0.4) and b["market"] == pytest.approx(0.2)
    assert b["actual"] == pytest.approx(0.5)  # away wins on the two games home lost


def test_shrink_sweep_endpoints_are_market_and_model():
    d = _frame()
    sweep = shrink_sweep(d, weights=(0, 1))
    assert sweep[0] == pytest.approx(log_loss(d["market"], d["y"]))
    assert sweep[1] == pytest.approx(log_loss(d["model"], d["y"]))


def test_late_season_share():
    base, top = late_season_share(_frame(), top=2)
    assert base == 0.25 and 0 <= top <= 1
