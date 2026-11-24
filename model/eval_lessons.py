"""Monte Carlo audit of the lesson loop in model/memory.py: how often is a calibrated agent taught a false lesson?

Why. Every week the picker grades its picks and `memory.refresh_lessons` turns gaps in the record into lessons
that go straight into next week's prompt. A band lesson needs MIN_N (8) graded picks and a hit-rate gap of
CALIBRATION_GAP (0.12). One standard deviation of a hit rate at n = 8 is 0.13 at p = 0.85 and 0.18 at p = 0.525,
so noise alone clears that bar often. This module measures how often, and what would be better.

How.
  * Simulated weeks of GAMES_PER_WEEK (14) graded picks. Baseline levels, one-level moves and flips are drawn like
    `collected/game_predictions.csv` (OBSERVED_COUNTS: 29 picks, 2026 weeks 9-10). Move and flip rates use
    Laplace's rule of succession ((k + 1) / (n + 2)), because 0 raises and 0 flips in 29 picks is not "never".
    ACTIVE is the same slate with an agent that moves more (the Sonnet live test moved 5 of 13 games), so the
    raised, lowered and flips groups fill up. `--csv` rebuilds the observed profile from the live file.
  * Outcomes come from a perfectly calibrated agent: the true chance its pick wins is uniform inside the band of
    its level, so level L hits `contracts.confidence.expected_hit_rate(L)` on average. Books and exchanges are
    the truth plus independent noise of the same size (BOOK_EXCHANGE_SD, measured on the CSV), so neither is
    better; the exchange_disagrees flag comes from the real `model.consensus.disagree`. Under this null every
    lesson is false (flips at confidence 1 have a true gap of 5 points, below FLIP_GAP's 20).
  * The cumulative history after each graded week goes through the real `memory.track_record` and
    `memory.derive_lessons`, as the weekly refresh does. track_record's one SQL query is answered from memory
    (`_RowsConnection`); tests/test_eval_lessons.py shows that a DuckDB built with `data.db.init_schema` gives
    the same record and the same lessons.
  * Power: the same slates with one band planted 10 or 20 points overconfident, and with moves that are pure
    noise (moved picks really sit at the baseline's level).
  * Sweep: MIN_N x CALIBRATION_GAP (patched on the memory module for one call and restored, `lesson_settings`)
    against a sample-size-aware rule: an exact two-sided binomial test per calibration group, Bonferroni-corrected
    over the groups that had enough picks to be tested that week (`binomial_lessons`).

Findings (seed 2026, 1000 runs per scenario; `python -m model.eval_lessons` prints the tables). With today's
settings a calibrated agent is handed at least one false lesson in 62 % of week-2 and 52 % of week-4 records,
and in 84 % of runs at some point in the first four graded weeks, mostly from the low and mid bands (later also
the lowered group). The high band (7-10) is about 10 % of picks (5 by week 4), so the rule rarely tests it before
week 6, and at week 8 it writes a false high-band lesson in 25 % of records against 56 % when the band is really
20 points overconfident. The raised / lowered lessons cannot tell useless moves from good ones: with an active
agent whose moves are pure noise the "stay closer to the baseline" lesson appears in 31 % of week-4 records,
while a calibrated active agent gets a false lowered lesson in 34 %. No fixed MIN_N / gap pair keeps false
lessons at or below 5 % of every week's records without going silent (MIN_N 30 never tests the high band in a
season); an exact binomial test with a Bonferroni correction does (at most 4 %), at the price of power that no
rule has: with 14 picks a week a 10-point miscalibration cannot be shown within a month.

Bugs found (each is a strict xfail in tests/test_eval_lessons.py; memory.py is not changed here):

  1. `flips` is certain at exactly MIN_FLIPPED (5) picks against the market: the gap is |2 * hits - 5| / 5, at
     least 0.2 = FLIP_GAP for every outcome, so 3-2 writes "picking against the market paid" and 2-3 writes
     "pick the market's side". One game decides the advice.
  2. The band rule's false-lesson rate at n = MIN_N is far above any usable level (exact binomial through the
     real derive_lessons, `exact_false_rate`): 49 % at level 1, 37 % at level 7, and worst at levels 3 (72 %)
     and 8 (61 %). At n = 8 one hit moves the rate 12.5 points, more than the 12-point gap, so at level 3 only
     exactly 5 of 8 hits avoids a lesson, and at level 8 a perfect 8 of 8 is called "underconfident".

  Proposed patch for model/memory.py (sketch; `binom_two_sided_p` as in this module):

      +def _significant(hits: int, n: int, p0: float, tests: int, alpha: float = 0.05) -> bool:
      +    # an exact two-sided binomial test, Bonferroni-corrected over the groups tested this week
      +    return binom_two_sided_p(hits, n, p0) <= alpha / max(tests, 1)
      +
       def derive_lessons(rec):
      +    groups = [b for b in rec["by_band"] if b["n"] >= MIN_N]
      +    groups += [g for g in (rec["raised"], rec["lowered"]) if g and g["n"] >= MIN_N]
      +    tests = len(groups) + (rec["flipped"]["n"] >= MIN_FLIPPED)
           for b in rec["by_band"]:
      -        if b["n"] >= MIN_N and abs(b["hit_rate"] - b["expected"]) >= CALIBRATION_GAP:
      +        if b["n"] >= MIN_N and _significant(b["hits"], b["n"], b["expected"], tests):
           ...
           if f["n"] >= MIN_FLIPPED:
               diff = (f["agent_hits"] - f["market_hits"]) / f["n"]
      +        if not _significant(f["agent_hits"], f["agent_hits"] + f["market_hits"], 0.5, tests):
      +            diff = 0.0  # no better than a coin flip: say nothing
           ...  (raised / lowered: the same _significant test against mean_expected)

  MIN_N can stay at 8 (n >= 5 does about as well in the sweep). The sweep's "binomial" rows are this rule.

Run:  python -m model.eval_lessons [--sims N] [--seed S] [--games G] [--csv collected/game_predictions.csv]
"""
from __future__ import annotations

