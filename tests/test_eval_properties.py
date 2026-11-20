"""Randomised property and metamorphic tests for the deterministic code around the agents.

Evaluation layer. The agents choose a side and a confidence; plain code decides most of what a user sees: the
odds maths (contracts/odds.py), the confidence scale and its caps (contracts/confidence.py), the market baseline
(`predict_slate`), grading (`grade_row`) and the copying of tool numbers into stored picks (`build_predictions`).
The example-based tests elsewhere pin single cases. These check rules that must hold for every input, over inputs
drawn from stdlib `random` with fixed seeds (no hypothesis), so any failure reproduces exactly. Each test seeds its
own generator from its name, so the tests do not depend on the order they run in.

A property that fails because of a real bug stays here as `xfail(strict=True)`, with the bug and a proposed fix in
a comment beside it: the day the code is fixed the test passes, strict mode turns that into a failure, and the
marker comes off.
"""
from __future__ import annotations

import json
import random
from collections import Counter
from datetime import datetime, timedelta
from itertools import pairwise

import pandas as pd
import pytest

from agents.decision_log import DecisionLog
from agents.predictions import BASELINE_NOTE, DraftPrediction, DraftSlate, build_predictions
from contracts import confidence
from contracts.odds import american_to_decimal, american_to_implied, devig_two_way, expected_value
from contracts.tools import PredictSlateRequest
from contracts.verdict import ContextVerdict, KeyPlayer, Objection
from data.db import connect, init_schema
from data.synthetic import generate, load, prob_to_american
from mcp_servers import model as model_srv
from mcp_servers.common import Database
from model.freshness import STALE_ODDS_HOURS
from model.prediction_grading import grade_row

SEED = 20261118
SIDES = ("home", "away")
OTHER = {"home": "away", "away": "home"}


def _rng(name: str) -> random.Random:
    """A generator seeded from SEED and the test's own name: fixed, and independent of test order."""
    return random.Random(f"{SEED}:{name}")


def _price(r: random.Random) -> int:
    """A valid American price. Even money in both spellings (-100, +100) and long shots are over-sampled."""
    magnitude = r.choice([100, r.randint(100, 250), r.randint(100, 2000), r.randint(100, 20000)])
    return magnitude if r.random() < 0.5 else -magnitude


# ---------------------------------------------------------------- contracts/odds.py

N_PRICES = 3000


def test_devig_probabilities_lie_in_the_unit_interval_and_sum_to_one():
    r = _rng("devig_sum")
    for _ in range(N_PRICES):
        a, b = _price(r), _price(r)
        fair_a, fair_b, over = devig_two_way(a, b)
        assert 0 < fair_a < 1 and 0 < fair_b < 1
        assert fair_a + fair_b == pytest.approx(1, abs=1e-12)
        assert over == pytest.approx(american_to_implied(a) + american_to_implied(b) - 1, abs=1e-12)


def test_devig_is_symmetric_under_swapping_the_two_prices():
    r = _rng("devig_swap")
    for _ in range(N_PRICES):
        a, b = _price(r), _price(r)
        fair_a, fair_b, over = devig_two_way(a, b)
        assert devig_two_way(b, a) == (fair_b, fair_a, over)  # exact: float addition commutes


def test_devig_and_implied_are_monotone_in_price():
    """A longer price (a higher American number) never raises that side's probability, and lowers it whenever the
    payout really differs (-100 and +100 are the same even-money price)."""
    r = _rng("devig_monotone")
    for _ in range(N_PRICES):
        lo, hi = sorted((_price(r), _price(r)))
        other = _price(r)
        assert american_to_implied(lo) >= american_to_implied(hi)
        assert devig_two_way(lo, other)[0] >= devig_two_way(hi, other)[0]
        assert devig_two_way(other, lo)[1] >= devig_two_way(other, hi)[1]
        assert devig_two_way(other, lo)[0] <= devig_two_way(other, hi)[0]  # the other side gains
        if american_to_decimal(lo) != american_to_decimal(hi):
            assert devig_two_way(lo, other)[0] > devig_two_way(hi, other)[0]


def _decimal_to_american(dec: float) -> int:
    """Inverse of american_to_decimal (the repo has none). Even money comes back as +100."""
    return round((dec - 1) * 100) if dec >= 2 else round(-100 / (dec - 1))


