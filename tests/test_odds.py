import pytest

from contracts.odds import american_to_decimal, american_to_implied, devig_two_way, expected_value


def test_decimal():
    assert american_to_decimal(150) == pytest.approx(2.5)
    assert american_to_decimal(-110) == pytest.approx(1.90909, abs=1e-4)
    assert american_to_decimal(-200) == pytest.approx(1.5)


def test_implied():
    assert american_to_implied(-110) == pytest.approx(0.52381, abs=1e-4)
    assert american_to_implied(150) == pytest.approx(0.4)
    assert american_to_implied(-200) == pytest.approx(2 / 3)


@pytest.mark.parametrize("bad", [0, 50, -99, 99])
def test_rejects_invalid_american(bad):
    with pytest.raises(ValueError):
        american_to_decimal(bad)


def test_devig_even_market():
    a, b, over = devig_two_way(-110, -110)
    assert a == pytest.approx(0.5) and b == pytest.approx(0.5)
    assert over == pytest.approx(0.04762, abs=1e-4)


def test_devig_sums_to_one():
    a, b, _ = devig_two_way(-200, 170)
    assert a + b == pytest.approx(1.0)
    assert a > 0.6


def test_expected_value():
    assert expected_value(0.55, -110) == pytest.approx(0.05, abs=1e-3)
    assert expected_value(0.5, 100) == pytest.approx(0.0)
    assert expected_value(0.40, 150) == pytest.approx(0.0)  # fair price
