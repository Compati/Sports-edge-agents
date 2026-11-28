"""Independent evaluation of the weekly picks: outcomes, power, and a data audit.

This is Saadat's evaluation layer. It does not trust `game_prediction_outcomes`: every grade is recomputed from
the scores in `games` and the stored outcomes are checked against it.

  outcomes   per source: hit rate, Brier, log loss, points; paired differences with bootstrap intervals; calibration
  power      how many graded games it would take to see an edge of a given size, and the most the agent's
             confidence moves could have gained (an upper bound)
  moves      every graded confidence move, the evidence code tagged it with (backed / unbacked), and whether it
             helped; how many moves it would take to tell helpful moves from a coin flip
  audit      pick timing, duplicates, coverage of each week, stored grades vs recomputed, traceability

Why a "like-for-like" baseline. The stored `brier_agent` scores the agent's confidence LEVEL read as a probability
(the middle of its 5-point band, `expected_hit_rate`), while `brier_market` scores the market's exact probability.
A pick that copies the market exactly still loses Brier to the market, because rounding a probability to its band
middle adds error. The fair reference for the agent's judgement is the market baseline's own level
(`base_confidence`) scored the same way: `baseline_level` below. The gap between `baseline_level` and `market` is
the cost of the 1-10 scale itself, not of any decision.

Run:  python -m model.evaluation [outcomes|power|moves|audit|all] [--db var/nfl.duckdb] [--weeks 9 10] [--json]
"""
from __future__ import annotations

import argparse
import json
import math
from typing import Any

import duckdb
import numpy as np

from contracts.confidence import LEVELS, expected_hit_rate
from data.db import connect
from model.edge_hunts import paired_bootstrap, sign_test, wilson

EPS = 1e-6
Z_ALPHA, Z_POWER = 1.959964, 0.841621  # two-sided 5% test, 80% power
EFFECTS = (0.002, 0.005, 0.01)  # Brier edges worth asking about
TOLERANCE = 1e-9

# Latest pre-kickoff prediction per game (what memory and grading use), with the final score from `games`.
LATEST_PREDICTIONS = """
    SELECT p.*, g.home_score, g.away_score, g.status, g.home_team, g.away_team
    FROM game_predictions p JOIN games g USING (game_id)
    WHERE NOT p.is_synthetic AND (p.kickoff IS NULL OR p.created_at < p.kickoff)
          AND p.season = ? {weeks}
    QUALIFY row_number() OVER (PARTITION BY p.game_id ORDER BY p.created_at DESC) = 1
    ORDER BY p.week, p.kickoff, p.game_id
"""

SOURCES = ("agent", "baseline_level", "market", "books", "exchange", "kalshi", "polymarket", "model")


# ---------------------------------------------------------------- loading

def _rows(conn: duckdb.DuckDBPyConnection, sql: str, params: list) -> list[dict]:
    cur = conn.execute(sql, params)
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def load_predictions(conn: duckdb.DuckDBPyConnection, season: int, weeks: list[int] | None = None) -> list[dict]:
    clause, params = "", [season]
    if weeks:
        clause = f"AND p.week IN ({', '.join('?' for _ in weeks)})"
        params += list(weeks)
    return _rows(conn, LATEST_PREDICTIONS.format(weeks=clause), params)


def _pick_p(home_p: float | None, side: str) -> float | None:
    return None if home_p is None else (home_p if side == "home" else 1 - home_p)


