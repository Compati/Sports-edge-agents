"""Edge-hunt maths and data logic: the numbers in docs/INCIDENTS.md come from this code, so it is tested."""
from __future__ import annotations

import numpy as np
import pytest

from data.db import connect, init_schema
from model import edge_hunts as eh

# ---------------------------------------------------------------- maths


def test_wilson_interval_behaves_at_the_edges():
    assert eh.wilson(0, 0) == (0.0, 1.0)
    low, high = eh.wilson(0, 20)
    assert low == pytest.approx(0.0, abs=1e-9) and 0.1 < high < 0.2
    low, high = eh.wilson(50, 100)
    assert low < 0.5 < high and (low + high) / 2 == pytest.approx(0.5, abs=0.005)
    assert eh.wilson(10, 10)[1] == pytest.approx(1.0, abs=1e-9)


def test_sign_test_matches_the_exact_binomial():
    assert eh.sign_test(5, 5) == 1.0 and eh.sign_test(0, 0) == 1.0
    assert eh.sign_test(20, 8) == pytest.approx(0.0357, abs=1e-3)  # the exchange vs books count in the log
    assert eh.sign_test(8, 20) == eh.sign_test(20, 8)  # two-sided


def test_paired_bootstrap_separates_a_real_shift_from_noise():
    rng = np.random.default_rng(1)
    noise = rng.normal(0, 1, 400)
    _mean, low, high = eh.paired_bootstrap(noise, n_boot=500, seed=2)
    assert low < 0 < high  # no effect: the interval covers zero
    _, low, high = eh.paired_bootstrap(noise + 0.5, n_boot=500, seed=2)
    assert low > 0  # a real shift: it does not


def test_calibration_table_buckets_and_skips_empty_ones():
    p = np.array([0.55] * 10 + [0.75] * 4)
    won = np.array([True] * 5 + [False] * 5 + [True] * 4)
    t = eh.calibration_table(p, won)
    assert [b["n"] for b in t] == [10, 4]  # 0.6-0.7 and 0.8+ are empty and absent
    assert t[0]["actual"] == 0.5 and t[0]["price"] == pytest.approx(0.55) and t[0]["z"] < 0
    assert t[1]["actual"] == 1.0 and t[1]["z"] > 0


def test_calibration_slope_is_one_for_honest_prices_and_below_one_for_overconfident_ones():
    rng = np.random.default_rng(3)
    p = rng.uniform(0.5, 0.9, 4000)
    honest = rng.random(4000) < p
    s = eh.calibration_slope(p, honest, n_boot=200)
    assert s["slope_low"] < 1.0 < s["slope_high"]
    over = rng.random(4000) < (0.5 + (p - 0.5) * 0.4)  # real win rates are much closer to a coin flip than the prices say
    s = eh.calibration_slope(p, over, n_boot=200)
    assert s["slope_high"] < 1.0  # the interval excludes calibrated


# ---------------------------------------------------------------- data logic


def _game(conn, gid, home, away, hs, as_, ph, pa, season=2022, week=3):
    conn.execute("INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
                 " home_score, away_score, is_synthetic) VALUES (?, ?, ?, 'REG', ?, ?, '2022-09-25 17:00:00',"
                 " 'final', ?, ?, FALSE)", [gid, season, week, home, away, hs, as_])
    for side, price in (("home", ph), ("away", pa)):
        conn.execute("INSERT INTO odds VALUES (?, ?, 'nflverse', 'moneyline', ?, NULL, ?, '2022-09-25 16:00:00',"
                     " TRUE, 'nflverse', FALSE)", [f"{gid}:{side}", gid, side, price])


def _inj(conn, gid, team, title):
    conn.execute("INSERT INTO rag_docs VALUES (?, 'injury', ?, ?, '2022-09-24 12:00:00', ?, 'body', NULL, FALSE)",
                 [f"inj:{gid}:{team}", team, gid, title])


@pytest.fixture
def conn():
    c = connect(":memory:")
    init_schema(c)
    _game(c, "g1", "AAA", "BBB", 24, 17, -200, 170)  # home favourite wins
    _game(c, "g2", "CCC", "DDD", 10, 20, -150, 130)  # home favourite loses
    _game(c, "g3", "EEE", "FFF", 14, 14, -110, -110)  # a tie: excluded
    _game(c, "g4", "GGG", "HHH", 21, 20, 120, -140)  # the away team is the favourite and it loses
    yield c
    c.close()


def test_market_games_orient_to_the_favourite_and_drop_ties(conn):
    by = {g["game_id"]: g for g in eh.market_games(conn, 2022, 2022)}
    assert set(by) == {"g1", "g2", "g4"}
    assert by["g1"]["fav_home"] and by["g1"]["fav_won"] and by["g1"]["p_fav"] > 0.6
    assert by["g2"]["fav_home"] and not by["g2"]["fav_won"]
    assert not by["g4"]["fav_home"] and not by["g4"]["fav_won"]  # the away favourite lost: home won 21-20
    assert all(g["p_fav"] >= 0.5 for g in by.values())


