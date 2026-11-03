"""Prediction memory: how last weeks' graded picks did, and what to change next week.

  track_record(conn)    hit rate, points and calibration per confidence level and per week; the agent
                        against the market baseline on the same games; picks against the market; raised
                        and lowered confidence; and which source (books, exchanges, model) was closer.
                        Uses the latest pre-kickoff prediction of every graded game, so a re-run never
                        double-counts.
  past_picks(conn, ...) the graded picks themselves with the reasoning written at the time, so the agent
                        can read why it was wrong before it picks again.
  refresh_lessons(conn) turns clear, sizeable gaps in the record into short lessons. They are active at
                        once (the agents recall them next week) and withdrawn when the evidence fades.
                        A person can veto one for good (`python -m model.memory reject <id>`).
  recall_lessons(...)   active lessons, ranked by keyword overlap with the query.

Every statement carries its sample size; below the minimum for a group nothing is claimed.

Run:  python -m model.memory report | refresh | list | reject <id> | add "<text>"   [--db var/nfl.duckdb]
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import duckdb

from contracts.confidence import LEVELS, expected_hit_rate
from data.db import connect, init_schema

MIN_N = 8  # graded games in a group before a lesson may be written about it
MIN_FLIPPED = 5  # picks against the market (rare, so a lower bar)
MIN_PAIRED = 15  # games with both a book and an exchange probability, to compare the two
CALIBRATION_GAP = 0.12  # hit rate vs what the confidence implied that is worth a lesson
FLIP_GAP = 0.20  # (agent hits - market hits) / flipped picks that is worth a lesson
SOURCE_GAP = 0.005  # Brier difference that is worth a lesson
# Lessons a person vetoed, one id per line, committed to the repo so the scheduled runs honour them too
# (the database they run on is rebuilt each time). `reject` appends here.
VETO_FILE = Path("lessons_vetoed.txt")
BANDS = {"low (1-3)": (1, 3), "mid (4-6)": (4, 6), "high (7-10)": (7, 10)}

_LATEST_GRADED = """
    SELECT p.*, o.actual, o.correct, o.market_correct, o.points, o.home_score, o.away_score,
           o.brier_agent, o.brier_market, o.brier_book, o.brier_exchange, o.brier_model,
           g.home_team, g.away_team
    FROM game_predictions p JOIN game_prediction_outcomes o USING (prediction_id)
         JOIN games g USING (game_id)
    WHERE o.correct IS NOT NULL AND NOT p.is_synthetic
    QUALIFY row_number() OVER (PARTITION BY p.game_id ORDER BY p.created_at DESC) = 1
"""


def _rows(conn: duckdb.DuckDBPyConnection, sql: str, params: list | None = None) -> list[dict]:
    cur = conn.execute(sql, params or [])
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def _mean(rows: list[dict], key: str) -> float | None:
    vals = [r[key] for r in rows if r[key] is not None]
    return sum(vals) / len(vals) if vals else None


def _group(rows: list[dict]) -> dict[str, Any]:
    n = len(rows)
    hits = sum(1 for r in rows if r["correct"])
    return {
        "n": n, "hits": hits, "hit_rate": hits / n if n else None,
        "mean_expected": (sum(expected_hit_rate(r["confidence"]) for r in rows) / n) if n else None,
        "brier": _mean(rows, "brier_agent"), "points": sum(r["points"] for r in rows),
    }


def _market_group(rows: list[dict]) -> dict[str, Any]:
    """The market baseline's own picks on the same games."""
    n = len(rows)
    hits = sum(1 for r in rows if r["market_correct"])
    fav = [max(r["market_home_p"], 1 - r["market_home_p"]) for r in rows]
    return {"n": n, "hits": hits, "hit_rate": hits / n if n else None,
            "mean_expected": sum(fav) / n if n else None, "brier": _mean(rows, "brier_market"),
            "points": 0}