def graded(rows: list[dict]) -> list[dict]:
    """One record per final, non-tied game: y (1 if the pick won) and each source's probability FOR THE PICK."""
    out = []
    for r in rows:
        if r["status"] != "final" or r["home_score"] is None or r["home_score"] == r["away_score"]:
            continue
        actual = "home" if r["home_score"] > r["away_score"] else "away"
        side = r["pick_side"]
        flipped = side != r["market_side"]
        base_p = expected_hit_rate(r["base_confidence"])  # for the market's side
        out.append({
            "game_id": r["game_id"], "week": r["week"], "pick_team": r["pick_team"], "side": side,
            "confidence": r["confidence"], "base_confidence": r["base_confidence"], "flipped": flipped,
            "y": 1.0 if actual == side else 0.0, "market_y": 1.0 if actual == r["market_side"] else 0.0,
            "p": {
                "agent": expected_hit_rate(r["confidence"]),
                "baseline_level": 1 - base_p if flipped else base_p,
                "market": _pick_p(r["market_home_p"], side),
                "books": _pick_p(r["book_home_p"], side),
                "exchange": _pick_p(r["exchange_home_p"], side),
                "kalshi": _pick_p(r["kalshi_home_p"], side),
                "polymarket": _pick_p(r["polymarket_home_p"], side),
                "model": _pick_p(r["model_home_p"], side),
            },
        })
    return out


# ---------------------------------------------------------------- metrics

def brier(p: float, y: float) -> float:
    return (p - y) ** 2


def log_loss(p: float, y: float) -> float:
    p = min(max(p, EPS), 1 - EPS)
    return -(y * math.log(p) + (1 - y) * math.log(1 - p))


def source_table(g: list[dict]) -> list[dict]:
    """Per source, on the games where it has a probability."""
    out = []
    for s in SOURCES:
        sel = [r for r in g if r["p"][s] is not None]
        if not sel:
            continue
        out.append({
            "source": s, "n": len(sel),
            "brier": float(np.mean([brier(r["p"][s], r["y"]) for r in sel])),
            "log_loss": float(np.mean([log_loss(r["p"][s], r["y"]) for r in sel])),
        })
    return out


def paired(g: list[dict], a: str, b: str) -> dict[str, Any] | None:
    """Brier(a) - Brier(b) per game on the games both have: mean, 95% bootstrap interval, sign test. Negative = a better."""
    sel = [r for r in g if r["p"][a] is not None and r["p"][b] is not None]
    if not sel:
        return None
    diff = np.array([brier(r["p"][a], r["y"]) - brier(r["p"][b], r["y"]) for r in sel])
    mean, lo, hi = paired_bootstrap(diff)
    better, worse = int((diff < -TOLERANCE).sum()), int((diff > TOLERANCE).sum())
    return {"a": a, "b": b, "n": len(sel), "mean": mean, "low": lo, "high": hi, "sd": float(diff.std(ddof=1))
            if len(sel) > 1 else 0.0, "a_better": better, "b_better": worse, "ties": len(sel) - better - worse,
            "sign_p": sign_test(better, worse) if better + worse else 1.0}


def hit_summary(g: list[dict]) -> dict[str, Any]:
    n = len(g)
    k = int(sum(r["y"] for r in g))
    km = int(sum(r["market_y"] for r in g))
    lo, hi = wilson(k, n)
    expected = float(np.mean([r["p"]["agent"] for r in g])) if g else 0.0
    points = int(sum(r["confidence"] if r["y"] else -r["confidence"] for r in g))
    return {"n": n, "hits": k, "hit_rate": k / n if n else None, "low": lo, "high": hi, "market_hits": km,
            "expected_hit_rate": expected, "points": points,
            "flips": sum(r["flipped"] for r in g),
            "moves": sum(r["confidence"] != r["base_confidence"] or r["flipped"] for r in g)}


def calibration(g: list[dict]) -> list[dict]:
    """Hit rate per agent confidence level against what the level implies, with a 95% Wilson interval and a z-score."""
    out = []
    for level in range(1, LEVELS + 1):
        sel = [r for r in g if r["confidence"] == level]
        if not sel:
            continue
        n, k, e = len(sel), int(sum(r["y"] for r in sel)), expected_hit_rate(level)
        lo, hi = wilson(k, n)
        z = (k / n - e) / math.sqrt(e * (1 - e) / n)
        out.append({"level": level, "n": n, "hits": k, "hit_rate": k / n, "expected": e, "low": lo, "high": hi,
                    "z": z, "inside": lo <= e <= hi})
    return out


