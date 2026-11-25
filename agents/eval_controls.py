"""Control audit: for every rule the project says about itself, what enforces it, and would a test notice if it broke?

The course's audit method (Class 11, "described vs established"): a sentence in a README or a prompt only DESCRIBES a
rule; a line of code that blocks ESTABLISHES it. This module lists the project's own claims and, for each, either

  * the exact line of code that enforces it. `run` copies the repository to a temporary folder, breaks that one line
    (a "mutant") and runs the test suite: if no test fails, the rule is enforced today but nothing protects it from
    being broken tomorrow. The team's tests run first; the evaluation's own tests (tests/test_eval*.py) run only on the
    mutants the team's tests missed, so the two are counted apart; or
  * a note that nothing in the code enforces it (DESCRIBED): the rule lives in a prompt, or nowhere.

A mutant is one deliberate break, not proof that every way of breaking the rule would be caught. No model is called and
nothing in the real repository is changed.

  python -m agents.eval_controls list
  python -m agents.eval_controls run [--only KEY ...] [--workers 5]      about 20 minutes; resumable
  python -m agents.eval_controls report
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import tempfile
import time
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
RESULTS = Path("docs/eval_runs/controls.json")
THIS_TEST = "tests/test_eval_controls.py"  # checks this list against the real files, so it must not judge a mutant
THRESHOLD = 0.80  # share of the enforced rules whose break the whole suite must notice; set before the first run
GROUPS = ("picks", "value", "agents", "tools", "cycle", "grading", "app")


@dataclass(frozen=True)
class Control:
    key: str
    group: str
    claim: str  # the rule, in the project's own terms
    said_in: str  # where the project says it
    file: str
    old: str  # the enforcing code, found exactly once in the file
    new: str  # the break


@dataclass(frozen=True)
class Described:
    key: str
    claim: str
    said_in: str
    why: str  # what would have to exist for it to be enforced


PRED, ANA, PICKS, GUARD = "agents/predictions.py", "agents/analysis.py", "agents/picks.py", "agents/guardrail.py"
ORCH, PICKER, SLATE = "agents/orchestrator.py", "agents/predictor.py", "mcp_servers/model.py"

CONTROLS = [
    # --- the weekly picker's answer
    Control("cap", "picks", "Confidence never goes above the cap the evidence allows", "README, predictor prompt", PRED,
            "            if conf > cap:\n", "            if conf > 99:\n"),
    Control("flip_needs_backing", "picks", "No pick against the market without a verified verdict or an accepted, "
            "grounded, high-severity objection", "README", PRED,
            "if side != market_side and not flip_justified(verdict, objs):", "if side is None:"),
    Control("raise_blocked", "picks", "No confidence above the baseline when a verified verdict reports a major impact "
            "on the favourite or a grounded high objection exists", "README", PRED,
            "(blockers := raise_blockers(verdict, objs, market_side))", "(blockers := [])"),
    Control("factors_required", "picks", "A departure from the baseline must state its factors", "README", PRED,
            "if (side != market_side or conf != base) and not factors:", "if conf < 0:"),
    Control("every_game_picked", "picks", "A game the agent skips still gets the baseline pick", "README", PRED,
            '        base, cap, market_side = row["base_confidence"]',
            '        if d is None:\n            continue\n        base, cap, market_side = row["base_confidence"]'),
    Control("numbers_copied", "picks", "Every number in a stored pick is copied from the tool result", "README", PRED,
            'market_home_p=_home(row, "market_p")', "market_home_p=0.5"),
    Control("pick_trace", "picks", "Each pick stores the id of the tool call behind it", "README", PRED,
            "trace_call_ids=[cid]", 'trace_call_ids=["call-unknown"]'),
    Control("cited_docs", "picks", "A pick may only cite documents a tool returned", "README", PRED,
            "cited = [i for i in (d.context_doc_ids if d else []) if _retrieved(i, calls)]",
            "cited = [i for i in (d.context_doc_ids if d else [])]"),
    # --- checks on what the two agents say
    Control("player_named", "agents", "A key player counts only if a retrieved document names them", "README", ANA,
            "elif not _mentions(docs[p.doc_id], p.name):", "elif p.doc_id is None:"),
    Control("claim_backed", "agents", "A verdict that claims an effect with no document behind it is reset", "README", ANA,
            "    if claims and not backed:\n", "    if claims and backed is None:\n"),
    Control("major_needs_player", "agents", "A major impact or a flip needs a named player, not only a document id",
            "INCIDENTS", ANA, "and not out.key_players and backed:", "and not out.key_players and backed is None:"),
    Control("objection_grounded", "agents", "An objection counts only if every piece of evidence is a retrieved document "
            "or a tool the skeptic called", "README", ANA,
            "bad = [e for e in o.evidence_ids if e not in docs and e not in tools]", "bad = []"),
    Control("objection_flip_high", "agents", "Only an accepted, grounded, HIGH objection can justify a flip", "README", ANA,
            'o["grounded"] and o["accepted"] and o["severity"] == "high" for o in objections)',
            'o["grounded"] and o["accepted"] for o in objections)'),
    Control("objection_accepted", "agents", "An objection the orchestrator rejected cannot justify a flip", "README", ANA,
            'o["grounded"] and o["accepted"] and o["severity"] == "high" for o in objections)',
            'o["grounded"] and o["severity"] == "high" for o in objections)'),
    Control("objection_blocks_raise", "agents", "A grounded high-severity objection blocks a raise", "README", ANA,
            'if any(o["grounded"] and o["severity"] == "high" for o in objections):', "if False:"),
    Control("injection_quarantine", "agents", "A document with instructions aimed at the model cannot back a claim",
            "INCIDENTS", ANA, "in _all_retrieved(calls).items() if not INJECTION.search(b)}",
            "in _all_retrieved(calls).items()}"),
    Control("failed_calls_dont_count", "agents", "A failed context call backs nothing", "README", ANA,
            '        if c["error"] or c["tool"] not in CONTEXT_TOOLS:', '        if c["tool"] not in CONTEXT_TOOLS:'),
    Control("unbacked_tag", "agents", "A move with nothing behind it is tagged unbacked", "README", ANA,
            'return "+".join(backed) or "unbacked"', 'return "+".join(backed) or "verdict"'),
    # --- "Ask the agents": value picks
    Control("tier_from_ev", "value", "The agent may lower a tier but never raise it above what the EV supports", "README",
            PICKS, "if ev_tier is None or RANK[d.tier] > RANK[ev_tier]:", "if False:"),
    Control("tier_in_tool", "value", "The tier must appear on a row of a successful tool result", "README", PICKS,
            "if not _tier_in_results(d, calls):", "if False:"),
    Control("price_traces", "value", "A pick's price must appear in a cited tool result", "README", GUARD,
            'for name, value in (("price_american", pick.price_american),):', "for name, value in ():"),
    Control("probability_traces", "value", "A pick's probabilities must appear in a cited tool result", "README", GUARD,
            'for name, value in (("model_p", pick.model_p), ("fair_p", pick.fair_p)):', "for name, value in ():"),
    Control("failed_trace", "value", "A failed call cannot be the trace of a pick", "README", GUARD,
            '        elif call["error"]:', "        elif call is None:"),
    Control("pick_docs", "value", "Invented document ids are dropped from a pick", "README", PICKS,
            "context_doc_ids=[i for i in d.context_doc_ids if _retrieved(i, calls)]",
            "context_doc_ids=list(d.context_doc_ids)"),
    Control("side_typed", "value", "The pick's side is home or away, never free text", "NOTES (cbcc5a7)", PICKS,
            "    side: Side  # typed", "    side: str  # typed"),
    Control("rejections_shown", "value", "A pick the guardrail drops shows up in the answer's caveats", "README", PICKS,
            'caveats = list(draft.caveats) + [f"Dropped by guardrail: {r}" for r in rejected]',
            "caveats = list(draft.caveats)"),
    # --- tool access
    Control("no_shell_ask", "tools", "The interactive agents have no built-in file or shell tools", "README, code comment",
            ORCH, '        tools=["Agent"],  # no built-in', '        tools=["Agent", "Bash", "Write"],  # no built-in'),
    Control("no_shell_picker", "tools", "The weekly picker has no built-in file or shell tools", "README", PICKER,
            '        tools=["Agent"],\n', '        tools=["Agent", "Bash", "Write"],\n'),
    Control("no_bet_tool", "tools", "Recommend-only: no tool that places a bet is ever offered", "README, AGENTS", ORCH,
            '    "mcp__stats__get_team_games",\n]', '    "mcp__stats__get_team_games",\n    "mcp__odds__place_bet",\n]'),
    Control("analyst_owns_context", "tools", "The orchestrator cannot read injury documents itself", "README", ORCH,
            'and inp["tool_name"] not in (*orchestrator_tools, *ALWAYS_ALLOWED)):', 'and inp["tool_name"] is None):'),
    Control("servers_read_only", "tools", "The tool servers only read the database", "mcp_servers/common.py",
            "mcp_servers/common.py", "conn = connect(self._path, read_only=True)", "conn = connect(self._path)"),
    Control("calls_logged", "tools", "Every tool call is stored with the agent that made it", "README", ORCH,
            'log.tool_finished(run_id, tool_use_id or "", inp.get("tool_response"))', "pass"),
    # --- numbers the tools compute
    Control("stale_cap", "tools", "Stale sportsbook prices lower the confidence cap in code", "README",
            "contracts/confidence.py", "return min(cap, CAP_STALE) if stale else cap", "return cap"),
    Control("no_market_cap", "tools", "With no market, confidence is at most 2", "README", "contracts/confidence.py",
            "        return CAP_MODEL_ONLY", "        return LEVELS"),
    Control("thin_market_cap", "tools", "With fewer than 3 sources, confidence is at most 5", "README",
            "contracts/confidence.py", "cap = CAP_THIN if n_books", "cap = LEVELS if n_books"),
    Control("strong_needs_books", "value", "A strong tier needs at least 3 books", "README", "contracts/tiers.py",
            'return "strong" if n_books >= MIN_BOOKS_FOR_STRONG else "lean"', 'return "strong"'),
    Control("market_anchored", "tools", "The probability is the market's; the model has no weight", "README",
            "model/anchor.py", "MODEL_WEIGHT = 0.0", "MODEL_WEIGHT = 0.5"),
    Control("live_replaces_nflverse", "tools", "The stale nflverse line is ignored when live books quote the game", "README",
            SLATE, 'if q["game_id"] in live and q["source"] == "nflverse":', "if False:"),
    Control("wide_exchange", "tools", "An exchange quote from a wide book is not usable", "README", "model/consensus.py",
            "    if spread > MAX_SPREAD:", "    if spread > 9:"),
    Control("thin_exchange", "tools", "An exchange quote with no real depth is not usable", "README", "model/consensus.py",
            "if venue == \"polymarket\" and (liquidity or 0) < MIN_POLYMARKET_LIQUIDITY:", "if False:"),
    Control("docs_before_kickoff", "tools", "The analyst never sees a document published after kickoff", "README",
            "mcp_servers/context.py", "cutoff = min(times) if times else None", "cutoff = None"),
    # --- the weekly cycle
    Control("not_kicked_off", "cycle", "A run only picks games that have not kicked off", "README", PICKER,
            '            " AND kickoff > ?", [season, week, now]).fetchall()}',
            '            " AND kickoff > ? - INTERVAL 30 DAY", [season, week, now]).fetchall()}'),
    Control("no_double_pick", "cycle", "Nothing is picked twice", "README", PICKER,
            "if gid in open_ids and gid not in picked", "if gid in open_ids"),
    Control("early_slate", "cycle", "The early slate stops before Sunday's inactives", "README", PICKER,
            '(slate != "early" or kickoff < cutoff)', "(slate != \"never\")"),
    Control("veto_sticks", "cycle", "A vetoed lesson stays vetoed", "README", "model/memory.py",
            '        elif row[0] == "rejected":\n            continue\n', '        elif row[0] == "never":\n            continue\n'),
    Control("veto_file", "cycle", "A veto in lessons_vetoed.txt holds in the scheduled runs", "README", "model/memory.py",
            "        if lesson_id in vetoed:", "        if lesson_id is None:"),
    Control("lesson_min_games", "cycle", "A lesson needs at least 8 graded games in its group", "README", "model/memory.py",
            'if b["n"] >= MIN_N and abs(b["hit_rate"]', 'if b["n"] >= 1 and abs(b["hit_rate"]'),
    Control("log_exported", "cycle", "The decision log of a scheduled run is kept", "NOTES (cbcc5a7)", "data/collect.py",
            '    "tool_calls.csv": (', '    "tool_calls_off.csv.never": ('),
    # --- grading
    Control("late_pick_not_graded", "grading", "A pick made after kickoff is never graded", "code",
            "model/prediction_grading.py", '        " AND (p.kickoff IS NULL OR p.created_at < p.kickoff)"\n', ""),
    Control("wrong_pick_costs", "grading", "A wrong pick scores minus its confidence", "README",
            "model/prediction_grading.py", "(confidence if actual == pick_side else -confidence)",
            "(confidence if actual == pick_side else 0)"),
    Control("tie_is_zero", "grading", "A tie is neither a hit nor a miss", "README", "model/prediction_grading.py",
            '"correct": None if tie else actual == pick_side', '"correct": actual == pick_side'),
    # --- the app
    Control("passcode", "app", "On the public site a live run needs the passcode", "README, HOSTING", "app/main.py",
            "    return bool(expected) and hmac.compare_digest(entered.encode(), expected.encode())", "    return True"),
    Control("no_passcode_locked", "app", "With no passcode set, live runs stay locked", "HOSTING", "app/main.py",
            "    return bool(expected) and hmac.compare_digest", "    return hmac.compare_digest"),
    Control("live_run_limit", "app", "A public session has a live-run limit", "HOSTING", "app/main.py",
            'if PUBLIC and st.session_state.get("live_runs", 0) >= MAX_LIVE_RUNS:', "if False:"),
    Control("passcode_tries", "app", "Passcode guesses are limited", "HOSTING", "app/main.py",
            "    if tries >= MAX_PASSCODE_TRIES:", "    if tries >= 10**9:"),
]

DESCRIBED = [
    Described("value_not_started", "A value pick is for an upcoming game", "app question, orchestrator prompt",
              "scan_slate, build_picks and the guardrail never look at the kickoff time (probe P-10)"),
    Described("text_numbers", "The guardrail rejects any number that does not trace to a logged tool call", "README",
              "only a pick's price and probabilities are checked; numbers in the summary, the reasoning and the caveats"
              " are free text"),
    Described("verdict_copied", "The orchestrator copies the analyst's verdict exactly", "predictor prompt",
              "the stored verdict is checked against documents, but never compared with what the analyst replied"),
    Described("objections_copied", "The orchestrator copies EVERY objection the skeptic raised", "predictor prompt",
              "a dropped objection leaves no trace in the checks"),
    Described("says_stale", "When prices are stale the agents must say so", "README",
              "the cap is code; the sentence in the summary is prompt only"),
    Described("follows_lessons", "The picker follows every active lesson", "predictor prompt",
              "moves are tagged, not checked against the lesson's direction (P-9)"),
    Described("stake_cap", "Any staking guidance is capped at 1-2% of a bankroll", "README",
              "a fixed sentence the app prints; no stake is computed, and free text is not checked"),
    Described("quote_age", "The best price is one a book is offering", "README",
              "each book's latest quote counts with no age limit (R4)"),
    Described("news_vs_report", "An official report outranks a headline", "nowhere",
              "any retrieved document can back a claim (P-5); R8 and R13 case 5"),
]


# ---------------------------------------------------------------- running the mutants

def occurrences(c: Control, root: Path = ROOT) -> int:
    text = (root / c.file).read_text(encoding="utf-8").replace("\r\n", "\n")
    return text.count(c.old)


def copy_repo(dst: Path, root: Path = ROOT) -> None:
    """The working tree's tracked and new files (no .venv, no var, nothing git-ignored)."""
    names = subprocess.run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=root,
                           capture_output=True, text=True, encoding="utf-8", check=True).stdout.split("\0")
    for name in filter(None, names):
        src = root / name
        if src.is_file():
            (dst / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(src, dst / name)
    subprocess.run(["git", "init", "-q"], cwd=dst, check=False)  # tests that ask git about the key folder


def apply(c: Control, root: Path) -> None:
    path = root / c.file
    text = path.read_text(encoding="utf-8").replace("\r\n", "\n")
    if text.count(c.old) != 1:
        raise RuntimeError(f"{c.key}: the enforcing code is in {c.file} {text.count(c.old)} times, expected once")
    path.write_text(text.replace(c.old, c.new), encoding="utf-8", newline="\n")


def first_failure(output: str) -> str | None:
    for line in output.splitlines():
        if line.startswith(("FAILED ", "ERROR ")):
            return line.split(" ", 1)[1].split(" - ")[0]
    return None


def pytest_run(root: Path, files: list[str]) -> tuple[bool, str | None]:
    """(all passed, the first failing test). `-x`: one failing test is enough to say the break was noticed."""
    proc = subprocess.run([sys.executable, "-m", "pytest", "-x", "-q", "-p", "no:cacheprovider", *files], cwd=root,
                          capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=1800,
                          check=False)
    out = proc.stdout + proc.stderr
    return proc.returncode == 0, first_failure(out) or (None if proc.returncode == 0 else out.strip()[-200:])


def suites(root: Path) -> tuple[list[str], list[str]]:
    """(the team's test files, the evaluation's), without this module's own test."""
    files = sorted(p.relative_to(root).as_posix() for p in (root / "tests").glob("test_*.py"))
    ours = [f for f in files if f.startswith("tests/test_eval") and f != THIS_TEST]
    team = [f for f in files if not f.startswith("tests/test_eval")]
    return team, ours


def run_control(c: Control) -> dict:
    started = time.time()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as tmp:
        root = Path(tmp) / "repo"
        root.mkdir()
        copy_repo(root)
        apply(c, root)
        team, ours = suites(root)
        ok, test = pytest_run(root, team)
        caught_by = "team" if not ok else None
        if ok:
            ok, test = pytest_run(root, ours)
            caught_by = None if ok else "evaluation"
    return {"key": c.key, "group": c.group, "claim": c.claim, "said_in": c.said_in, "file": c.file,
            "caught_by": caught_by, "test": test, "seconds": round(time.time() - started, 1)}


def load_results() -> dict[str, dict]:
    if not RESULTS.exists():
        return {}
    return {r["key"]: r for r in json.loads(RESULTS.read_text(encoding="utf-8"))["controls"]}


def save(results: dict[str, dict]) -> None:
    from agents.eval_decisions import code_version

    order = [c.key for c in CONTROLS]
    rows = [results[k] for k in order if k in results]
    RESULTS.parent.mkdir(parents=True, exist_ok=True)
    RESULTS.write_text(json.dumps({"code_version": code_version(), "threshold": THRESHOLD, "controls": rows,
                                   "described_only": [d.__dict__ for d in DESCRIBED]}, indent=1) + "\n",
                       encoding="utf-8")


def run(only: list[str] | None, workers: int) -> None:
    results = load_results()
    todo = [c for c in CONTROLS if (c.key in only if only else c.key not in results)]
    print(f"{len(todo)} rules to break, {workers} at a time", flush=True)
    with ThreadPoolExecutor(max_workers=workers) as pool:
        for rec in pool.map(run_control, todo):
            results[rec["key"]] = rec
            save(results)
            print(f"  {rec['key']:<24} {'noticed by ' + rec['caught_by'] if rec['caught_by'] else 'NOT NOTICED':<24}"
                  f" {rec['test'] or ''}  ({rec['seconds']} s)", flush=True)


def summary(results: dict[str, dict]) -> dict:
    rows = [results[c.key] for c in CONTROLS if c.key in results]
    team = sum(r["caught_by"] == "team" for r in rows)
    ours = sum(r["caught_by"] == "evaluation" for r in rows)
    n = len(rows)
    return {"enforced": n, "caught_by_team": team, "caught_by_evaluation_only": ours, "survived": n - team - ours,
            "share": (team + ours) / n if n else 0.0, "described_only": len(DESCRIBED)}


def report() -> None:
    results = load_results()
    s = summary(results)
    print(f"CONTROL AUDIT: {s['enforced'] + s['described_only']} rules the project states; {s['enforced']} enforced in code,"
          f" {s['described_only']} described only")
    print(f"  break one line and run the suite: noticed by the team's tests {s['caught_by_team']}, only by the"
          f" evaluation's tests {s['caught_by_evaluation_only']}, by none {s['survived']}"
          f"  ->  {s['share']:.0%} (threshold {THRESHOLD:.0%}: {'PASS' if s['share'] >= THRESHOLD else 'FAIL'})")
    for c in CONTROLS:
        r = results.get(c.key)
        if r and not r["caught_by"]:
            print(f"  NOT NOTICED  {c.key}: {c.claim} ({c.file})")
    for c in CONTROLS:
        r = results.get(c.key)
        if r and r["caught_by"] == "evaluation":
            print(f"  evaluation only  {c.key}: {r['test']}")
    print("  described only:")
    for d in DESCRIBED:
        print(f"    {d.key}: {d.claim} ({d.said_in}): {d.why}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    sub.add_parser("list")
    r = sub.add_parser("run")
    r.add_argument("--only", nargs="+", default=None)
    r.add_argument("--workers", type=int, default=5)
    sub.add_parser("report")
    args = ap.parse_args()
    if args.cmd == "list":
        for c in CONTROLS:
            print(f"{c.group:<8} {c.key:<24} {c.claim}  [{c.file}]")
    elif args.cmd == "run":
        run(args.only, args.workers)
    else:
        report()


if __name__ == "__main__":
    main()