def test_american_decimal_and_implied_round_trip():
    r = _rng("round_trip")
    for _ in range(N_PRICES):
        price = _price(r)
        dec = american_to_decimal(price)
        assert dec >= 2 if price > 0 else 1 < dec <= 2
        assert american_to_implied(price) == pytest.approx(1 / dec, rel=1e-15)
        assert _decimal_to_american(dec) == (100 if price == -100 else price)
        if abs(price) <= 4900:  # data.synthetic.prob_to_american clamps to 2%-98%, i.e. +-4900
            # the repo's own inverse of the implied probability; even money comes back as -100
            assert prob_to_american(american_to_implied(price)) == (-100 if price == 100 else price)


def test_prices_inside_the_dead_zone_are_rejected_everywhere():
    """Exhaustive over -99..+99; the valid neighbours -100 and +100 are accepted."""
    r = _rng("dead_zone")
    for bad in range(-99, 100):
        good = _price(r)
        for fn, args in ((american_to_decimal, (bad,)), (american_to_implied, (bad,)),
                         (devig_two_way, (bad, good)), (devig_two_way, (good, bad)),
                         (expected_value, (0.5, bad))):
            with pytest.raises(ValueError):
                fn(*args)
    assert american_to_decimal(-100) == american_to_decimal(100) == 2.0


def test_ev_at_the_no_vig_probability_is_minus_the_margin_on_both_sides():
    """Backing either side at its own fair probability loses exactly the margin: 1 / (1 + overround) - 1."""
    r = _rng("ev_margin")
    for _ in range(N_PRICES):
        a, b = _price(r), _price(r)
        fair_a, fair_b, over = devig_two_way(a, b)
        assert expected_value(fair_a, a) == pytest.approx(1 / (1 + over) - 1, abs=1e-9)
        assert expected_value(fair_b, b) == pytest.approx(1 / (1 + over) - 1, abs=1e-9)


# ---------------------------------------------------------------- contracts/confidence.py

BASES = ("books", "exchange", "model")


def _band(level: int) -> tuple[float, float]:
    """[lower, upper) probability band of a level, as the module docstring defines it."""
    return 0.5 + confidence.STEP * (level - 1), 0.5 + confidence.STEP * level


def test_probability_level_is_monotone_and_within_one_to_ten():
    r = _rng("level_monotone")
    ps = sorted([r.uniform(-0.2, 1.2) for _ in range(5000)]
                + [_band(k)[0] for k in range(1, confidence.LEVELS + 2)] + [0.0, 1.0])
    levels = [confidence.probability_level(p) for p in ps]
    assert all(1 <= lv <= confidence.LEVELS for lv in levels)
    assert all(a <= b for a, b in pairwise(levels))
    for p, lv in zip(ps, levels, strict=True):
        if 0.5 <= p < 1.0:
            lo, hi = _band(lv)
            assert lo - 1e-9 <= p < hi  # the level's band holds the probability (1e-9 float nudge)
    for level in range(1, confidence.LEVELS + 1):
        assert confidence.probability_level(_band(level)[0]) == level
        assert confidence.probability_level(_band(level)[0] - 1e-6) == max(1, level - 1)


def test_caps_hold_for_every_mix_of_evidence():
    r = _rng("caps")
    for _ in range(5000):
        basis, stale = r.choice(BASES), r.random() < 0.3
        n_books, n_venues, win_p = r.randint(0, 8), r.randint(0, 2), r.uniform(0.5, 1.0)
        cap = confidence.confidence_cap(basis, n_books, n_venues, stale)
        base = confidence.base_confidence(win_p, basis, n_books, n_venues, stale)
        assert 1 <= base <= cap <= confidence.LEVELS
        assert base == min(confidence.probability_level(win_p), cap)
        if basis == "model":
            assert cap <= confidence.CAP_MODEL_ONLY
        if n_books + n_venues < confidence.MIN_SOURCES_FOR_FULL_SCALE:
            assert cap <= confidence.CAP_THIN
        if stale:
            assert cap <= confidence.CAP_STALE
        # more evidence never lowers the cap; stale prices never raise it
        assert confidence.confidence_cap(basis, n_books + 1, n_venues, stale) >= cap
        assert confidence.confidence_cap(basis, n_books, n_venues + 1, stale) >= cap
        assert (confidence.confidence_cap(basis, n_books, n_venues, True)
                <= confidence.confidence_cap(basis, n_books, n_venues, False))


