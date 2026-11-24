"""Tests for the line-shopping replay (model/eval_line_shopping.py)."""
from datetime import datetime, timedelta

import pytest

from contracts.odds import american_to_decimal, devig_two_way
from model import eval_line_shopping as ls

T0 = datetime(2026, 11, 8, 12, 0)
KICK = T0 + timedelta(hours=6)


def _q(h: float, book: str, side: str, price: int):
    return (T0 + timedelta(hours=h), book, side, price)


def test_state_uses_each_books_latest_two_sided_quote():
    quotes = [_q(0, "a", "home", -150), _q(0, "a", "away", 130),
              _q(0, "b", "home", -140),                       # one-sided: ignored until its away quote arrives
              _q(1, "a", "home", -160), _q(1, "a", "away", 140),
              _q(2, "b", "away", 120)]
    st = ls.states(sorted(quotes))
    assert [s.n_books for s in st] == [1, 1, 2]
    assert st[1].fair_home == pytest.approx(devig_two_way(-160, 140)[0])
    want = (devig_two_way(-160, 140)[0] + devig_two_way(-140, 120)[0]) / 2
    assert st[2].fair_home == pytest.approx(want)
    assert st[2].best["home"][:2] == ("b", -140) and st[2].best["away"][:2] == ("a", 140)


def test_overround_is_negative_only_for_an_arbitrage():
    st = ls.states([_q(0, "a", "home", -110), _q(0, "a", "away", -110)])
    assert ls.overround(st[0]) > 0
    arb = ls.states(sorted([_q(0, "a", "home", 120), _q(0, "a", "away", -150),
                            _q(0, "b", "home", -150), _q(0, "b", "away", 125)]))
    assert ls.overround(arb[0]) < 0


def _games(quotes, home=24, away=10):
    return {"2026_10_AAA_BBB": {"kickoff": KICK, "home_score": home, "away_score": away, "status": "final",
                                "week": 10, "quotes": sorted(quotes)}}


def test_first_tiered_state_is_the_signal_and_clv_is_measured_against_the_last_state():
    # Three fair books at -150/+130; book "d" offers +170 on the away side at h=1, then everyone moves at h=3.
    quotes = []
    for b in ("a", "b", "c"):
        quotes += [_q(0, b, "home", -150), _q(0, b, "away", 130), _q(3, b, "home", -130), _q(3, b, "away", 110)]
    quotes += [_q(1, "d", "home", -200), _q(1, "d", "away", 170), _q(3, "d", "home", -130), _q(3, "d", "away", 110)]
    sig = ls.signals(_games(quotes))
    away = [s for s in sig if s["side"] == "away"]
    assert len(away) == 1
    s = away[0]
    assert s["book"] == "d" and s["price"] == 170 and s["n_books"] == 4
    assert s["tier"] in ("strong", "lean") and s["ev"] >= 0.01
    close_away = 1 - devig_two_way(-130, 110)[0]
    assert s["close_p"] == pytest.approx(close_away)
    assert s["clv_ev"] == pytest.approx(close_away * american_to_decimal(170) - 1)
    assert s["profit"] == -1.0   # the home side won
    assert s["hours_before"] == pytest.approx(5.0)


def test_no_signal_without_a_later_state_and_ties_are_unsettled():
    one = [_q(0, "a", "home", -150), _q(0, "a", "away", 200)]
    assert ls.signals(_games(one)) == []
    quotes = [_q(0, "a", "home", -150), _q(0, "a", "away", 130), _q(0, "b", "home", -150), _q(0, "b", "away", 200),
              _q(1, "a", "home", -150), _q(1, "a", "away", 130)]
    sig = ls.signals(_games(quotes, home=20, away=20))
    assert sig and all(s["profit"] is None for s in sig)


def test_summary_counts_tiers_arbitrage_and_offshore():
    sig = [{"game_id": "g1", "tier": "strong", "ev": 0.05, "clv_ev": 0.02, "still_best_next": True,
            "offshore": True, "arbitrage": True, "profit": 1.5, "book": "betus", "closed": True},
           {"game_id": "g2", "tier": "lean", "ev": 0.015, "clv_ev": -0.01, "still_best_next": False,
            "offshore": False, "arbitrage": False, "profit": -1.0, "book": "fanduel", "closed": True},
           {"game_id": "g3", "tier": "lean", "ev": 0.02, "clv_ev": 0.50, "still_best_next": True,
            "offshore": False, "arbitrage": False, "profit": None, "book": "fanduel", "closed": False}]
    rep = ls.summarise(sig)
    by = {t["tier"]: t for t in rep["by_tier"]}
    assert by["all"]["n"] == 3 and by["all"]["closed"] == 2
    assert by["strong"]["offshore"] == 1 and by["all"]["arbitrage"] == 1
    assert by["all"]["mean_clv"] == pytest.approx(0.005)            # the open game's +50% is left out
    assert by["all"]["clv_without_arbitrage"] == pytest.approx(-0.01)
    assert by["all"]["roi"] == pytest.approx(0.25)


def test_a_game_still_to_be_played_has_no_closing_line_value():
    quotes = [_q(0, "a", "home", -150), _q(0, "a", "away", 130), _q(0, "b", "home", -150), _q(0, "b", "away", 200),
              _q(1, "a", "home", -150), _q(1, "a", "away", 130)]
    sig = ls.signals(_games(quotes), now=T0 + timedelta(hours=2))   # before the kickoff at T0 + 6 h
    assert sig and not any(s["closed"] for s in sig)


def test_the_interval_resamples_games_so_two_sides_of_one_game_move_together():
    one_game = [{"game_id": "g1", "clv_ev": 0.10}, {"game_id": "g1", "clv_ev": -0.10}]
    assert ls.game_bootstrap(one_game) == (0.0, 0.0, 0.0)   # a single game: no spread to resample