def outcomes(g: list[dict]) -> dict[str, Any]:
    weeks = sorted({r["week"] for r in g})
    return {
        "weeks": weeks, "summary": hit_summary(g), "sources": source_table(g),
        "by_week": [{"week": w, **hit_summary([r for r in g if r["week"] == w])} for w in weeks],
        "paired": [x for x in (
            paired(g, "agent", "baseline_level"),   # the agent's judgement, like for like
            paired(g, "agent", "market"),           # what the stored grades compare
            paired(g, "baseline_level", "market"),  # the cost of the 1-10 scale alone
            paired(g, "exchange", "books"),
            paired(g, "model", "market"),
        ) if x],
        "calibration": calibration(g),
    }


# ---------------------------------------------------------------- power and bounds

def games_needed(sd: float, effect: float) -> int | None:
    """Paired games needed to detect a mean Brier difference `effect` at 5% (two-sided) with 80% power."""
    if sd <= 0 or effect <= 0:
        return None
    return math.ceil(((Z_ALPHA + Z_POWER) * sd / effect) ** 2)


def move_bound(g: list[dict]) -> dict[str, Any]:
    """The most the agent's departures from the baseline could have gained or lost, game by game: for each move, the
    Brier change if the result had gone the move's way vs against it. Averaged over ALL games (most have no move),
    this is the ceiling on what the agent's judgement can add per game at the observed move rate."""
    best, worst, realised = [], [], []
    for r in g:
        a, b = r["p"]["agent"], r["p"]["baseline_level"]
        realised.append(brier(a, r["y"]) - brier(b, r["y"]))
        if abs(a - b) < TOLERANCE:
            best.append(0.0)
            worst.append(0.0)
            continue
        d1, d0 = brier(a, 1) - brier(b, 1), brier(a, 0) - brier(b, 0)
        best.append(min(d1, d0))
        worst.append(max(d1, d0))
    n = len(g)
    return {"n": n, "moved": sum(1 for x in best if x != 0.0),
            "best_case_mean": float(np.mean(best)) if n else 0.0,
            "worst_case_mean": float(np.mean(worst)) if n else 0.0,
            "realised_mean": float(np.mean(realised)) if n else 0.0}


def moves_needed(p: float = 0.65) -> int:
    """Confidence moves needed before a one-sample test (5% two-sided, 80% power) could tell a system whose moves help
    in a share `p` of games from a coin flip (half help, half hurt)."""
    return math.ceil(((Z_ALPHA * 0.5 + Z_POWER * math.sqrt(p * (1 - p))) / (p - 0.5)) ** 2)


def backing_group(backing: str | None) -> str:
    """'backed' when code tagged the move with any evidence (verdict, objection, lesson), else 'unbacked'; moves
    stored before the tag existed (the five-specialist weeks) are 'untagged'."""
    if backing is None:
        return "untagged"
    return "unbacked" if backing in ("unbacked", "none", "") else "backed"


def moves(conn: duckdb.DuckDBPyConnection, season: int, weeks: list[int] | None = None) -> dict[str, Any]:
    """Every graded confidence move away from the market baseline, with the evidence code tagged it with
    (`game_analysis.move_backing`) and whether it helped: the agent's Brier on that game against the baseline level's.
    This is the comparison the deck promises ("backed vs unbacked moves"); the counts say how far it can go."""
    backing = {(r[0], r[1]): r[2] for r in conn.execute(
        "SELECT run_id, game_id, move_backing FROM game_analysis WHERE NOT is_synthetic").fetchall()}
    rows = []
    for r in load_predictions(conn, season, weeks):
        g = graded([r])
        if not g or abs(g[0]["p"]["agent"] - g[0]["p"]["baseline_level"]) < TOLERANCE:
            continue
        x = g[0]
        change = brier(x["p"]["agent"], x["y"]) - brier(x["p"]["baseline_level"], x["y"])
        tag = backing.get((r["run_id"], r["game_id"]))
        rows.append({"game_id": x["game_id"], "week": x["week"], "base": x["base_confidence"],
                     "confidence": x["confidence"], "flipped": x["flipped"], "won": bool(x["y"]),
                     "backing": tag, "group": backing_group(tag), "brier_change": change, "helped": change < 0})
    groups: dict[str, dict[str, Any]] = {}
    for name in ("backed", "unbacked", "untagged"):
        sel = [m for m in rows if m["group"] == name]
        helped = sum(m["helped"] for m in sel)
        low, high = wilson(helped, len(sel)) if sel else (0.0, 0.0)
        groups[name] = {"n": len(sel), "helped": helped, "hurt": len(sel) - helped,
                        "mean_brier_change": float(np.mean([m["brier_change"] for m in sel])) if sel else 0.0,
                        "low": low, "high": high}
    return {"rows": rows, "groups": groups, "needed_for_065": moves_needed(0.65)}