def test_expected_hit_rate_lies_inside_its_own_band():
    for level in range(1, confidence.LEVELS + 1):
        lo, hi = _band(level)
        e = confidence.expected_hit_rate(level)
        assert lo < e < hi and e == pytest.approx((lo + hi) / 2)
        assert confidence.probability_level(e) == level
    r = _rng("hit_rate")
    for _ in range(3000):  # reading a probability as its level loses at most half a band
        p = r.uniform(0.5, 1.0)
        assert abs(confidence.expected_hit_rate(confidence.probability_level(p)) - p) <= confidence.STEP / 2 + 1e-9


# ---------------------------------------------------------------- model/prediction_grading.grade_row


def _maybe_p(r: random.Random) -> float | None:
    return None if r.random() < 0.25 else r.random()


def _flip(p: float | None) -> float | None:
    return None if p is None else 1 - p


BRIERS = ("brier_market", "brier_book", "brier_exchange", "brier_model")


def test_grade_row_is_unchanged_when_home_and_away_are_swapped():
    """Mirror the scores, both sides and every home probability: the same pick on the same game grades the same."""
    r = _rng("grade_mirror")
    for _ in range(3000):
        pick, market, conf = r.choice(SIDES), r.choice(SIDES), r.randint(1, confidence.LEVELS)
        probs = [r.random(), _maybe_p(r), _maybe_p(r), _maybe_p(r)]  # market, book, exchange, model (home)
        home, away = r.randint(0, 45), r.randint(0, 45)
        if r.random() < 0.1:
            away = home
        g = grade_row(pick, conf, market, *probs, home, away)
        m = grade_row(OTHER[pick], conf, OTHER[market], *map(_flip, probs), away, home)
        assert m["actual"] == {"home": "away", "away": "home", "tie": "tie"}[g["actual"]]
        for key in ("correct", "market_correct", "points", "brier_agent"):
            assert m[key] == g[key], key
        for key in BRIERS:
            assert (m[key] is None) == (g[key] is None), key
            if g[key] is not None:
                assert m[key] == pytest.approx(g[key], abs=1e-12), key
                assert 0 <= g[key] <= 1
        if g["actual"] != "tie":  # a hit earns the confidence, a miss costs it
            assert g["points"] == (conf if g["correct"] else -conf)


def test_a_tie_scores_zero_points_and_no_correctness():
    r = _rng("grade_tie")
    for _ in range(500):
        score, conf = r.randint(0, 60), r.randint(1, confidence.LEVELS)
        g = grade_row(r.choice(SIDES), conf, r.choice(SIDES), r.random(), _maybe_p(r), _maybe_p(r),
                      _maybe_p(r), score, score)
        assert g["actual"] == "tie" and g["points"] == 0
        assert g["correct"] is None and g["market_correct"] is None
        assert g["brier_agent"] == pytest.approx((confidence.expected_hit_rate(conf) - 0.5) ** 2)


# ---------------------------------------------------------------- predict_slate on the synthetic database

SEASON, WEEK = 2023, 18  # the synthetic generator's upcoming week: 16 scheduled games
NOW = datetime(2024, 1, 2, 12, 0)  # pinned clock: before that week's first kickoff (4 Jan 2024)
Book = tuple[str, int, int]  # (book, home price, away price)


@pytest.fixture(scope="module")
def synth():
    """The synthetic database (built as tests/test_mcp_servers.py does) with the upcoming week's games marked real.

    Synthetic sportsbook rows never reach the baseline (model/consensus.py reads `NOT is_synthetic`), so each test
    writes its own market for the week as real rows. Marking the week's games real lets the freshness check see
    them; the model still learns from the synthetic history.
    """
    conn = connect(":memory:")
    init_schema(conn)
    load(conn, generate(seed=11, seasons=(2022, 2023)))
    conn.execute("UPDATE games SET is_synthetic = FALSE WHERE season = ? AND week = ?", [SEASON, WEEK])
    ids = [g for (g,) in conn.execute(
        "SELECT game_id FROM games WHERE season = ? AND week = ? ORDER BY game_id", [SEASON, WEEK]).fetchall()]
    yield conn, ids
    conn.close()