import argparse
import csv
import math
import time
import zlib
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field, replace
from datetime import datetime, timedelta
from functools import lru_cache
from pathlib import Path
from typing import Any

import duckdb
import numpy as np

from contracts.confidence import LEVELS, STEP, expected_hit_rate
from model import consensus, memory

SEED = 2026
SIMS = 1000
GAMES_PER_WEEK = 14
WEEKS = (1, 2, 3, 4, 8)  # graded weeks after which the cumulative record is read, as the weekly refresh does
EVER_WEEKS = (1, 2, 3, 4)  # this season's horizon to the demo
FP_TARGET = 0.05  # acceptable share of weekly records with any false calibration lesson
BOOK_EXCHANGE_SD = 0.0066  # sd of book minus exchange home probability over the 29 collected picks
MODEL_SD = 0.08  # the raw model's error (stored and reported only; no lesson reads it)
P_HOME_PICK = 0.6  # share of picks on the home team (no lesson depends on it)
ACTIVE_MOVES = {"p_lower": 0.25, "p_raise": 0.10, "p_flip": 0.05}

BAND_KEYS = tuple(f"band:{name}" for name in memory.BANDS)
CALIBRATION_KEYS = (*BAND_KEYS, "raised", "lowered")  # the groups MIN_N and CALIBRATION_GAP govern
LESSON_KEYS = (*BAND_KEYS, "flips", "raised", "lowered", "sources", "disagreement")

# collected/game_predictions.csv on 18 Nov 2026: 29 non-synthetic picks (2026 weeks 9-10), all on the market's
# side, 2 lowered one level from the baseline (JAX_BAL, SEA_LV), none raised.
OBSERVED_COUNTS: dict[str, Any] = {
    "levels": {1: 2, 2: 4, 3: 6, 4: 8, 5: 2, 6: 4, 7: 3}, "n": 29, "lowered": 2, "raised": 0, "flipped": 0,
}

# ---------------------------------------------------------------- what a slate looks like


@dataclass(frozen=True)
class Profile:
    """How a simulated slate is drawn: the market's level for each game and what the agent does with it."""

    name: str
    level_weights: tuple[float, ...]  # base_confidence 1..LEVELS (relative weights)
    p_lower: float  # same side as the market, one level below the baseline
    p_raise: float  # same side, one level above
    p_flip: float  # picks the market's underdog, at confidence 1

    def describe(self) -> str:
        w = np.asarray(self.level_weights, dtype=float)
        shares = " ".join(f"{lv}:{x:.0%}" for lv, x in enumerate(w / w.sum(), start=1) if x)
        return (f"{self.name} profile: baseline levels {shares}; lowered {self.p_lower:.1%}, raised "
                f"{self.p_raise:.1%}, flipped {self.p_flip:.1%}")


def profile_from_counts(name: str, levels: dict[int, int], n: int, lowered: int, raised: int,
                        flipped: int) -> Profile:
    """Profile from observed counts. Rates use Laplace's rule of succession: 0 of 29 is not "never"."""
    def rate(k: int) -> float:
        return (k + 1) / (n + 2)

    weights = tuple(float(levels.get(lv, 0)) for lv in range(1, LEVELS + 1))
    if not sum(weights):
        raise ValueError("no baseline levels to draw from")
    return Profile(name, weights, rate(lowered), rate(raised), rate(flipped))


def profile_from_csv(path: Path, name: str = "observed") -> Profile:
    """The observed profile rebuilt from a game_predictions CSV (latest row per game, as grading uses)."""
    latest: dict[str, dict[str, str]] = {}
    with path.open(encoding="utf-8", newline="") as f:
        for row in csv.DictReader(f):
            if row.get("is_synthetic", "false").lower() == "true":
                continue
            prev = latest.get(row["game_id"])
            if prev is None or row["created_at"] > prev["created_at"]:
                latest[row["game_id"]] = row
    rows = list(latest.values())
    if not rows:
        raise ValueError(f"no predictions in {path}")
    levels: dict[int, int] = {}
    lowered = raised = flipped = 0
    for r in rows:
        base, conf = int(r["base_confidence"]), int(r["confidence"])
        levels[base] = levels.get(base, 0) + 1
        if r["pick_side"] != r["market_side"]:
            flipped += 1
        elif conf < base:
            lowered += 1
        elif conf > base:
            raised += 1
    return profile_from_counts(name, levels, len(rows), lowered, raised, flipped)