def track_record(conn: duckdb.DuckDBPyConnection) -> dict[str, Any]:
    """Calibration summary of graded predictions (ties are excluded)."""
    rows = _rows(conn, _LATEST_GRADED)
    out: dict[str, Any] = {
        "n_graded": len(rows), "overall": _group(rows), "market": _market_group(rows),
        "by_level": [], "by_band": [], "by_week": [], "flipped": {}, "raised": None, "lowered": None,
        "sources": {}, "disagreement": {},
    }
    for level in range(1, LEVELS + 1):
        g = _group([r for r in rows if r["confidence"] == level])
        if g["n"]:
            out["by_level"].append({"level": level, **g, "expected": expected_hit_rate(level)})
    for name, (lo, hi) in BANDS.items():
        sel = [r for r in rows if lo <= r["confidence"] <= hi]
        if sel:
            g = _group(sel)
            out["by_band"].append({"band": name, **g, "expected": g["mean_expected"]})
    for season, week in sorted({(r["season"], r["week"]) for r in rows}):
        sel = [r for r in rows if (r["season"], r["week"]) == (season, week)]
        out["by_week"].append({"season": season, "week": week, **_group(sel),
                               "market_hit_rate": _market_group(sel)["hit_rate"]})
    flipped = [r for r in rows if r["pick_side"] != r["market_side"]]
    out["flipped"] = {"n": len(flipped), "agent_hits": sum(1 for r in flipped if r["correct"]),
                      "market_hits": sum(1 for r in flipped if r["market_correct"])}
    same = [r for r in rows if r["pick_side"] == r["market_side"]]
    raised = [r for r in same if r["confidence"] > r["base_confidence"]]
    lowered = [r for r in same if r["confidence"] < r["base_confidence"]]
    out["raised"] = _group(raised) if raised else None
    out["lowered"] = _group(lowered) if lowered else None
    paired = [r for r in rows if r["brier_book"] is not None and r["brier_exchange"] is not None]
    out["sources"] = {
        "paired_games": len(paired), "brier_book": _mean(paired, "brier_book"),
        "brier_exchange": _mean(paired, "brier_exchange"), "brier_model": _mean(paired, "brier_model"),
        "brier_market": _mean(paired, "brier_market"), "brier_agent": _mean(paired, "brier_agent"),
    }
    split = [r for r in paired if "exchange_disagrees" in (r["flags"] or "")]
    out["disagreement"] = {"n": len(split), "brier_book": _mean(split, "brier_book"),
                           "brier_exchange": _mean(split, "brier_exchange")}
    return out


def _json_list(text: str | None) -> list[str]:
    try:
        data = json.loads(text) if text else []
    except ValueError:
        return []
    return [str(x) for x in data] if isinstance(data, list) else []


def past_picks(
    conn: duckdb.DuckDBPyConnection, only_misses: bool = False, season: int | None = None,
    week: int | None = None, limit: int = 20,
) -> list[dict]:
    """Graded picks, newest week first (the most confident misses first within a week)."""
    rows = _rows(conn, _LATEST_GRADED)
    if season is not None:
        rows = [r for r in rows if r["season"] == season]
    if week is not None:
        rows = [r for r in rows if r["week"] == week]
    if only_misses:
        rows = [r for r in rows if not r["correct"]]
    rows.sort(key=lambda r: (-r["season"], -r["week"], r["points"], r["game_id"]))
    out = []
    for r in rows[:limit]:
        out.append({
            "game_id": r["game_id"], "season": r["season"], "week": r["week"],
            "matchup": f"{r['away_team']} @ {r['home_team']}", "pick_team": r["pick_team"],
            "confidence": r["confidence"],
            "market_team": r["home_team"] if r["market_side"] == "home" else r["away_team"],
            "base_confidence": r["base_confidence"], "reasoning": r["reasoning"],
            "factors": _json_list(r["factors"]),
            "winner": r["home_team"] if r["actual"] == "home" else r["away_team"],
            "score": f"{r['away_score']}-{r['home_score']}", "correct": r["correct"],
            "points": r["points"],
        })
    return out


def _pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x:.0%}"


def format_report(rec: dict[str, Any]) -> str:
    o, m = rec["overall"], rec["market"]
    if not rec["n_graded"]:
        return "No graded picks yet: memory is empty until games with picks are final."
    lines = [
        (f"{rec['n_graded']} graded games. Agent: hit {_pct(o['hit_rate'])}, {o['points']:+d} points, "
        f"Brier {o['brier']:.3f}. Market baseline on the same games: hit {_pct(m['hit_rate'])}, "
        f"Brier {m['brier']:.3f}."), "", "By week (agent vs market baseline):"]
    for w in rec["by_week"]:
        lines.append(f"  {w['season']} wk {w['week']:<2} n={w['n']:<3} hit {_pct(w['hit_rate']):>4} "
                     f"(market {_pct(w['market_hit_rate'])})  {w['points']:+d} pts")
    lines += ["", "By confidence level:"]
    for r in rec["by_level"]:
        lines.append(f"  {r['level']:>2}  n={r['n']:<3} hit {_pct(r['hit_rate']):>4}  "
                     f"expected {_pct(r['expected']):>4}  {r['points']:+d} pts")
    lines += ["", "By band:"]
    for r in rec["by_band"]:
        lines.append(f"  {r['band']:<12} n={r['n']:<3} hit {_pct(r['hit_rate']):>4}  "
                     f"expected {_pct(r['expected']):>4}")
    f = rec["flipped"]
    lines += ["", (f"Picked against the market on {f['n']} games: agent right {f['agent_hits']}, "
              f"market right {f['market_hits']}")]
    for name in ("raised", "lowered"):
        g = rec[name]
        if g:
            lines.append(f"Confidence {name} vs baseline: n={g['n']} hit {_pct(g['hit_rate'])} "
                         f"(expected {_pct(g['mean_expected'])})")
    s = rec["sources"]
    if s["paired_games"]:
        lines += ["", (f"Brier on {s['paired_games']} games with books and exchanges (lower is better): "
                  f"books {s['brier_book']:.4f}, exchanges {s['brier_exchange']:.4f}, "
                  f"market baseline {s['brier_market']:.4f}")]
    return "\n".join(lines)