@pytest.fixture
def pinned(monkeypatch):
    monkeypatch.setattr(model_srv, "_now", lambda: NOW)


def _bulk_insert(conn, rows: list[tuple], columns: list[str], sql: str, at: datetime) -> None:
    """One INSERT ... SELECT from a DataFrame named _rows: row-by-row inserts would dominate the run time."""
    if rows:
        conn.register("_rows", pd.DataFrame(rows, columns=columns))
        conn.execute(sql, [at])
        conn.unregister("_rows")


def _write_market(conn, ids: list[str], market: dict[str, list[Book]], age_hours: float = 1.0,
                  exchanges: list[tuple] | None = None) -> None:
    """Replace the week's real sportsbook and exchange rows with `market`, captured `age_hours` before NOW."""
    marks = ", ".join("?" * len(ids))
    conn.execute(f"DELETE FROM odds WHERE NOT is_synthetic AND game_id IN ({marks})", ids)
    conn.execute(f"DELETE FROM exchange_quotes WHERE game_id IN ({marks})", ids)
    at = NOW - timedelta(hours=age_hours)
    quotes = [(f"{gid}:{book}:{side}", gid, book, side, price) for gid, books in market.items()
              for book, home, away in books for side, price in (("home", home), ("away", away))]
    _bulk_insert(conn, quotes, ["odds_id", "game_id", "book", "side", "price"],
                 "INSERT INTO odds SELECT odds_id, game_id, book, 'moneyline', side, NULL, price, ?, FALSE,"
                 " 'odds_api', FALSE FROM _rows", at)
    _bulk_insert(conn, exchanges or [],
                 ["quote_id", "game_id", "venue", "side", "bid", "ask", "volume", "liquidity"],
                 "INSERT INTO exchange_quotes SELECT quote_id, game_id, venue, side, bid, ask, NULL, volume,"
                 " liquidity, 'ref', ?, FALSE FROM _rows", at)


def _random_book(r: random.Random, p_home: float, name: str) -> Book:
    """One book's two-way prices around a true home probability, with its own noise and margin; now and then a
    fully random pair (an arbitrage included)."""
    if r.random() < 0.1:
        return name, _price(r), _price(r)
    p = min(max(p_home + r.gauss(0, 0.02), 0.03), 0.97)
    margin = r.uniform(0.0, 0.08)
    return name, prob_to_american(p * (1 + margin)), prob_to_american((1 - p) * (1 + margin))


def _random_market(r: random.Random, ids: list[str], min_books: int = 1, max_books: int = 5) -> dict[str, list[Book]]:
    market = {}
    for gid in ids:
        p_home = r.uniform(0.08, 0.92)
        market[gid] = [_random_book(r, p_home, f"book{k}") for k in range(r.randint(min_books, max_books))]
    return market


def _consensus(books: list[Book]) -> float:
    """The books' mean no-vig home probability, computed here independently of model/consensus.py."""
    return sum(devig_two_way(h, a)[0] for _, h, a in books) / len(books)


def _mirror(books: list[Book]) -> list[Book]:
    return [(name, away, home) for name, home, away in books]


def _slate(conn):
    res = model_srv.predict_slate(
        Database(conn=conn), PredictSlateRequest(season=SEASON, week=WEEK, model_version="elo_v1"))
    return res, {row.game_id: row for row in res.rows}