OBSERVED = profile_from_counts("observed", **OBSERVED_COUNTS)
ACTIVE = replace(OBSERVED, name="active", **ACTIVE_MOVES)


@dataclass(frozen=True)
class Scenario:
    """What is really true. With no band and no moves_noise the agent is perfectly calibrated."""

    name: str
    profile: Profile
    band: tuple[int, int] | None = None  # confidence levels whose picks really win `delta` less than claimed
    delta: float = 0.0
    moves_noise: bool = False  # moved picks really sit at the baseline's level
    target: tuple[tuple[str, str], ...] = ()  # (lesson key, direction) that counts as detecting the problem

    @property
    def is_null(self) -> bool:
        return self.band is None and not self.moves_noise


def default_scenarios(observed: Profile = OBSERVED, active: Profile = ACTIVE) -> tuple[Scenario, ...]:
    """The calibrated null first (the sweep's false-lesson columns use it), then the planted problems."""
    def over(name: str, lo: int, hi: int, delta: float) -> Scenario:
        key = next(k for k, band in zip(BAND_KEYS, memory.BANDS.values(), strict=True) if band == (lo, hi))
        return Scenario(name, observed, (lo, hi), delta, target=((key, "over"),))

    return (
        Scenario("calibrated", observed),
        Scenario("calibrated, active agent", active),
        over("high 10 pts over", 7, 10, 0.10),
        over("high 20 pts over", 7, 10, 0.20),
        over("mid 10 pts over", 4, 6, 0.10),
        over("low 10 pts over", 1, 3, 0.10),
        Scenario("moves are noise", active, moves_noise=True, target=(("lowered", "under"), ("raised", "over"))),
    )


@dataclass(frozen=True)
class Slate:
    """Random draws for a run of graded weeks. Every scenario on the same profile, seed and run gets the same
    slate (common random numbers), so differences between scenarios are not sampling noise."""

    base: np.ndarray  # baseline level
    conf: np.ndarray  # the agent's level for its pick
    flipped: np.ndarray  # picked the market's underdog
    pick_home: np.ndarray
    u_band: np.ndarray  # where inside its level's band the true probability sits
    u_win: np.ndarray  # the pick wins when u_win < its true probability
    book_err: np.ndarray
    exchange_err: np.ndarray
    model_err: np.ndarray


def slate_rng(seed: int, sim: int, profile: Profile) -> np.random.Generator:
    return np.random.default_rng([seed, sim, zlib.crc32(profile.name.encode())])


def draw_slate(rng: np.random.Generator, profile: Profile, n: int) -> Slate:
    w = np.asarray(profile.level_weights, dtype=float)
    base = rng.choice(np.arange(1, LEVELS + 1), size=n, p=w / w.sum())
    u = rng.random(n)
    flipped = u < profile.p_flip
    lower = ~flipped & (u < profile.p_flip + profile.p_lower)
    up = ~flipped & ~lower & (u < profile.p_flip + profile.p_lower + profile.p_raise)
    conf = np.clip(base - lower + up, 1, LEVELS)
    conf[flipped] = 1
    pick_home = rng.random(n) < P_HOME_PICK
    u_band, u_win = rng.random(n), rng.random(n)
    sd = BOOK_EXCHANGE_SD / math.sqrt(2)
    book_err, exchange_err = rng.standard_normal(n) * sd, rng.standard_normal(n) * sd
    model_err = rng.standard_normal(n) * MODEL_SD
    return Slate(base, conf, flipped, pick_home, u_band, u_win, book_err, exchange_err, model_err)


def true_probability(slate: Slate, scenario: Scenario) -> np.ndarray:
    """The real chance each pick wins: uniform in the band of its level, so level L averages
    expected_hit_rate(L); minus `delta` inside a planted band."""
    level = np.where(slate.flipped, slate.conf, slate.base) if scenario.moves_noise else slate.conf
    q = 0.5 + STEP * (level - 1 + slate.u_band)
    if scenario.band is not None:
        lo, hi = scenario.band
        q = q - scenario.delta * ((slate.conf >= lo) & (slate.conf <= hi))
    return np.clip(q, 0.0, 1.0)


# ---------------------------------------------------------------- rows, as the three tables hold them

GAME_COLUMNS = ("game_id", "season", "week", "game_type", "kickoff", "home_team", "away_team", "home_score",
                "away_score", "status", "is_synthetic")
PREDICTION_COLUMNS = (
    "prediction_id", "run_id", "game_id", "season", "week", "kickoff", "pick_side", "pick_team", "confidence",
    "market_side", "base_confidence", "basis", "market_home_p", "book_home_p", "exchange_home_p",
    "kalshi_home_p", "polymarket_home_p", "model_home_p", "n_books", "flags", "factors", "reasoning",
    "context_doc_ids", "trace_call_ids", "source", "model_version", "created_at", "is_synthetic")
OUTCOME_COLUMNS = ("prediction_id", "actual", "correct", "market_correct", "points", "home_score", "away_score",
                   "brier_agent", "brier_market", "brier_book", "brier_exchange", "brier_model", "graded_at")
# The columns memory._LATEST_GRADED returns, in its order (the tests check this against DuckDB).
SQL_COLUMNS = (*PREDICTION_COLUMNS, *OUTCOME_COLUMNS[1:-1], "home_team", "away_team")
_DISAGREE_FLAGS, _NO_FLAGS = '["exchange_disagrees"]', "[]"


