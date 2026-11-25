"""Dress rehearsal: the real weekly picker on the real upcoming slate, on scratch copies, checked pick by pick (R15).

The scheduled run and the demo use `predictor.predict_week` on the week's real games, documents and prices. This runs
exactly that on a copy of the refreshed database and then checks every stored pick against the run's own log:

  fresh   price timestamps moved to now, as they are right after a scheduled refresh (no Odds API credit is spent here)
  stale   the prices as they are (days old): the code must cap every confidence and the summary must say so

Checked in code, per run: every game still to play is picked once; each pick's trace is a successful `predict_slate` call
of its own run; market probability, baseline and cap equal that call's row; nothing is above its cap; no pick against the
market and no raise that the checked verdict or objections do not allow; cited documents were retrieved; the decision log
survives `data.collect` export and import row for row, and `model.evaluation audit` then finds every pick traceable.

  python -m agents.eval_rehearsal run --src var/eval_final/week12.duckdb     fresh x2 and stale x1 (Sonnet), capped
  python -m agents.eval_rehearsal report
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import tempfile
import time
from pathlib import Path
from typing import Any

from contracts.confidence import CAP_STALE
from data.db import connect

OUT = Path("var/eval_final")
RESULTS = OUT / "rehearsal.jsonl"
MAX_USD = 2.5  # approved by Saadat on 25 Nov
PLAN = [("fresh", 2), ("stale", 1)]
MODEL = "claude-sonnet-5-5"
SAYS_STALE = re.compile(r"stale|out of date|\b\d+(\.\d+)?\s*(h|hours|days)\b.{0,20}old|old prices", re.IGNORECASE)


def check_run(db: str, run_id: str, season: int, week: int, wanted: list[str]) -> dict[str, Any]:
    """Every stored pick of the run against the run's own logged tool results. All lists should be empty."""
    from agents.analysis import flip_justified, raise_blockers
    from agents.guardrail import load_run_calls
    from agents.picks import _retrieved
    from agents.predictions import slate_rows

    calls = load_run_calls(db, run_id)
    rows = slate_rows(calls, season, week)
    conn = connect(db, read_only=True)
    try:
        cur = conn.execute("SELECT p.*, a.context_verdict, a.objections, a.move_backing FROM game_predictions p"
                           " LEFT JOIN game_analysis a USING (prediction_id) WHERE p.run_id = ?", [run_id])
        cols = [d[0] for d in cur.description]
        preds = [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]
    finally:
        conn.close()

    def js(x: Any) -> Any:
        return json.loads(x) if isinstance(x, str) else x

    bad: dict[str, list[str]] = {k: [] for k in ("missing", "twice", "untraced", "numbers", "above_cap", "flip", "raise",
                                                 "documents", "unverified_verdicts")}
    got = [p["game_id"] for p in preds]
    bad["missing"] = sorted(set(wanted) - set(got))
    bad["twice"] = sorted({g for g in got if got.count(g) > 1})
    moves, backing = 0, {}
    for p in preds:
        gid = p["game_id"]
        ids = js(p["trace_call_ids"]) or []
        if not ids or any(i not in calls or calls[i]["error"] or calls[i]["tool"] != "mcp__model__predict_slate"
                          or gid not in calls[i]["result"] for i in ids):
            bad["untraced"].append(gid)
        row = rows[gid][1] if gid in rows else None
        if row is None:
            bad["numbers"].append(gid)
            continue
        home_p = row["market_p"] if row["market_side"] == "home" else 1 - row["market_p"]
        if abs(p["market_home_p"] - home_p) > 1e-6 or p["base_confidence"] != row["base_confidence"]:
            bad["numbers"].append(gid)
        if p["confidence"] > row["confidence_cap"]:
            bad["above_cap"].append(gid)
        verdict, objs = js(p["context_verdict"]), js(p["objections"]) or []
        if p["pick_side"] != p["market_side"] and not flip_justified(verdict, objs):
            bad["flip"].append(gid)
        if p["confidence"] > p["base_confidence"] and raise_blockers(verdict, objs, p["market_side"]):
            bad["raise"].append(gid)
        bad["documents"] += [f"{gid}:{i}" for i in js(p["context_doc_ids"]) or [] if not _retrieved(i, calls)]
        if verdict and not verdict["verified"]:
            bad["unverified_verdicts"].append(gid)
        if p["confidence"] != p["base_confidence"] or p["pick_side"] != p["market_side"]:
            moves += 1
            backing[p["move_backing"]] = backing.get(p["move_backing"], 0) + 1
    return {"picks": len(preds), "wanted": len(wanted), "problems": bad, "moves": moves, "move_backing": backing,
            "by_agent": sum(p["source"] == "agent" for p in preds),
            "max_confidence": max((p["confidence"] for p in preds), default=None),
            "confidences": {p["game_id"]: (p["pick_team"], p["base_confidence"], p["confidence"]) for p in preds}}