def test_mirroring_a_games_prices_mirrors_the_favourite_and_keeps_its_confidence(synth, pinned):
    conn, ids = synth
    r = _rng("slate_mirror")
    checked = 0
    for _ in range(8):
        market = _random_market(r, ids)
        _write_market(conn, ids, market)
        _, before = _slate(conn)
        flipped = set(r.sample(ids, r.randint(1, len(ids))))
        _write_market(conn, ids, {g: _mirror(b) if g in flipped else b for g, b in market.items()})
        _, after = _slate(conn)
        assert set(before) == set(after) == set(ids)
        for gid in ids:
            b, a = before[gid], after[gid]
            if gid not in flipped:
                assert a == b  # mirroring one game never moves another
                continue
            if abs(_consensus(market[gid]) - 0.5) < 1e-9:
                continue  # an exact toss-up: home is the market side both ways (the documented tie-break)
            checked += 1
            assert a.market_side == OTHER[b.market_side]
            assert a.market_team == (b.away_team if b.market_side == "home" else b.home_team)
            assert a.market_p == pytest.approx(b.market_p, abs=1e-9)
            assert a.book_p == pytest.approx(b.book_p, abs=1e-9)
            assert (a.base_confidence, a.confidence_cap, a.basis, a.n_books, a.flags) == (
                b.base_confidence, b.confidence_cap, b.basis, b.n_books, b.flags)
            # the model did not move; it is now read for the other team (both values rounded to 4 places)
            assert a.model_p == pytest.approx(1 - b.model_p, abs=1.01e-4)
    assert checked > 30


def test_copying_every_book_leaves_the_consensus_unchanged(synth, pinned):
    """The baseline is a mean over books: doubling every quote keeps the favourite and its probability."""
    conn, ids = synth
    r = _rng("slate_double")
    for _ in range(4):
        market = _random_market(r, ids)
        _write_market(conn, ids, market)
        _, before = _slate(conn)
        _write_market(conn, ids, {g: b + [(f"{n}_copy", h, a) for n, h, a in b] for g, b in market.items()})
        _, after = _slate(conn)
        for gid in ids:
            if abs(_consensus(market[gid]) - 0.5) < 1e-9:
                continue
            b, a = before[gid], after[gid]
            assert (a.market_side, a.n_books) == (b.market_side, 2 * b.n_books)
            assert a.market_p == pytest.approx(b.market_p, abs=1e-9)


def test_a_copied_book_moves_the_consensus_only_within_the_books_range(synth, pinned):
    """Adding one copy of one book keeps market_p between the lowest and highest book, and changes nothing when
    every book already quotes the same prices."""
    conn, ids = synth
    r = _rng("slate_copy_range")
    for trial in range(4):
        market = _random_market(r, ids, min_books=2)
        if trial % 2:  # every book of a game quotes the first book's prices
            market = {g: [(f"book{k}", b[0][1], b[0][2]) for k in range(len(b))] for g, b in market.items()}
        _write_market(conn, ids, market)
        _, before = _slate(conn)
        _write_market(conn, ids, {g: [*b, ("copy", *r.choice(b)[1:])] for g, b in market.items()})
        _, after = _slate(conn)
        for gid, books in market.items():
            home_ps = [devig_two_way(h, a)[0] for _, h, a in books]
            row, old = after[gid], before[gid]
            home_p = row.market_p if row.market_side == "home" else 1 - row.market_p
            assert min(home_ps) - 1e-4 <= home_p <= max(home_ps) + 1e-4  # market_p is rounded to 4 places
            assert row.n_books == old.n_books + 1
            if trial % 2:
                assert (row.market_side, row.market_p, row.book_p) == (old.market_side, old.market_p, old.book_p)


# Known gap, kept as strict xfails: the consensus counts book NAMES, not independent prices.
# model/consensus.py book_views averages the no-vig probability over every book name that quotes both sides, and
# predict_slate passes that count to the confidence cap as independent sources. A book that copies another's
# prices (sister books run by one trading desk) therefore (a) pulls market_p toward the copied book and (b) counts
# as an extra source, so two real books plus a copy lift the cap from CAP_THIN (5) to 10, although the
# contracts/confidence.py docstring says the cap is about "independent sources".
# Real data (var/nfl.duckdb, read-only check on 18 Nov 2026: Odds API quotes of 2-15 Nov, 43 games, 9 books):
# betonlineag and lowvig (same owner) posted identical latest prices in 29 of 43 games. Collapsing the pair moves
# market_p by at most 0.0021 (median 0.0003), and no game was left under three distinct price pairs, so (a) is real
# but small and (b) has not happened on real data yet.
# Proposed fix: in consensus.book_views, collapse books that share a desk with a small map (e.g. SAME_DESK =
# {"lowvig": "betonlineag"}) before averaging and counting; for the cap alone, the conservative alternative is to
# count distinct two-sided price pairs instead of book names. The two tests below then pass.
COPIED_BOOK_GAP = ("consensus.book_views weights and counts book names, not independent prices: a book copying "
                   "another's prices moves market_p and counts as an extra source for the cap")