@lru_cache(maxsize=64)
def _times(week: int) -> tuple[datetime, datetime, datetime]:
    kickoff = datetime(2026, 9, 10, 18) + timedelta(weeks=week - 1)
    return kickoff, kickoff - timedelta(days=1), kickoff + timedelta(days=1)


def make_row(week: int, slot: int, confidence: int, base: int, pick_home: bool, flipped: bool, correct: bool,
             book: float, exchange: float, model: float) -> dict[str, Any]:
    """One graded pick with every column of games, game_predictions and game_prediction_outcomes.
    Probabilities are for the home team; the market baseline is the books, as in every collected pick."""
    home_won = 1.0 if pick_home == correct else 0.0
    kickoff, created, graded = _times(week)
    home, away = f"H{slot:02d}", f"A{slot:02d}"
    gid = f"sim_{week:02d}_{slot:02d}"
    return {
        "game_id": gid, "season": 2026, "week": week, "game_type": "REG", "kickoff": kickoff,
        "home_team": home, "away_team": away, "home_score": 24 if home_won else 17,
        "away_score": 17 if home_won else 24, "status": "final", "is_synthetic": False,
        "prediction_id": f"{gid}_p", "run_id": f"sim_{week:02d}", "pick_side": "home" if pick_home else "away",
        "pick_team": home if pick_home else away, "confidence": confidence,
        "market_side": "home" if pick_home != flipped else "away", "base_confidence": base, "basis": "books",
        "market_home_p": book, "book_home_p": book, "exchange_home_p": exchange, "kalshi_home_p": None,
        "polymarket_home_p": None, "model_home_p": model, "n_books": 9,
        "flags": _DISAGREE_FLAGS if consensus.disagree(book, exchange) else _NO_FLAGS, "factors": "[]",
        "reasoning": "simulated", "context_doc_ids": "[]", "trace_call_ids": "[]", "source": "agent",
        "model_version": "eval_lessons", "created_at": created, "actual": "home" if home_won else "away",
        "correct": correct, "market_correct": correct != flipped, "points": confidence if correct else -confidence,
        "brier_agent": (expected_hit_rate(confidence) - correct) ** 2, "brier_market": (book - home_won) ** 2,
        "brier_book": (book - home_won) ** 2, "brier_exchange": (exchange - home_won) ** 2,
        "brier_model": (model - home_won) ** 2, "graded_at": graded,
    }


def build_rows(slate: Slate, scenario: Scenario, games: int = GAMES_PER_WEEK) -> list[dict[str, Any]]:
    """Grade a slate under a scenario: games 0..games-1 are week 1, the next `games` week 2, and so on."""
    q = true_probability(slate, scenario)
    correct = slate.u_win < q
    p_home = np.where(slate.pick_home, q, 1 - q)
    book = np.clip(p_home + slate.book_err, 0.01, 0.99)
    exchange = np.clip(p_home + slate.exchange_err, 0.01, 0.99)
    model = np.clip(p_home + slate.model_err, 0.01, 0.99)
    return [
        make_row(i // games + 1, i % games, int(slate.conf[i]), int(slate.base[i]), bool(slate.pick_home[i]),
                 bool(slate.flipped[i]), bool(correct[i]), float(book[i]), float(exchange[i]), float(model[i]))
        for i in range(len(q))
    ]


def as_tuples(rows: Sequence[dict[str, Any]]) -> list[tuple]:
    return [tuple(r[c] for c in SQL_COLUMNS) for r in rows]


def insert_history(conn: duckdb.DuckDBPyConnection, rows: Sequence[dict[str, Any]]) -> None:
    """Write simulated rows into the real tables (a database set up with data.db.init_schema)."""
    for table, cols in (("games", GAME_COLUMNS), ("game_predictions", PREDICTION_COLUMNS),
                        ("game_prediction_outcomes", OUTCOME_COLUMNS)):
        conn.executemany(f"INSERT INTO {table} ({', '.join(cols)}) VALUES ({', '.join('?' * len(cols))})",
                         [[r[c] for c in cols] for r in rows])


class _Cursor:
    def __init__(self, rows: Sequence[tuple]) -> None:
        self.description = [(c,) for c in SQL_COLUMNS]
        self._rows = rows

    def fetchall(self) -> list[tuple]:
        return list(self._rows)


class _RowsConnection:
    """Stands in for a DuckDB connection inside memory.track_record: answers its one query with the given rows
    (one graded, non-synthetic prediction per game, which is what that query returns). Any other query is an
    error, so a change to track_record cannot be silently mis-simulated."""

    def __init__(self, rows: Sequence[tuple]) -> None:
        self._rows = rows

    def execute(self, sql: str, params: list | None = None) -> _Cursor:
        if sql != memory._LATEST_GRADED or params:
            raise RuntimeError("eval_lessons only simulates memory._LATEST_GRADED; track_record changed")
        return _Cursor(self._rows)


def record_of(rows: Sequence[tuple]) -> dict[str, Any]:
    """memory.track_record over simulated rows (tuples in SQL_COLUMNS order)."""
    return memory.track_record(_RowsConnection(rows))