def power(g: list[dict]) -> dict[str, Any]:
    rows = []
    for a, b in (("agent", "baseline_level"), ("agent", "market"), ("exchange", "books"), ("model", "market")):
        p = paired(g, a, b)
        if p is None or p["n"] < 2:
            continue
        rows.append({"comparison": f"{a} - {b}", "n": p["n"], "sd": p["sd"],
                     "needed": {str(e): games_needed(p["sd"], e) for e in EFFECTS}})
    return {"rows": rows, "bound": move_bound(g)}


# ---------------------------------------------------------------- audit

def _hp(p: float | None, y: float) -> float | None:
    return None if p is None else (p - y) ** 2


def expected_grade(r: dict) -> dict[str, Any]:
    """Every stored grade field, recomputed from the score and the prediction (independent of prediction_grading)."""
    tie = r["home_score"] == r["away_score"]
    actual = "tie" if tie else ("home" if r["home_score"] > r["away_score"] else "away")
    y_home = 0.5 if tie else (1.0 if actual == "home" else 0.0)
    y_pick = y_home if r["pick_side"] == "home" else 1 - y_home
    correct = None if tie else actual == r["pick_side"]
    return {"actual": actual, "correct": correct, "market_correct": None if tie else actual == r["market_side"],
            "points": 0 if tie else (r["confidence"] if correct else -r["confidence"]),
            "brier_agent": (expected_hit_rate(r["confidence"]) - y_pick) ** 2,
            "brier_market": _hp(r["market_home_p"], y_home), "brier_book": _hp(r["book_home_p"], y_home),
            "brier_exchange": _hp(r["exchange_home_p"], y_home), "brier_model": _hp(r["model_home_p"], y_home)}


def _same(a: Any, b: Any) -> bool:
    if isinstance(a, float) or isinstance(b, float):
        return a is not None and b is not None and abs(a - b) <= 1e-9
    return a == b