def _two_disagreeing_books(r: random.Random, ids: list[str]) -> dict[str, list[Book]]:
    market = {}
    for gid in ids:
        p = r.uniform(0.15, 0.85)
        market[gid] = [("book_a", prob_to_american((p + 0.03) * 1.045), prob_to_american((0.97 - p) * 1.045)),
                       ("book_b", prob_to_american((p - 0.03) * 1.045), prob_to_american((1.03 - p) * 1.045))]
    return market


@pytest.mark.xfail(strict=True, reason=COPIED_BOOK_GAP)
def test_a_copied_book_does_not_move_market_p(synth, pinned):
    conn, ids = synth
    market = _two_disagreeing_books(_rng("slate_copy_p"), ids)
    _write_market(conn, ids, market)
    _, before = _slate(conn)
    _write_market(conn, ids, {g: [*b, ("book_a_skin", *b[0][1:])] for g, b in market.items()})
    _, after = _slate(conn)
    for gid in ids:
        assert after[gid].market_p == pytest.approx(before[gid].market_p, abs=1e-9)


@pytest.mark.xfail(strict=True, reason=COPIED_BOOK_GAP)
def test_a_copied_book_is_not_an_extra_independent_source(synth, pinned):
    conn, ids = synth
    market = _two_disagreeing_books(_rng("slate_copy_cap"), ids)
    _write_market(conn, ids, market)
    _, before = _slate(conn)
    assert all(row.confidence_cap == confidence.CAP_THIN for row in before.values())  # two books: thin
    _write_market(conn, ids, {g: [*b, ("book_a_skin", *b[0][1:])] for g, b in market.items()})
    _, after = _slate(conn)
    for gid in ids:
        assert after[gid].confidence_cap == before[gid].confidence_cap


def _random_exchanges(r: random.Random, gid: str, p_home: float) -> tuple[list[tuple], int]:
    """Kalshi / Polymarket quote rows for one game, some unusable on purpose, and how many venues are usable
    (by consensus.py's rules: spread at most 0.06, Kalshi volume 500+, Polymarket liquidity 5000+)."""
    rows, usable = [], 0
    for venue in ("kalshi", "polymarket"):
        if r.random() < 0.5:
            continue
        spread, volume, liquidity = r.choice([0.02, 0.04, 0.12]), r.choice([10.0, 50000.0]), r.choice([100.0, 9e4])
        usable += spread <= 0.06 and (volume >= 500 if venue == "kalshi" else liquidity >= 5000)
        for side, mid in (("home", p_home), ("away", 1 - p_home)):
            rows.append((f"{gid}:{venue}:{side}", gid, venue, side, round(mid - spread / 2, 4),
                         round(mid + spread / 2, 4), volume, liquidity))
    return rows, usable


AGES = (0.5, 7.0, 2.0, 30.0, 5.0)  # hours; STALE_ODDS_HOURS is 6


def test_base_confidence_never_exceeds_the_cap_for_any_market(synth, pinned):
    """Random books (none to five), exchange quotes (usable or not) and price ages (fresh or stale)."""
    conn, ids = synth
    r = _rng("slate_cap")
    seen = Counter()
    for trial in range(10):
        market, exchanges, venues = {}, [], {}
        for gid in ids:
            p_home = r.uniform(0.08, 0.92)
            market[gid] = [_random_book(r, p_home, f"book{k}") for k in range(r.choice([0, 0, 1, 2, 3, 5]))]
            quotes, venues[gid] = _random_exchanges(r, gid, p_home)
            exchanges += quotes
        age = AGES[trial % len(AGES)]
        _write_market(conn, ids, market, age_hours=age, exchanges=exchanges)
        res, _ = _slate(conn)
        assert res.odds_stale ==(age > STALE_ODDS_HOURS and any(market.values()))
        for row in res.rows:
            n_books, n_venues = len(market[row.game_id]), venues[row.game_id]
            assert 1 <= row.base_confidence <= row.confidence_cap <= confidence.LEVELS
            assert row.market_p >= 0.5  # the market side is the favourite
            assert row.base_confidence == min(confidence.probability_level(row.market_p), row.confidence_cap)
            assert row.n_books == n_books and (row.basis == "books") == (n_books > 0)
            assert row.basis == ("books" if n_books else "exchange" if n_venues else "model")
            assert row.confidence_cap == confidence.confidence_cap(row.basis, n_books, n_venues, res.odds_stale)
            assert ("no_market" in row.flags) == (row.basis == "model")
            assert ("stale_data" in row.flags) == (res.odds_stale and row.basis != "model")
            if row.basis == "model":
                assert row.confidence_cap == confidence.CAP_MODEL_ONLY
            if res.odds_stale and row.basis != "model":
                assert row.confidence_cap <= confidence.CAP_STALE
            seen[row.basis] += 1
            seen["stale" if res.odds_stale else "fresh"] += 1
    assert all(seen[k] for k in ("books", "exchange", "model", "stale", "fresh")), seen