# ---------------------------------------------------------------- rules that turn a record into lessons


@contextmanager
def lesson_settings(min_n: int, gap: float) -> Iterator[None]:
    """memory.derive_lessons with other MIN_N / CALIBRATION_GAP for the duration of the block."""
    old = memory.MIN_N, memory.CALIBRATION_GAP
    memory.MIN_N, memory.CALIBRATION_GAP = min_n, gap
    try:
        yield
    finally:
        memory.MIN_N, memory.CALIBRATION_GAP = old


def calibration_groups(rec: dict[str, Any]) -> dict[str, dict[str, Any]]:
    """key -> n, hits, hit_rate, expected for every calibration group in a record (bands, raised, lowered)."""
    out = {f"band:{b['band']}": {k: b[k] for k in ("n", "hits", "hit_rate", "expected")} for b in rec["by_band"]}
    for name in ("raised", "lowered"):
        g = rec[name]
        if g:
            out[name] = {"n": g["n"], "hits": g["hits"], "hit_rate": g["hit_rate"], "expected": g["mean_expected"]}
    return out


def direction(rec: dict[str, Any], key: str) -> str:
    """Which way a lesson points: 'over' (hit below what the confidence implied) or 'under'; for flips 'hurt' or
    'paid'; '' for the source lessons."""
    if key == "flips":
        f = rec["flipped"]
        return "paid" if f["agent_hits"] > f["market_hits"] else "hurt"
    g = calibration_groups(rec).get(key)
    if g is None:
        return ""
    return "over" if g["hit_rate"] < g["expected"] else "under"


def group_sizes(rec: dict[str, Any]) -> dict[str, int]:
    sizes = {k: g["n"] for k, g in calibration_groups(rec).items()}
    sizes.update(flips=rec["flipped"]["n"], sources=rec["sources"]["paired_games"],
                 disagreement=rec["disagreement"]["n"])
    return sizes


def current_lessons(rec: dict[str, Any]) -> dict[str, str]:
    """The lessons memory.derive_lessons writes today, key -> direction."""
    return {key: direction(rec, key) for key in memory.derive_lessons(rec)}


@lru_cache(maxsize=1 << 16)
def binom_two_sided_p(k: int, n: int, p: float) -> float:
    """Exact two-sided binomial p-value: twice the smaller tail, capped at 1."""
    pmf = [math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(n + 1)]
    return min(1.0, 2 * min(sum(pmf[: k + 1]), sum(pmf[k:])))


def binomial_lessons(rec: dict[str, Any], alpha: float = 0.05, min_n: int = 5) -> dict[str, str]:
    """Sample-size-aware alternative: a calibration group gets a lesson when an exact binomial test of its hits
    against the implied rate rejects at alpha / (number of groups tested this week). The binomial is slightly
    wider than the true Poisson-binomial (levels differ inside a group), so the test errs on the quiet side."""
    groups = {k: g for k, g in calibration_groups(rec).items() if g["n"] >= min_n}
    if not groups:
        return {}
    cut = alpha / len(groups)
    return {k: ("over" if g["hit_rate"] < g["expected"] else "under") for k, g in groups.items()
            if binom_two_sided_p(g["hits"], g["n"], round(g["expected"], 12)) <= cut}


@dataclass(frozen=True)
class Rule:
    """A way to decide which calibration groups get a lesson."""

    name: str
    min_n: int
    gap: float | None = None  # memory.derive_lessons with MIN_N = min_n, CALIBRATION_GAP = gap
    alpha: float | None = None  # binomial_lessons

    def fired(self, rec: dict[str, Any]) -> dict[str, str]:
        if self.alpha is not None:
            return binomial_lessons(rec, self.alpha, self.min_n)
        if self.gap is None:
            raise ValueError(f"rule {self.name} has neither a gap nor an alpha")
        with lesson_settings(self.min_n, self.gap):
            keys = memory.derive_lessons(rec)
        return {k: direction(rec, k) for k in keys if k in CALIBRATION_KEYS}


def default_rules() -> tuple[Rule, ...]:
    rules = [Rule(f"gap: MIN_N {n:>2}, gap {g:.2f}" + (" (now)" if (n, g) == (8, 0.12) else ""), n, gap=g)
             for n in (8, 12, 20, 30) for g in (0.12, 0.16, 0.20)]
    rules += [Rule(f"binomial a={a:.2f} Bonf, n>={n}", n, alpha=a) for a, n in ((0.05, 5), (0.05, 8), (0.10, 5))]
    return tuple(rules)


def exact_false_rate(n: int, level: int, rule: Rule | None = None) -> float:
    """Exact chance that n calibrated picks, all at `level`, earn a band lesson: every hit count is pushed through
    the real track_record and the rule (memory.derive_lessons by default), weighted by its binomial chance."""
    p = expected_hit_rate(level)
    key = next(f"band:{name}" for name, (lo, hi) in memory.BANDS.items() if lo <= level <= hi)
    total = 0.0
    for hits in range(n + 1):
        rows = as_tuples([make_row(1, i, level, level, True, False, i < hits, 0.7, 0.7, 0.7) for i in range(n)])
        rec = record_of(rows)
        fired = current_lessons(rec) if rule is None else rule.fired(rec)
        if key in fired:
            total += math.comb(n, hits) * p**hits * (1 - p) ** (n - hits)
    return total


