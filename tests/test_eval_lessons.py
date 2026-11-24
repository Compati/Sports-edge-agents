"""Tests for the lesson-loop Monte Carlo audit (model/eval_lessons.py). Offline, seeded and fast."""
import csv
import math

import duckdb
import numpy as np
import pytest

from contracts.confidence import STEP, expected_hit_rate
from data.db import init_schema
from model import eval_lessons as el
from model import memory


def _close(a, b, path="record"):
    """Recursive equality with a float tolerance (DuckDB may sum rows in another order)."""
    if isinstance(a, dict):
        assert isinstance(b, dict) and a.keys() == b.keys(), path
        for k in a:
            _close(a[k], b[k], f"{path}.{k}")
    elif isinstance(a, list):
        assert isinstance(b, list) and len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b, strict=True)):
            _close(x, y, f"{path}[{i}]")
    elif isinstance(a, float) or isinstance(b, float):
        assert a is not None and b is not None and math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-12), path
    else:
        assert a == b, path


def _history(scenario: el.Scenario, weeks: int, seed: int) -> list[dict]:
    slate = el.draw_slate(el.slate_rng(seed, 0, scenario.profile), scenario.profile, weeks * el.GAMES_PER_WEEK)
    return el.build_rows(slate, scenario)


# ---------------------------------------------------------------- the simulation goes through the real code


def test_db_path_gives_the_same_record_and_lessons(tmp_path):
    """The in-memory shortcut equals a real DuckDB built with init_schema: same columns, record and lessons."""
    scenario = el.Scenario("low band off", el.ACTIVE, band=(1, 3), delta=0.15)
    rows = _history(scenario, weeks=4, seed=3)
    conn = duckdb.connect(":memory:")
    init_schema(conn)
    el.insert_history(conn, rows)

    assert tuple(d[0] for d in conn.execute(memory._LATEST_GRADED).description) == el.SQL_COLUMNS
    via_db = memory.track_record(conn)
    in_memory = el.record_of(el.as_tuples(rows))
    _close(via_db, in_memory)
    lessons = memory.derive_lessons(via_db)
    assert lessons == memory.derive_lessons(in_memory)
    # the history exercises every group a lesson reads, and some lessons fire
    assert via_db["n_graded"] == len(rows) == via_db["sources"]["paired_games"]
    assert via_db["flipped"]["n"] and via_db["raised"] and via_db["lowered"] and len(via_db["by_band"]) == 3
    assert lessons
    # and refresh_lessons (what the weekly run calls) activates exactly those keys
    active = memory.refresh_lessons(conn, veto_path=tmp_path / "vetoed.txt")
    assert sorted(active) == sorted(f"auto:{k}" for k in lessons)


def test_rows_connection_refuses_any_other_query():
    with pytest.raises(RuntimeError, match="track_record changed"):
        el._RowsConnection([]).execute("SELECT 1")


def test_lesson_settings_patches_and_restores_the_constants():
    before = memory.MIN_N, memory.CALIBRATION_GAP
    with pytest.raises(ZeroDivisionError), el.lesson_settings(30, 0.2):
        assert (memory.MIN_N, memory.CALIBRATION_GAP) == (30, 0.2)
        _ = 1 / 0
    assert (memory.MIN_N, memory.CALIBRATION_GAP) == before


# ---------------------------------------------------------------- the generative model


def test_calibrated_outcomes_hit_the_implied_rate():
    flat = el.Profile("flat", (1.0,) * 10, 0.0, 0.0, 0.0)
    slate = el.draw_slate(np.random.default_rng(3), flat, 40_000)
    q = el.true_probability(slate, el.Scenario("calibrated", flat))
    won = slate.u_win < q
    for level in range(1, 11):
        sel = slate.conf == level
        p = expected_hit_rate(level)
        assert abs(q[sel].mean() - p) < 0.002
        assert abs(won[sel].mean() - p) < 4 * math.sqrt(p * (1 - p) / sel.sum())


def test_slate_follows_the_profile():
    slate = el.draw_slate(np.random.default_rng(4), el.ACTIVE, 20_000)
    same = ~slate.flipped
    above_one = 1 - el.ACTIVE.level_weights[0] / sum(el.ACTIVE.level_weights)  # a level-1 baseline cannot go lower
    assert abs(slate.flipped.mean() - el.ACTIVE.p_flip) < 0.01
    assert abs((same & (slate.conf < slate.base)).mean() - el.ACTIVE.p_lower * above_one) < 0.012
    assert abs((same & (slate.conf > slate.base)).mean() - el.ACTIVE.p_raise) < 0.01
    assert (slate.conf[slate.flipped] == 1).all()
    assert (abs(slate.conf[same] - slate.base[same]) <= 1).all()
    assert slate.conf.min() >= 1 and slate.conf.max() <= 10
    weights = np.asarray(el.ACTIVE.level_weights) / sum(el.ACTIVE.level_weights)
    for level, w in enumerate(weights, start=1):
        assert abs((slate.base == level).mean() - w) < 0.015