# ---------------------------------------------------------------- agents/predictions.build_predictions

DOC = {"doc_id": "inj-1", "body": "MIN injury report: starting quarterback Smith is out for Sunday."}
TEAMS = ["MIN", "BUF", "ATL", "CIN", "DEN", "LV", "KC", "SF", "DAL", "PHI"]
PROBS = (("market_p", "market_home_p"), ("book_p", "book_home_p"), ("exchange_p", "exchange_home_p"),
         ("kalshi_p", "kalshi_home_p"), ("polymarket_p", "polymarket_home_p"), ("model_p", "model_home_p"))


def _random_row(r: random.Random, gid: str) -> dict:
    """A predict_slate row with the tool's own invariants (base and cap from contracts/confidence.py)."""
    side, basis = r.choice(SIDES), r.choice(["books", "books", "exchange", "model"])
    n_books = r.randint(1, 8) if basis == "books" else 0
    n_venues = r.randint(1 if basis == "exchange" else 0, 2) if basis != "model" else 0
    stale = basis != "model" and r.random() < 0.2
    market_p = round(r.uniform(0.5, 0.97), 4)

    def p() -> float | None:
        return None if r.random() < 0.3 else round(r.uniform(0.03, 0.97), 4)

    home, away = r.sample(TEAMS, 2)
    return dict(game_id=gid, home_team=home, away_team=away, kickoff="2026-11-08T18:00:00Z", market_side=side,
                market_team=home if side == "home" else away, market_p=market_p, basis=basis,
                book_p=market_p if basis == "books" else None, n_books=n_books, exchange_p=p(), kalshi_p=p(),
                polymarket_p=p(), model_p=p(), flags=r.sample(["thin_market", "toss_up", "stale_data"], r.randint(0, 2)),
                base_confidence=confidence.base_confidence(market_p, basis, n_books, n_venues, stale),
                confidence_cap=confidence.confidence_cap(basis, n_books, n_venues, stale))


def _random_draft(r: random.Random, row: dict) -> DraftPrediction:
    """The agent's say on one game: any side, any confidence, made-up probabilities in its text, and sometimes a
    verdict or objection that may (or may not) pass the checks."""
    fav = row["market_side"]
    made_up = f"{r.randint(1, 99)}%"
    factors = r.choice([[], ["   "], [f"kalshi {made_up} vs books {r.randint(1, 99)}%"],
                        ["QB out (inj-1)", f"model {r.random():.3f}"]])
    reasoning = r.choice(["  ", f"Market really {made_up}; home win prob {r.random():.2f}, model 0.{r.randint(0, 99)}."])
    verdict = None
    if r.random() < 0.35:  # the favourite's QB is out, as the retrieved document says: a verified flip verdict
        verdict = ContextVerdict(**{f"{fav}_impact": "major"}, favours=OTHER[fav], confidence_delta=-3,
                                 flip_plausible=True, doc_ids=["inj-1"], key_players=[KeyPlayer(
                                     name="Smith", team=row[f"{fav}_team"], position="QB", status="out",
                                     doc_id="inj-1")])
    objections = [Objection(claim=f"the favourite is overpriced at {made_up}", kind="injury",
                            severity=r.choice(["low", "medium", "high"]), accepted=r.random() < 0.5,
                            evidence_ids=r.choice([["inj-1"], ["made-up"], []]))] if r.random() < 0.3 else []
    return DraftPrediction(game_id=row["game_id"], pick_side=r.choice(SIDES), confidence=r.randint(1, 10),
                           factors=factors, reasoning=reasoning, context_verdict=verdict, objections=objections,
                           context_doc_ids=r.sample(["inj-1", "made-up"], r.randint(0, 2)))