# ---------------------------------------------------------------- lessons


def derive_lessons(rec: dict[str, Any]) -> dict[str, tuple[str, str]]:
    """key -> (lesson text, evidence description) for every gap big enough to say something about."""
    found: dict[str, tuple[str, str]] = {}
    for b in rec["by_band"]:
        if b["n"] >= MIN_N and abs(b["hit_rate"] - b["expected"]) >= CALIBRATION_GAP:
            over = b["hit_rate"] < b["expected"]
            found[f"band:{b['band']}"] = (
                (f"Confidence {b['band']} was {'overconfident' if over else 'underconfident'}: picks hit "
                f"{b['hit_rate']:.0%} against {b['expected']:.0%} implied (n={b['n']}). "
                f"{'Lower' if over else 'Raise'} the confidence you give games like these."),
                f"track_record by_band {b['band']}")
    f = rec["flipped"]
    if f["n"] >= MIN_FLIPPED:
        diff = (f["agent_hits"] - f["market_hits"]) / f["n"]
        if diff <= -FLIP_GAP:
            found["flips"] = (
                (f"Picking against the market hurt: on {f['n']} games the agent was right {f['agent_hits']} "
                f"times and the market baseline {f['market_hits']}. Pick the market's side unless a "
                "document states something decisive."), "track_record flipped")
        elif diff >= FLIP_GAP:
            found["flips"] = (
                (f"Picking against the market paid: on {f['n']} games the agent was right {f['agent_hits']} "
                f"times and the market baseline {f['market_hits']}."), "track_record flipped")
    for name, word in (("raised", "above"), ("lowered", "below")):
        g = rec[name]
        if g and g["n"] >= MIN_N and abs(g["hit_rate"] - g["mean_expected"]) >= CALIBRATION_GAP:
            good = (g["hit_rate"] >= g["mean_expected"]) == (name == "raised")
            found[name] = (
                (f"Confidence set {word} the market baseline was {'right' if good else 'wrong'}: those "
                f"picks hit {g['hit_rate']:.0%} against {g['mean_expected']:.0%} implied (n={g['n']}). "
                f"{'Keep doing it.' if good else 'Stay closer to the baseline.'}"), f"track_record {name}")
    s = rec["sources"]
    if s["paired_games"] >= MIN_PAIRED and abs(s["brier_book"] - s["brier_exchange"]) >= SOURCE_GAP:
        ex_better = s["brier_exchange"] < s["brier_book"]
        better, worse = ("exchanges", "sportsbooks") if ex_better else ("sportsbooks", "exchanges")
        found["sources"] = (
            (f"{better.capitalize()} were closer than {worse} on {s['paired_games']} games (Brier "
            f"{s['brier_exchange']:.4f} exchanges vs {s['brier_book']:.4f} books): give {better} more weight."),
            "track_record sources")
    d = rec["disagreement"]
    if d["n"] >= MIN_N and abs(d["brier_book"] - d["brier_exchange"]) >= 2 * SOURCE_GAP:
        better = "the exchanges" if d["brier_exchange"] < d["brier_book"] else "the sportsbooks"
        found["disagreement"] = (
            (f"When exchanges and sportsbooks disagreed by 5+ points, {better} were closer "
            f"(n={d['n']}; Brier {d['brier_exchange']:.4f} exchanges vs {d['brier_book']:.4f} books)."),
            "track_record disagreement")
    return found


def vetoed_ids(path: Path = VETO_FILE) -> set[str]:
    if not path.exists():
        return set()
    lines = (ln.strip() for ln in path.read_text(encoding="utf-8").splitlines())
    return {ln for ln in lines if ln and not ln.startswith("#")}