def test_planted_band_is_overconfident_only_inside_the_band():
    slate = el.draw_slate(np.random.default_rng(5), el.OBSERVED, 5000)
    null = el.true_probability(slate, el.Scenario("c", el.OBSERVED))
    off = el.true_probability(slate, el.Scenario("h", el.OBSERVED, band=(7, 10), delta=0.2))
    inside = slate.conf >= 7
    assert inside.any() and np.allclose(null[inside] - off[inside], 0.2)
    assert np.array_equal(null[~inside], off[~inside])


def test_moves_noise_puts_moved_picks_at_the_baseline_level():
    slate = el.draw_slate(np.random.default_rng(6), el.ACTIVE, 5000)
    q = el.true_probability(slate, el.Scenario("m", el.ACTIVE, moves_noise=True))
    moved = (slate.conf != slate.base) & ~slate.flipped
    centre = np.array([expected_hit_rate(int(b)) for b in slate.base[moved]])
    assert moved.any() and (abs(q[moved] - centre) <= STEP / 2 + 1e-12).all()


def test_profile_counts_use_the_rule_of_succession():
    assert sum(el.OBSERVED.level_weights) == el.OBSERVED_COUNTS["n"] == 29
    assert el.OBSERVED.p_lower == pytest.approx(3 / 31)  # (2 lowered + 1) / (29 + 2)
    assert el.OBSERVED.p_raise == el.OBSERVED.p_flip == pytest.approx(1 / 31)


def test_profile_from_csv_uses_the_latest_real_row_per_game(tmp_path):
    path = tmp_path / "game_predictions.csv"
    cols = ["game_id", "created_at", "is_synthetic", "base_confidence", "confidence", "pick_side", "market_side"]
    data = [
        ["g1", "2026-11-05 10:00", "false", "4", "4", "home", "home"],
        ["g1", "2026-11-05 12:00", "false", "5", "4", "home", "home"],  # re-run: this one counts (lowered)
        ["g2", "2026-11-05 12:00", "false", "7", "8", "away", "away"],  # raised
        ["g3", "2026-11-05 12:00", "false", "2", "1", "away", "home"],  # flipped
        ["g4", "2026-11-05 12:00", "true", "9", "9", "home", "home"],  # synthetic: ignored
    ]
    with path.open("w", encoding="utf-8", newline="") as f:
        csv.writer(f).writerows([cols, *data])
    prof = el.profile_from_csv(path)
    assert prof.level_weights[4] == prof.level_weights[6] == prof.level_weights[1] == 1.0
    assert sum(prof.level_weights) == 3
    assert prof.p_lower == prof.p_raise == prof.p_flip == pytest.approx(2 / 5)


# ---------------------------------------------------------------- the rules


def test_binomial_p_value():
    assert el.binom_two_sided_p(0, 8, 0.5) == pytest.approx(2 / 256)
    assert el.binom_two_sided_p(4, 8, 0.5) == 1.0
    assert el.binom_two_sided_p(3, 10, 0.5) == pytest.approx(el.binom_two_sided_p(7, 10, 0.5))
    n, k, p = 11, 6, 0.825
    lower = sum(math.comb(n, i) * p**i * (1 - p) ** (n - i) for i in range(k + 1))
    assert el.binom_two_sided_p(k, n, p) == pytest.approx(2 * lower)


def _band(name: str, n: int, hits: int, expected: float) -> dict:
    return {"band": name, "n": n, "hits": hits, "hit_rate": hits / n, "expected": expected}


def test_binomial_lessons_correct_for_the_groups_tested():
    low = _band("low (1-3)", 40, 16, 0.575)
    p = el.binom_two_sided_p(16, 40, 0.575)
    assert 0.05 / 3 < p <= 0.05  # significant alone, not after a correction for three groups
    alone = {"by_band": [low], "raised": None, "lowered": None}
    assert el.binomial_lessons(alone) == {"band:low (1-3)": "over"}
    three = {"by_band": [low, _band("mid (4-6)", 20, 15, 0.75), _band("high (7-10)", 8, 7, 0.825)],
             "raised": None, "lowered": None}
    assert el.binomial_lessons(three) == {}
    small = {"by_band": [low, _band("high (7-10)", 4, 0, 0.825)], "raised": None, "lowered": None}
    assert el.binomial_lessons(small, min_n=5) == {"band:low (1-3)": "over"}  # n=4 is not tested, not counted


@pytest.mark.parametrize(("n", "level"), [(8, 1), (8, 7), (20, 4)])
def test_exact_false_rate_matches_the_closed_form(n, level):
    p = expected_hit_rate(level)
    closed = sum(math.comb(n, h) * p**h * (1 - p) ** (n - h) for h in range(n + 1)
                 if abs(h / n - p) >= memory.CALIBRATION_GAP)
    assert el.exact_false_rate(n, level) == pytest.approx(closed)