def _log_call(log: DecisionLog, run_id: str, call_id: str, tool: str, result: dict) -> None:
    """Record one finished tool call the way the SDK hooks do (the pattern of tests/test_predictions.py)."""
    log.tool_started(call_id, tool, {})
    log.tool_finished(run_id, call_id, [{"type": "text", "text": json.dumps(result)}])


def test_stored_numbers_come_from_the_logged_slate_and_confidence_stays_under_the_cap(tmp_path):
    """Whatever the agent writes, every stored probability is the logged predict_slate value for the call its
    trace names (as a home probability), and stored confidence never passes that row's confidence_cap."""
    r = _rng("build_predictions")
    db = str(tmp_path / "props.duckdb")
    log = DecisionLog(db)
    run_id = log.start_run("q")  # one run, one week per trial: a slate call only feeds its own week
    _log_call(log, run_id, "ctx", "mcp__context__get_game_context", {"docs": [DOC]})
    weeks = []
    for week in range(1, 13):
        gids = [f"w{week}g{i}" for i in range(r.randint(3, 8))]
        logged: dict[tuple[str, str], dict] = {}
        slate_calls = [f"w{week}-slate1"] + ([f"w{week}-slate2"] if week % 3 == 0 else [])
        for cid in slate_calls:  # a second call re-quotes two games with other numbers
            rows = [_random_row(r, g) for g in (gids if cid.endswith("1") else r.sample(gids, 2))]
            logged.update({(cid, row["game_id"]): row for row in rows})
            _log_call(log, run_id, cid, "mcp__model__predict_slate",
                      {"season": 2026, "week": week, "model_version": "logreg_v3", "n_games": len(rows), "rows": rows})
        weeks.append((week, gids, slate_calls, logged))

    seen = Counter()
    for week, gids, slate_calls, logged in weeks:
        first = {g: logged[(slate_calls[0], g)] for g in gids}
        drafts = [_random_draft(r, first[g]) for g in r.sample(gids, r.randint(0, len(gids)))]
        if drafts and week % 2:
            drafts.append(drafts[0].model_copy(update={"confidence": 10, "factors": ["dup"]}))  # written twice
        drafts += [DraftPrediction(game_id="zz", pick_side="home", confidence=9, reasoning="not this week")]
        only = set(r.sample(gids, r.randint(1, len(gids)))) | {"elsewhere"} if week % 4 == 1 else None

        preds, notes = build_predictions(DraftSlate(summary="s", predictions=drafts), run_id, db, 2026, week,
                                         only=only)
        wanted = set(gids) if only is None else set(gids) & only
        assert sorted(p.game_id for p in preds) == sorted(wanted)  # every game exactly once
        for p in preds:
            assert len(p.trace_call_ids) == 1 and p.trace_call_ids[0] in slate_calls
            row = logged[(p.trace_call_ids[0], p.game_id)]
            home = row["market_side"] == "home"
            for key, attr in PROBS:
                expected = None if row[key] is None else (row[key] if home else 1 - row[key])
                assert getattr(p, attr) == expected, (attr, row)
            assert (p.market_side, p.base_confidence, p.basis, p.n_books, p.flags) == (
                row["market_side"], row["base_confidence"], row["basis"], row["n_books"], row["flags"])
            assert 1 <= p.confidence <= row["confidence_cap"]
            assert p.pick_team == row[f"{p.pick_side}_team"]
            if p.source == "baseline":
                assert (p.pick_side, p.confidence, p.reasoning) == (row["market_side"], row["base_confidence"],
                                                                    BASELINE_NOTE)
            seen["flipped" if p.flipped else "kept"] += 1
            seen[p.source] += 1
        seen["capped"] += sum("more than the evidence allows" in n for n in notes)
        seen["two calls"] += len(slate_calls) == 2
    # the random drafts reached every path: flips, caps, the baseline fill-in and the re-quoted game
    assert all(seen[k] for k in ("flipped", "kept", "agent", "baseline", "capped", "two calls")), seen