def refresh_lessons(conn: duckdb.DuckDBPyConnection, veto_path: Path = VETO_FILE) -> list[str]:
    """Write the lessons the record supports and withdraw those it no longer does. A lesson a person
    rejected (in the database or the veto file) stays rejected. Returns the ids of the active lessons."""
    now = datetime.now(UTC).replace(tzinfo=None)
    vetoed = vetoed_ids(veto_path)
    active = []
    for key, (text, evidence) in derive_lessons(track_record(conn)).items():
        lesson_id = f"auto:{key}"
        row = conn.execute("SELECT status FROM lessons WHERE lesson_id = ?", [lesson_id]).fetchone()
        if lesson_id in vetoed:
            if row is None:
                conn.execute(
                    "INSERT INTO lessons (lesson_id, text, source, evidence_query, status, created_at)"
                    " VALUES (?, ?, 'eval_job', ?, 'rejected', ?)", [lesson_id, text, evidence, now])
            else:
                conn.execute("UPDATE lessons SET status = 'rejected' WHERE lesson_id = ?", [lesson_id])
            continue
        if row is None:
            conn.execute(
                "INSERT INTO lessons (lesson_id, text, source, evidence_query, status, created_at,"
                " confirmed_at) VALUES (?, ?, 'eval_job', ?, 'confirmed', ?, ?)",
                [lesson_id, text, evidence, now, now])
        elif row[0] == "rejected":
            continue
        else:
            conn.execute("UPDATE lessons SET text = ?, evidence_query = ?, status = 'confirmed',"
                         " confirmed_at = COALESCE(confirmed_at, ?) WHERE lesson_id = ?",
                         [text, evidence, now, lesson_id])
        active.append(lesson_id)
    for (lesson_id,) in conn.execute(
            "SELECT lesson_id FROM lessons WHERE source = 'eval_job' AND status = 'confirmed'").fetchall():
        if lesson_id not in active:  # the evidence faded
            conn.execute("UPDATE lessons SET status = 'pending' WHERE lesson_id = ?", [lesson_id])
    return active


def reject_lesson(
    conn: duckdb.DuckDBPyConnection, lesson_id: str, veto_path: Path | None = VETO_FILE
) -> bool:
    """Veto a lesson for good: rejected in the database and, with `veto_path`, recorded in the veto file
    (commit it so the scheduled runs honour it)."""
    found = conn.execute("SELECT 1 FROM lessons WHERE lesson_id = ?", [lesson_id]).fetchone()
    if found:
        conn.execute("UPDATE lessons SET status = 'rejected' WHERE lesson_id = ?", [lesson_id])
        if veto_path is not None and lesson_id not in vetoed_ids(veto_path):
            with veto_path.open("a", encoding="utf-8") as f:
                f.write(lesson_id + "\n")
    return bool(found)


def add_lesson(conn: duckdb.DuckDBPyConnection, text: str) -> str:
    """A human-written lesson, active straight away."""
    now = datetime.now(UTC).replace(tzinfo=None)
    lesson_id = "human:" + hashlib.sha1(text.encode()).hexdigest()[:8]
    conn.execute(
        "INSERT INTO lessons (lesson_id, text, source, status, created_at, confirmed_at)"
        " VALUES (?, ?, 'human', 'confirmed', ?, ?) ON CONFLICT DO NOTHING", [lesson_id, text, now, now])
    return lesson_id


def recall_lessons(conn: duckdb.DuckDBPyConnection, query: str = "", limit: int = 5) -> list[dict]:
    """Active lessons, best keyword match first (newest first when there is no query)."""
    found = _rows(conn, "SELECT lesson_id, text, source, evidence_query, confirmed_at FROM lessons"
                        " WHERE status = 'confirmed' AND NOT is_synthetic ORDER BY confirmed_at DESC")
    words = set(re.findall(r"[a-z0-9]+", query.lower()))
    if words:
        def score(r: dict) -> int:
            return len(words & set(re.findall(r"[a-z0-9]+", r["text"].lower())))

        found.sort(key=score, reverse=True)  # stable: ties stay newest first
    return found[:limit]


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("action", choices=["report", "refresh", "list", "reject", "add"])
    ap.add_argument("arg", nargs="?", help="lesson id (reject) or text (add)")
    ap.add_argument("--db", default=None)
    args = ap.parse_args()
    conn = connect(args.db)
    try:
        init_schema(conn)
        if args.action == "report":
            print(format_report(track_record(conn)))
        elif args.action == "refresh":
            ids = refresh_lessons(conn)
            print(f"{len(ids)} active lessons" + "".join(f"\n  {i}" for i in ids))
        elif args.action == "list":
            for r in _rows(conn, "SELECT lesson_id, status, text FROM lessons ORDER BY created_at"):
                print(f"[{r['status']}] {r['lesson_id']}: {r['text']}")
        elif args.action == "add":
            print("added", add_lesson(conn, args.arg or ""))
        elif not args.arg or not reject_lesson(conn, args.arg):
            raise SystemExit(f"no such lesson: {args.arg}")
        else:
            print(f"rejected {args.arg} (recorded in {VETO_FILE}: commit it for the scheduled runs)")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