# ---------------------------------------------------------------- the Monte Carlo


def iter_records(scenario: Scenario, sims: int, seed: int = SEED, games: int = GAMES_PER_WEEK,
                 weeks: Sequence[int] = WEEKS) -> Iterator[tuple[int, int, dict[str, Any]]]:
    """(run, week, track_record of weeks 1..week) for `sims` simulated seasons."""
    for sim in range(sims):
        slate = draw_slate(slate_rng(seed, sim, scenario.profile), scenario.profile, max(weeks) * games)
        rows = as_tuples(build_rows(slate, scenario, games))
        for week in weeks:
            yield sim, week, record_of(rows[: week * games])


SWEEP_COLUMNS = (  # (label, scenario, week): the power columns of the sweep table
    ("hi-20 wk4", "high 20 pts over", 4),
    ("hi-20 wk8", "high 20 pts over", 8),
    ("hi-10 wk8", "high 10 pts over", 8),
    ("mid-10 wk4", "mid 10 pts over", 4),
    ("mid-10 wk8", "mid 10 pts over", 8),
    ("low-10 wk8", "low 10 pts over", 8),
)


@dataclass
class Audit:
    sims: int
    seed: int
    games: int
    weeks: tuple[int, ...]
    scenarios: tuple[Scenario, ...]
    rules: tuple[Rule, ...]
    lessons: dict[tuple[str, int], list[dict[str, str]]] = field(default_factory=dict)
    sizes: dict[tuple[str, int], list[dict[str, int]]] = field(default_factory=dict)
    sweep: dict[tuple[str, str, int], list[dict[str, str]]] = field(default_factory=dict)
    seconds: float = 0.0


def run_audit(sims: int = SIMS, seed: int = SEED, games: int = GAMES_PER_WEEK, weeks: Sequence[int] = WEEKS,
              scenarios: Sequence[Scenario] | None = None, rules: Sequence[Rule] | None = None) -> Audit:
    """Simulate every scenario and record which lessons each rule writes after each graded week."""
    started = time.perf_counter()
    scenarios = tuple(scenarios or default_scenarios())
    rules = tuple(default_rules() if rules is None else rules)
    audit = Audit(sims, seed, games, tuple(weeks), scenarios, rules)
    null = scenarios[0].name
    sweep_cells = {(null, w) for w in weeks} | {(sc, w) for _, sc, w in SWEEP_COLUMNS}
    for scenario in scenarios:
        for _sim, week, rec in iter_records(scenario, sims, seed, games, weeks):
            cell = (scenario.name, week)
            audit.lessons.setdefault(cell, []).append(current_lessons(rec))
            audit.sizes.setdefault(cell, []).append(group_sizes(rec))
            if cell in sweep_cells:
                for rule in rules:
                    audit.sweep.setdefault((rule.name, *cell), []).append(rule.fired(rec))
    audit.seconds = time.perf_counter() - started
    return audit


# ---------------------------------------------------------------- summaries


def _share(flags: Sequence[bool]) -> float | None:
    return sum(flags) / len(flags) if flags else None


def _hit(run: dict[str, str], keys: Sequence[str] | None) -> bool:
    return any(k in run for k in keys) if keys else bool(run)


def lesson_rate(audit: Audit, scenario: str, week: int, keys: Sequence[str] | None = None) -> float | None:
    """Share of runs whose record after `week` graded weeks yields any of `keys` (any lesson by default)."""
    return _share([_hit(run, keys) for run in audit.lessons.get((scenario, week), [])])


def ever_rate(audit: Audit, scenario: str, keys: Sequence[str] | None = None,
              weeks: Sequence[int] = EVER_WEEKS) -> float | None:
    """Share of runs with any of `keys` in at least one of `weeks`."""
    per_week = [audit.lessons.get((scenario, w), []) for w in weeks]
    if not all(per_week):
        return None
    return _share([any(_hit(runs[i], keys) for runs in per_week) for i in range(len(per_week[0]))])


def _detected(fired: dict[str, str], scenario: Scenario) -> bool:
    return any(fired.get(key) == way for key, way in scenario.target)


def detection_rate(audit: Audit, scenario: Scenario, week: int, rule: Rule | None = None) -> float | None:
    """Share of runs where the right lesson, pointing the right way, is in that week's record."""
    runs = (audit.lessons.get((scenario.name, week), []) if rule is None
            else audit.sweep.get((rule.name, scenario.name, week), []))
    return _share([_detected(run, scenario) for run in runs])


def mean_size(audit: Audit, scenario: str, week: int, key: str) -> float | None:
    runs = audit.sizes.get((scenario, week), [])
    return sum(r.get(key, 0) for r in runs) / len(runs) if runs else None


def _pct(x: float | None, width: int = 7) -> str:
    return f"{'n/a':>{width}}" if x is None else f"{x:>{width}.1%}"


def _num(x: float | None, width: int = 7) -> str:
    return f"{'n/a':>{width}}" if x is None else f"{x:>{width}.1f}"