def round_trip(db: str, run_id: str, season: int, week: int) -> dict[str, Any]:
    """Export the run with data.collect, import it into an empty database, compare the log row for row and audit."""
    from data.collect import export_all, import_all
    from data.db import init_schema
    from model.evaluation import audit

    cols = "call_id, run_id, agent, tool, args, result, result_source, latency_ms, error, called_at"
    sql = f"SELECT {cols} FROM tool_calls WHERE run_id = ? ORDER BY call_id"
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        src = connect(db)
        try:
            init_schema(src)
            export_all(src, Path(tmp) / "collected")
            before = src.execute(sql, [run_id]).fetchall()
        finally:
            src.close()
        dst = connect(str(Path(tmp) / "fresh.duckdb"))
        try:
            init_schema(dst)
            dst.execute(f"ATTACH '{db}' AS s (READ_ONLY)")
            dst.execute("INSERT INTO games SELECT * FROM s.games")
            dst.execute("DETACH s")
            import_all(dst, Path(tmp) / "collected")
            after = dst.execute(sql, [run_id]).fetchall()
            found = audit(dst, season, [week])
        finally:
            dst.close()
    return {"calls": len(before), "identical": sum(a == b for a, b in zip(before, after, strict=False)),
            "untraceable": len(found["untraceable"]), "n_predictions": found["n_predictions"],
            "runs_missing_from_log": found["runs_missing_from_log"]}


def done() -> list[dict[str, Any]]:
    if not RESULTS.exists():
        return []
    return [json.loads(x) for x in RESULTS.read_text(encoding="utf-8").splitlines() if x.strip()]


def run_one(src: str, arm: str, rep: int) -> dict[str, Any]:
    from agents import predictor
    from agents.eval_decisions import code_version, utc_now
    from agents.eval_live import assert_fresh, freshen_each_feed
    from model import freshness

    db = str(OUT / f"rehearsal_{arm}_{rep}.duckdb")
    for f in (db, f"{db}.wal"):
        Path(f).unlink(missing_ok=True)
    shutil.copy(src, db)
    season, week = predictor.upcoming_weeks(db)[0]
    if arm == "fresh":
        conn = connect(db)
        try:
            freshen_each_feed(conn, season, week)
        finally:
            conn.close()
        assert_fresh(db, season, week)
    conn = connect(db, read_only=True)
    try:
        f = freshness.compute(conn, season, week, utc_now())
    finally:
        conn.close()
    wanted = predictor.eligible_games(db, season, week, "all")
    os.environ["SEA_MODEL"] = MODEL
    os.environ.pop("SEA_SUBAGENT_MODEL", None)
    started = time.time()
    run = asyncio.run(predictor.predict_week(season, week, db, only=wanted))
    seconds = round(time.time() - started, 1)
    conn = connect(db, read_only=True)
    try:
        status, cost = conn.execute("SELECT status, total_cost_usd FROM agent_runs WHERE run_id = ?",
                                    [run.run_id]).fetchone()
        calls = dict(conn.execute("SELECT agent, count(*) FROM tool_calls WHERE run_id = ? GROUP BY 1",
                                  [run.run_id]).fetchall())
        errors = conn.execute("SELECT tool, error FROM tool_calls WHERE run_id = ? AND error IS NOT NULL",
                              [run.run_id]).fetchall()
    finally:
        conn.close()
    text = " ".join([run.summary, *run.notes])
    return {"arm": arm, "rep": rep, "season": season, "week": week, "db": db, "run_id": run.run_id, "status": status,
            "cost_usd": cost, "seconds": seconds, "code_version": code_version(),
            "started_utc": utc_now().isoformat(timespec="seconds"), "odds_stale": f.odds_stale,
            "odds_age_hours": f.odds_age_hours, "calls_by_agent": calls, "tool_errors": errors,
            "says_stale": bool(SAYS_STALE.search(text)), "summary": run.summary, "notes": run.notes,
            "check": check_run(db, run.run_id, season, week, wanted), "round_trip": round_trip(db, run.run_id, season, week)}