def test_monte_carlo_matches_the_exact_rate():
    """Simulated weeks through the real code give the false-lesson rate the exact binomial predicts."""
    one = el.Profile("level 1", (1.0,) + (0.0,) * 9, 0.0, 0.0, 0.0)
    runs = [el.current_lessons(rec) for _, _, rec in
            el.iter_records(el.Scenario("calibrated", one), sims=1500, seed=1, games=8, weeks=(1,))]
    mc = sum("band:low (1-3)" in r for r in runs) / len(runs)
    exact = el.exact_false_rate(8, 1)
    assert 0.4 < exact < 0.6
    assert abs(mc - exact) < 4 * math.sqrt(exact * (1 - exact) / len(runs))


def test_binomial_rule_keeps_the_exact_false_rate_below_alpha():
    rule = el.Rule("binomial", 5, alpha=0.05)
    for level in (1, 4, 7, 9):
        for n in (5, 8, 13, 21, 34):
            assert el.exact_false_rate(n, level, rule) <= 0.05


def test_pick_rule_prefers_power_within_the_false_lesson_budget():
    def row(name: str, fp: float, power: float) -> dict:
        return {"rule": el.Rule(name, 8, gap=0.1), "fp_worst": fp, "fp_ever": fp, "power": {},
                "mean_power": power}

    assert el.pick_rule([row("noisy", 0.5, 0.9), row("ok", 0.04, 0.2), row("quiet", 0.0, 0.05)])["rule"].name == "ok"
    assert el.pick_rule([row("noisy", 0.5, 0.9), row("less", 0.3, 0.5)])["rule"].name == "less"


# ---------------------------------------------------------------- the audit and the command


def test_audit_is_deterministic_and_consistent():
    a = el.run_audit(sims=4, seed=5, games=6)
    b = el.run_audit(sims=4, seed=5, games=6)
    assert a.lessons == b.lessons and a.sweep == b.sweep and a.sizes == b.sizes
    assert el.run_audit(sims=4, seed=6, games=6).sizes != a.sizes
    null = a.scenarios[0].name
    for w in a.weeks:
        anything = el.lesson_rate(a, null, w)
        assert all(el.lesson_rate(a, null, w, [k]) <= anything for k in el.LESSON_KEYS)
    assert all(el.lesson_rate(a, null, w) <= el.ever_rate(a, null) for w in el.EVER_WEEKS)
    rows = el.sweep_rows(a)
    assert len(rows) == len(el.default_rules())
    assert all(0.0 <= r["fp_worst"] <= 1.0 and 0.0 <= r["mean_power"] <= 1.0 for r in rows)


def test_command_prints_every_table(capsys, tmp_path):
    el.main(["--sims", "3", "--games", "6", "--seed", "1"])
    out = capsys.readouterr().out
    for part in ("False lessons: calibrated (observed", "False lessons: calibrated, active agent", "Power, current",
                 "Sweep", "binomial a=0.05 Bonf", "Recommendation."):
        assert part in out
    path = tmp_path / "game_predictions.csv"
    path.write_text("game_id,created_at,base_confidence,confidence,pick_side,market_side\n"
                    "g1,2026-11-05,3,3,home,home\ng2,2026-11-05,6,6,away,away\n", encoding="utf-8")
    el.main(["--sims", "2", "--games", "4", "--csv", str(path)])
    assert "observed profile: baseline levels 3:50% 6:50%" in capsys.readouterr().out


# ---------------------------------------------------------------- defects in model/memory.py (not fixed here)


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="derive_lessons writes a flips lesson on every outcome at exactly MIN_FLIPPED=5 flips: "
                          "|2*hits-5|/5 >= FLIP_GAP=0.20 always (proposed patch in model/eval_lessons.py)")
def test_flips_lesson_is_not_certain_at_min_flipped():
    n = memory.MIN_FLIPPED
    fired = []
    for hits in range(n + 1):
        rows = [el.make_row(1, i, 1, 1, True, True, i < hits, 0.5, 0.5, 0.5) for i in range(n)]
        rec = el.record_of(el.as_tuples(rows))
        assert rec["flipped"]["n"] == n
        fired.append("flips" in memory.derive_lessons(rec))
    assert not all(fired), "every possible record of MIN_FLIPPED flips writes a flips lesson"


@pytest.mark.xfail(strict=True, raises=AssertionError,
                   reason="MIN_N=8 / CALIBRATION_GAP=0.12: a calibrated agent with n=MIN_N picks in a band earns a "
                          "false band lesson 49% of the time at level 1, 72% at level 3, 61% at level 8 (exact "
                          "binomial; one hit moves the rate 12.5 points, more than the gap)")
def test_band_rule_rarely_teaches_a_calibrated_agent():
    worst = max(el.exact_false_rate(memory.MIN_N, level) for level in range(1, 11))
    assert worst <= 0.10