def audit(conn: duckdb.DuckDBPyConnection, season: int, weeks: list[int] | None = None) -> dict[str, Any]:
    """Integrity checks on the stored predictions and grades. Every list should be empty except `uncovered_games`
    for a week still being played and `untraceable` when the decision log was not kept (scheduled runs)."""
    clause, params = "", [season]
    if weeks:
        clause = f" AND week IN ({', '.join('?' for _ in weeks)})"
        params += list(weeks)
    allp = _rows(conn, f"SELECT * FROM game_predictions WHERE NOT is_synthetic AND season = ?{clause}", params)
    late = [r["game_id"] for r in allp if r["kickoff"] is not None and r["created_at"] >= r["kickoff"]]
    per_game: dict[str, int] = {}
    for r in allp:
        if r["kickoff"] is None or r["created_at"] < r["kickoff"]:
            per_game[r["game_id"]] = per_game.get(r["game_id"], 0) + 1
    dupes = sorted(g for g, c in per_game.items() if c > 1)
    picked_weeks = sorted({r["week"] for r in allp})
    uncovered = []
    for w in picked_weeks:
        ids = [r[0] for r in conn.execute(
            "SELECT game_id FROM games WHERE season = ? AND week = ? AND NOT is_synthetic", [season, w]).fetchall()]
        uncovered += [i for i in ids if i not in per_game]
    # Stored grades against an independent recomputation.
    mismatched = []
    stored = {r["prediction_id"]: r for r in _rows(conn, "SELECT * FROM game_prediction_outcomes", [])}
    for r in load_predictions(conn, season, weeks):
        o = stored.get(r["prediction_id"])
        if o is None or r["status"] != "final":
            continue
        if (o["home_score"], o["away_score"]) != (r["home_score"], r["away_score"]):
            mismatched.append(f"{r['game_id']}: stored score {o['away_score']}-{o['home_score']} vs games "
                              f"{r['away_score']}-{r['home_score']}")
            continue
        bad = [f"{k}: stored {o[k]!r}, recomputed {v!r}" for k, v in expected_grade(r).items()
               if not _same(o[k], v)]
        if bad:
            mismatched.append(f"{r['game_id']}: " + "; ".join(bad))
    ungraded = [r["game_id"] for r in load_predictions(conn, season, weeks)
                if r["status"] == "final" and r["prediction_id"] not in stored]
    # Traceability: every cited call must be a successful predict_slate call of the prediction's OWN run whose result
    # names the game (a call that merely exists somewhere is not a trace).
    calls = {r[0]: r[1:] for r in conn.execute("SELECT call_id, run_id, tool, error, result FROM tool_calls").fetchall()}
    known_runs = {r[0] for r in conn.execute("SELECT run_id FROM agent_runs").fetchall()}
    untraceable = []
    for r in allp:
        ids = json.loads(r["trace_call_ids"]) if isinstance(r["trace_call_ids"], str) else (r["trace_call_ids"] or [])
        ok = bool(ids) and all(
            i in calls and calls[i][0] == r["run_id"] and calls[i][1] == "mcp__model__predict_slate"
            and not calls[i][2] and r["game_id"] in (calls[i][3] or "") for i in ids)
        if not ok:
            untraceable.append(r["game_id"])
    return {"n_predictions": len(allp), "late_predictions": late, "duplicate_pre_kickoff": dupes,
            "uncovered_games": uncovered, "grade_mismatches": mismatched, "ungraded_final": ungraded,
            "untraceable": untraceable, "runs_missing_from_log": sorted({r["run_id"] for r in allp} - known_runs)}


# ---------------------------------------------------------------- printing

def _f(x: float | None, nd: int = 4) -> str:
    return "  n/a" if x is None else f"{x:.{nd}f}"


def print_outcomes(o: dict[str, Any]) -> None:
    s = o["summary"]
    print(f"OUTCOMES  weeks {o['weeks']}: {s['n']} graded games (ties excluded)")
    print(f"  agent hit {s['hits']}/{s['n']} = {s['hit_rate']:.1%} (95% {s['low']:.1%} to {s['high']:.1%}); "
          f"market favourite hit {s['market_hits']}/{s['n']}; confidence implied {s['expected_hit_rate']:.1%}; "
          f"points {s['points']:+d}; flips {s['flips']}; moves away from the baseline {s['moves']}")
    for w in o["by_week"]:
        print(f"  week {w['week']:>2}: n={w['n']:>2} hit {w['hit_rate']:.0%} vs implied {w['expected_hit_rate']:.0%}"
              f"  points {w['points']:+d}  moves {w['moves']}  flips {w['flips']}")
    print("\n  Source           n   Brier    LogLoss")
    for r in o["sources"]:
        print(f"  {r['source']:<15}{r['n']:>3}  {_f(r['brier'])}  {_f(r['log_loss'])}")
    print("\n  Paired Brier difference (a - b; negative = a better), 95% bootstrap, sign test")
    for p in o["paired"]:
        print(f"  {p['a']:>14} - {p['b']:<15} n={p['n']:>2}  {p['mean']:+.4f} [{p['low']:+.4f}, {p['high']:+.4f}]"
              f"  a better {p['a_better']}, b better {p['b_better']}, same {p['ties']}  p={p['sign_p']:.3f}")
    print("\n  Calibration (agent level): n  hit   implied  95% interval     z")
    for c in o["calibration"]:
        flag = "" if c["inside"] else "  <- outside"
        print(f"  level {c['level']:>2}: {c['n']:>3}  {c['hit_rate']:>4.0%}  {c['expected']:>6.1%}   "
              f"{c['low']:.0%} to {c['high']:.0%}  {c['z']:+.2f}{flag}")