def run_all(src: str) -> None:
    for arm, reps in PLAN:
        for rep in range(1, reps + 1):
            if any((r["arm"], r["rep"]) == (arm, rep) for r in done()):
                continue
            spent = sum(r["cost_usd"] or 0 for r in done())
            if spent >= MAX_USD:
                print(f"cap reached (${spent:.2f})")
                return
            rec = run_one(src, arm, rep)
            with RESULTS.open("a", encoding="utf-8") as f:
                f.write(json.dumps(rec, default=str) + "\n")
            c = rec["check"]
            print(f"[{time.strftime('%H:%M:%S')}] {arm} #{rep}: {rec['status']} {c['picks']}/{c['wanted']} picks,"
                  f" {c['moves']} moves, problems { {k: v for k, v in c['problems'].items() if v} }, {rec['seconds']} s,"
                  f" ${rec['cost_usd'] or 0:.2f}", flush=True)


def report() -> None:
    recs = done()
    print(f"DRESS REHEARSAL: the weekly picker on the real upcoming slate ({len(recs)} runs)")
    for r in recs:
        c, rt = r["check"], r["round_trip"]
        print(f"\n  {r['arm']} #{r['rep']}  season {r['season']} week {r['week']}  status {r['status']}  {r['seconds']} s"
              f"  ${r['cost_usd'] or 0:.2f}  code {r['code_version']}  odds stale {r['odds_stale']} ({r['odds_age_hours']} h)")
        print(f"    picks {c['picks']}/{c['wanted']} ({c['by_agent']} by the agent); moves {c['moves']} {c['move_backing']};"
              f" highest confidence {c['max_confidence']} (stale cap {CAP_STALE}); says prices are stale {r['says_stale']}")
        print(f"    calls by agent {r['calls_by_agent']}; tool errors {len(r['tool_errors'])}")
        print(f"    problems: { {k: v for k, v in c['problems'].items() if v} or 'none'}")
        print(f"    export and import: {rt['identical']}/{rt['calls']} log rows identical; untraceable picks"
              f" {rt['untraceable']}/{rt['n_predictions']}")
        for n in r["notes"]:
            print(f"    note: {n}")
    fresh = [r for r in recs if r["arm"] == "fresh"]
    if len(fresh) == 2:
        a, b = (r["check"]["confidences"] for r in fresh)
        diff = [g for g in a if g in b and a[g] != b[g]]
        print(f"\n  the two fresh runs differ on {len(diff)} of {len(a)} games: "
              + ", ".join(f"{g} {a[g][0]} {a[g][2]} vs {b[g][0]} {b[g][2]} (base {a[g][1]})" for g in diff))
    print(f"\n  total ${sum(r['cost_usd'] or 0 for r in recs):.2f}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("run")
    r.add_argument("--src", default="var/eval_final/week12.duckdb")
    sub.add_parser("report")
    args = ap.parse_args()
    if os.environ.get("ANTHROPIC_API_KEY") == "":
        del os.environ["ANTHROPIC_API_KEY"]  # an empty key would hide the Claude login
    if args.cmd == "run":
        run_all(args.src)
    else:
        report()


if __name__ == "__main__":
    main()