def test_qb_groups_split_by_which_side_is_listed_and_out_beats_doubtful(conn):
    _inj(conn, "g1", "BBB", "BBB injuries, 2022 week 3: 1 out | QB OUT: Dog Quarterback")  # the underdog's QB is out
    _inj(conn, "g2", "CCC", "CCC injuries | QB OUT: Fav Quarterback")  # the favourite's QB is out...
    conn.execute("INSERT INTO rag_docs VALUES ('inj:g2:CCC:b', 'injury', 'CCC', 'g2', '2022-09-24', "
                 "'CCC injuries | QB DOUBTFUL: Fav Quarterback', 'b', NULL, FALSE)")  # ...and a LATER report says Doubtful
    _inj(conn, "g4", "GGG", "GGG injuries | QB OUT: Home Underdog QB")  # the underdog is home, favourite away
    r = eh.run_qb(conn, 2022, 2022)["groups"]
    assert r["dog_qb_out"]["n"] == 2 and r["fav_qb_out"]["n"] == 1 and r["fav_qb_doubtful"]["n"] == 0  # OUT wins
    assert r["fav_qb_out"]["underdog_wins"] == 1  # g2: the favourite lost
    assert r["neither"]["n"] == 0 and r["dog_qb_out"]["underdog_wins"] == 1  # g4 lost, g1 won


def _graded(conn, gid, book, ex, home_won):
    conn.execute("INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
                 " home_score, away_score, is_synthetic) VALUES (?, 2026, 9, 'REG', 'MIN', 'BUF',"
                 " '2026-11-08 18:00:00', 'final', ?, 17, FALSE)", [gid, 24 if home_won else 10])
    conn.execute(
        "INSERT INTO game_predictions (prediction_id, run_id, game_id, season, week, kickoff, pick_side, pick_team,"
        " confidence, market_side, base_confidence, basis, market_home_p, book_home_p, exchange_home_p, model_home_p,"
        " n_books, flags, factors, reasoning, trace_call_ids, model_version, created_at) VALUES (?, 'r', ?, 2026, 9,"
        " '2026-11-08 18:00:00', 'home', 'MIN', 4, 'home', 4, 'books', ?, ?, ?, 0.6, 4, '[]', '[\"f\"]', 'r',"
        " '[\"c\"]', 'v', '2026-11-07 12:00:00')", [f"p{gid}", gid, book, book, ex])


def test_exchange_hunt_scores_each_source_and_counts_games_where_the_exchange_was_nearer():
    from model import prediction_grading

    c = connect(":memory:")
    init_schema(c)
    for i in range(6):  # the exchange is closer every time
        _graded(c, f"x{i}", 0.60, 0.70, True)
    for i in range(6, 8):  # books closer twice
        _graded(c, f"x{i}", 0.70, 0.60, True)
    prediction_grading.grade_connection(c)
    r = eh.run_exchange(c, n_boot=300)
    assert r["n"] == 8 and (r["exchange_closer"], r["books_closer"]) == (6, 2)
    assert r["brier_exchange"] < r["brier_books"] and r["paired_mean"] < 0
    assert 0 < r["sign_p"] < 1
    assert eh.run_exchange(_empty()) == {"n": 0}


def _empty():
    c = connect(":memory:")
    init_schema(c)
    return c


def test_starter_groups_need_the_listed_qb_to_be_the_previous_games_starter(conn):
    conn.execute("INSERT INTO games (game_id, season, week, game_type, home_team, away_team, kickoff, status,"
                 " home_score, away_score, is_synthetic) VALUES ('e1', 2022, 2, 'REG', 'CCC', 'ZZZ',"
                 " '2022-09-18 17:00:00', 'final', 20, 10, FALSE)")
    conn.execute("INSERT INTO game_qbs VALUES ('e1', 'CCC', TRUE, 'p1', 'Fav Quarterback', FALSE)")
    conn.execute("INSERT INTO game_qbs VALUES ('g2', 'CCC', TRUE, 'p2', 'Backup Quarterback', FALSE)")
    _inj(conn, "g2", "CCC", "CCC injuries | QB OUT: Fav Quarterback")  # the previous game's starter: counts
    _inj(conn, "g1", "BBB", "BBB injuries | QB OUT: Third String")  # nobody's starter: the plain group only
    assert eh.previous_starters(conn) == {("g2", "CCC"): "Fav Quarterback"}
    assert eh.qb_names_listed(conn)[("g2", "CCC")] == {"Fav Quarterback"}
    r = eh.run_qb(conn, 2022, 2022)["groups"]
    assert r["fav_starter_out"]["n"] == 1 and r["fav_starter_out"]["underdog_wins"] == 1  # g2: the favourite lost
    assert r["dog_starter_out"]["n"] == 0
    assert r["dog_qb_out"]["n"] == 1  # g1's underdog has a QB listed, just not the starter