def lesson_table(audit: Audit, scenario: Scenario) -> str:
    weeks = "".join(f"{'wk' + str(w):>7}" for w in audit.weeks)
    lines = [(f"False lessons: {scenario.name} ({scenario.profile.name} profile). Share of runs whose record after "
              "that many graded weeks writes the lesson; n@wk4 = mean picks in the group by week 4."),
             f"{'lesson key':<20}{weeks}{'ever1-4':>9}{'n@wk4':>7}"]
    for key in LESSON_KEYS:
        lines.append(f"{key:<20}" + "".join(_pct(lesson_rate(audit, scenario.name, w, [key])) for w in audit.weeks)
                     + _pct(ever_rate(audit, scenario.name, [key]), 9) + _num(mean_size(audit, scenario.name, 4, key)))
    lines.append(f"{'ANY false lesson':<20}" + "".join(_pct(lesson_rate(audit, scenario.name, w)) for w in audit.weeks)
                 + _pct(ever_rate(audit, scenario.name), 9))
    return "\n".join(lines)


def power_table(audit: Audit) -> str:
    weeks = "".join(f"{'wk' + str(w):>7}" for w in audit.weeks)
    lines = [(f"Power, current settings (MIN_N {memory.MIN_N}, CALIBRATION_GAP {memory.CALIBRATION_GAP}): share "
              "of runs whose record that week writes the right lesson, pointing the right way."),
             f"{'planted problem':<20}{weeks}{'n@wk4':>7}"]
    for sc in audit.scenarios:
        if sc.is_null:
            continue
        n4 = sum(mean_size(audit, sc.name, 4, key) or 0.0 for key, _ in sc.target)
        lines.append(f"{sc.name:<20}" + "".join(_pct(detection_rate(audit, sc, w)) for w in audit.weeks) + _num(n4))
    return "\n".join(lines)


def sweep_rows(audit: Audit) -> list[dict[str, Any]]:
    """Per rule: the worst audited week's share of records with a false calibration lesson, the share of runs
    with one in weeks 1-4, and power in each SWEEP_COLUMNS cell."""
    by_name = {sc.name: sc for sc in audit.scenarios}
    null = audit.scenarios[0].name
    out = []
    for rule in audit.rules:
        weekly = [_share([bool(r) for r in audit.sweep.get((rule.name, null, w), [])]) for w in audit.weeks]
        known_weekly = [x for x in weekly if x is not None]
        early = [audit.sweep.get((rule.name, null, w), []) for w in EVER_WEEKS]
        ever = (_share([any(bool(runs[i]) for runs in early) for i in range(len(early[0]))])
                if all(early) else None)
        power = {label: detection_rate(audit, by_name[sc], w, rule) for label, sc, w in SWEEP_COLUMNS
                 if sc in by_name}
        known = [p for p in power.values() if p is not None]
        out.append({"rule": rule, "fp_worst": max(known_weekly) if known_weekly else None, "fp_ever": ever,
                    "power": power, "mean_power": sum(known) / len(known) if known else None})
    return out


def sweep_table(rows: list[dict[str, Any]]) -> str:
    labels = [label for label, _, _ in SWEEP_COLUMNS]
    lines = [("Sweep (calibration lessons only: bands, raised, lowered). FP worst = the worst audited week's share "
              "of records with a false lesson for a calibrated agent; FP 1-4 = share of runs with one in weeks 1-4; "
              "then power against a planted overconfident band, and its mean."),
             f"{'rule':<30}{'FP worst':>9}{'FP 1-4':>8}" + "".join(f"{label:>11}" for label in labels)
             + f"{'mean':>7}"]
    for r in rows:
        lines.append(f"{r['rule'].name:<30}{_pct(r['fp_worst'], 9)}{_pct(r['fp_ever'], 8)}"
                     + "".join(_pct(r["power"].get(label), 11) for label in labels) + _pct(r["mean_power"]))
    return "\n".join(lines)


def pick_rule(rows: list[dict[str, Any]], target: float = FP_TARGET) -> dict[str, Any]:
    """The most powerful rule whose worst week has false lessons in at most `target` of records (the quietest
    rule when none qualifies)."""
    ok = [r for r in rows if r["fp_worst"] is not None and r["fp_worst"] <= target]
    if ok:
        return max(ok, key=lambda r: (r["mean_power"] or 0.0, -(r["fp_worst"] or 0.0)))
    return min(rows, key=lambda r: r["fp_worst"] if r["fp_worst"] is not None else 1.0)


def _short(rule: Rule) -> str:
    if rule.alpha is not None:
        return f"an exact binomial test at alpha {rule.alpha:.2f}, Bonferroni over the groups tested, n >= {rule.min_n}"
    return f"MIN_N {rule.min_n}, gap {rule.gap:.2f}"