def print_power(p: dict[str, Any]) -> None:
    print("POWER  games needed to detect a Brier edge (5% two-sided, 80% power), from the observed per-game sd")
    head = "  ".join(f"{e:>7}" for e in EFFECTS)
    print(f"  {'comparison':<26} {'n':>3}  {'sd':>7}  {head}")
    for r in p["rows"]:
        cells = "  ".join(f"{(r['needed'][str(e)] or 0):>7,}" for e in EFFECTS)
        print(f"  {r['comparison']:<26} {r['n']:>3}  {r['sd']:.4f}  {cells}")
    b = p["bound"]
    print(f"\n  Agent's moves vs the baseline level: {b['moved']} of {b['n']} games moved.")
    print(f"  Per-game Brier change, averaged over all games: best case {b['best_case_mean']:+.4f}, "
          f"worst case {b['worst_case_mean']:+.4f}, realised {b['realised_mean']:+.4f}")


def print_moves(m: dict[str, Any]) -> None:
    print(f"MOVES  {len(m['rows'])} graded confidence moves away from the market baseline")
    for r in m["rows"]:
        print(f"  week {r['week']:>2} {r['game_id']:<16} {r['base']:>2} -> {r['confidence']:>2}"
              f"{' (flip)' if r['flipped'] else '':<7} pick {'won ' if r['won'] else 'lost'}  backing {r['backing']!s:<24}"
              f" Brier {r['brier_change']:+.4f} ({'helped' if r['helped'] else 'hurt'})")
    for name, g in m["groups"].items():
        if g["n"]:
            print(f"  {name:<9} n={g['n']:>2}  helped {g['helped']}, hurt {g['hurt']}  (share helped 95% {g['low']:.0%}"
                  f" to {g['high']:.0%})  mean Brier change {g['mean_brier_change']:+.4f}")
    print(f"  To tell moves that help in 65% of games from a coin flip: about {m['needed_for_065']} moves"
          " (5% two-sided, 80% power).")


def print_audit(a: dict[str, Any]) -> None:
    print(f"AUDIT  {a['n_predictions']} stored predictions")
    for key in ("late_predictions", "duplicate_pre_kickoff", "uncovered_games", "grade_mismatches",
                "ungraded_final", "untraceable", "runs_missing_from_log"):
        vals = a[key]
        shown = ", ".join(map(str, vals[:6])) + (" ..." if len(vals) > 6 else "")
        print(f"  {key:<24} {len(vals):>3}  {shown}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("what", nargs="?", default="all", choices=["outcomes", "power", "moves", "audit", "all"])
    ap.add_argument("--db", default="var/nfl.duckdb")
    ap.add_argument("--season", type=int, default=2026)
    ap.add_argument("--weeks", type=int, nargs="+", default=None)
    ap.add_argument("--json", action="store_true")
    args = ap.parse_args()
    conn = connect(args.db, read_only=True)
    try:
        g = graded(load_predictions(conn, args.season, args.weeks))
        result: dict[str, Any] = {}
        if args.what in ("outcomes", "all"):
            result["outcomes"] = outcomes(g)
        if args.what in ("power", "all"):
            result["power"] = power(g)
        if args.what in ("moves", "all"):
            result["moves"] = moves(conn, args.season, args.weeks)
        if args.what in ("audit", "all"):
            result["audit"] = audit(conn, args.season, args.weeks)
    finally:
        conn.close()
    if args.json:
        print(json.dumps(result, indent=2, default=str))
        return
    for key, fn in (("outcomes", print_outcomes), ("power", print_power), ("moves", print_moves),
                    ("audit", print_audit)):
        if key in result:
            fn(result[key])
            print()


if __name__ == "__main__":
    main()