def recommendation(audit: Audit, rows: list[dict[str, Any]]) -> str:
    """One paragraph, every number taken from the audit."""
    null = audit.scenarios[0].name
    now = next(r for r in rows if r["rule"].gap == memory.CALIBRATION_GAP and r["rule"].min_n == memory.MIN_N)
    best = pick_rule(rows)
    gaps_ok = [r for r in rows if r["rule"].alpha is None and r["fp_worst"] is not None
               and r["fp_worst"] <= FP_TARGET]
    best_gap = max(gaps_ok, key=lambda r: r["mean_power"] or 0.0) if gaps_ok else None
    worst = sorted(LESSON_KEYS, key=lambda k: lesson_rate(audit, null, 4, [k]) or 0.0, reverse=True)[:2]
    flips = max(lesson_rate(audit, sc.name, w, ["flips"]) or 0.0 for sc in audit.scenarios if sc.is_null
                for w in audit.weeks)
    sd8 = math.sqrt(expected_hit_rate(1) * (1 - expected_hit_rate(1)) / memory.MIN_N)
    last = max(audit.weeks)
    p, b = now["power"], best["power"]

    def pct(x: float | None) -> str:
        return "n/a" if x is None else f"{x:.0%}"

    text = (
        f"Recommendation. With today's settings (MIN_N {memory.MIN_N}, CALIBRATION_GAP "
        f"{memory.CALIBRATION_GAP}) a perfectly calibrated agent is handed at least one false lesson in "
        f"{pct(lesson_rate(audit, null, 2))} of week-2 and {pct(lesson_rate(audit, null, 4))} of week-4 records, "
        f"and in {pct(ever_rate(audit, null))} of runs at some point in the first four graded weeks; most come from "
        f"{worst[0]} ({pct(lesson_rate(audit, null, 4, [worst[0]]))} at week 4) and {worst[1]} "
        f"({pct(lesson_rate(audit, null, 4, [worst[1]]))}), the groups that reach n = {memory.MIN_N} first, where "
        f"one standard deviation of a hit rate (up to {sd8:.2f} at n = {memory.MIN_N}) is bigger than the "
        f"{memory.CALIBRATION_GAP} gap. It is also slow where it matters: the high band holds "
        f"{_num(mean_size(audit, null, 4, BAND_KEYS[2]), 0).strip()} picks by week 4, so a 20-point overconfident "
        f"high band is caught in {pct(p.get('hi-20 wk4'))} of week-4 and {pct(p.get('hi-20 wk8'))} of week-8 "
        f"records, while the same rule writes a false high-band lesson for a calibrated agent in "
        f"{pct(lesson_rate(audit, null, last, [BAND_KEYS[2]]))} of week-{last} records, so a high-band lesson at "
        f"that size is weak evidence. ")
    if best_gap is not None and best_gap is not best:
        text += (f"The best fixed pair whose worst week stays at or below {FP_TARGET:.0%} false lessons is "
                 f"{_short(best_gap['rule'])} (mean power {pct(best_gap['mean_power'])}). ")
    elif best_gap is None:
        text += (f"No fixed MIN_N / gap pair in the sweep keeps every week at or below {FP_TARGET:.0%} false "
                 "lessons. ")
    text += (
        f"Switch to {_short(best['rule'])}: false calibration lessons in at most {pct(best['fp_worst'])} of any "
        f"week's records (now up to {pct(now['fp_worst'])}) and in {pct(best['fp_ever'])} of runs over weeks 1-4 "
        f"(now {pct(now['fp_ever'])}). The price is power (mean {pct(best['mean_power'])} against "
        f"{pct(now['mean_power'])}; a 20-point overconfident high band is caught in {pct(b.get('hi-20 wk8'))} of "
        f"week-8 records), but today's extra power is bought with the false lessons above: with 14 picks a week no "
        f"rule can show a 10-point miscalibration within a month, so a lesson should be rare and, when it appears, "
        f"worth acting on. Also fix the flips rule (a lesson on every outcome at exactly {memory.MIN_FLIPPED} flips; "
        f"up to {pct(flips)} of simulated weekly records), and until both land show lessons to the agent as a "
        f"pattern to check, not an instruction.")
    return text


def format_audit(audit: Audit, profiles: Sequence[Profile]) -> str:
    rows = sweep_rows(audit)
    se = 0.5 / math.sqrt(audit.sims)
    parts = [
        (f"Lesson-loop audit: {audit.sims} simulated runs per scenario, seed {audit.seed}, {audit.games} graded "
         f"picks per week, {audit.seconds:.0f} s. Standard error of any rate is at most {se:.1%}."),
        *(f"  {p.describe()}" for p in profiles), "",
        *(lesson_table(audit, sc) + "\n" for sc in audit.scenarios if sc.is_null),
        power_table(audit), "",
        sweep_table(rows), "",
        recommendation(audit, rows),
    ]
    return "\n".join(parts)


def main(argv: Sequence[str] | None = None) -> None:
    ap = argparse.ArgumentParser(description="Monte Carlo audit of the lesson loop in model/memory.py")
    ap.add_argument("--sims", type=int, default=SIMS, help=f"simulated runs per scenario (default {SIMS})")
    ap.add_argument("--seed", type=int, default=SEED)
    ap.add_argument("--games", type=int, default=GAMES_PER_WEEK, help="graded picks per week")
    ap.add_argument("--csv", type=Path, default=None,
                    help="rebuild the observed profile from this game_predictions CSV (default: 18 Nov snapshot)")
    args = ap.parse_args(argv)
    observed = profile_from_csv(args.csv) if args.csv else OBSERVED
    active = replace(observed, name="active", **ACTIVE_MOVES)
    audit = run_audit(args.sims, args.seed, args.games, scenarios=default_scenarios(observed, active))
    print(format_audit(audit, (observed, active)))


if __name__ == "__main__":
    main()
