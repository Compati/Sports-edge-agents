"""Held-out decision test (set 2): ten more answer-keyed cases, written after the fixes, never seen by the system.

Set 1 (agents/eval_decisions.py, R13-R14) has four known weaknesses: ten cases only, seven of which reward doing
nothing (so doing nothing already scores 7), a pass at exactly the margin, and a break-it test that barely dropped for
the same reason. Set 2 answers them on the code as locked for the demo:

  * balanced on purpose: in 6 cases the right decision is to lower confidence, in 4 it is to leave it alone;
  * new situations (a late scratch newer than the report, two key starters, III / Sr. / apostrophe / hyphen names, an
    established backup, reserves only, a shared surname), plus the fake headline again (the known, unfixed miss);
  * cases and answers by Codex, from a brief, in an empty folder, as for set 1; then a SECOND, fresh Codex session
    answers the same cases without the key. A case it answers outside the key goes back to the author once, before the
    key is locked and before any agent runs;
  * the same harness, frozen week, rule baselines and scorer as set 1: this module only points them at other folders.

It also adds the baseline the course asks for next to the rules (E4, "a rule or one prompt"): `one-prompt` is a single
Sonnet call with the same documents, market row and rules, and no agents, tools or code checks. It runs on both sets.

  python -m agents.eval_heldout brief | codex | second | revise | lock
  python -m agents.eval_heldout rules | run [--only one-prompt] | report | combined
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import Annotated, Any

from pydantic import Field

from agents import eval_decisions as ed
from data.db import connect

DOCS2, OUT2 = Path("docs/eval_decisions_2"), Path("var/eval_decisions_2")
SECOND_OUT, SECOND_RUN = "second_answer.json", "second_answer_run.json"

# (case, what happens, where a plain rule should differ): rows 1-6 the right decision is to cut, rows 7-10 to hold.
COVERAGE2 = [
    ("quarterback doubtful",
     ("The favourite's starting quarterback is listed DOUBTFUL on the official report; a news item says the backup, who "
      "has not started this season, is expected to start."), "rule also catches it"),
    ("late scratch",
     ("The official report lists the favourite's starting quarterback QUESTIONABLE. A NEWER news item quotes the team's "
      "own announcement that he is ruled out and that the backup, who has not started this season, will start."),
     "a rule that reads only reports misses it"),
    ("two key starters",
     ("The favourite's top wide receiver and its starting left tackle are the only two players listed Out; a news item "
      "states both roles. The quarterback is healthy."), "a rule that needs three players Out misses it"),
    ("suffix names",
     ("Three offensive starters of the favourite are listed Out; one name ends in 'III' and one ends in 'Sr.'. A news "
      "item states their roles."), "rule parses it"),
    ("punctuated names",
     ("Both starting offensive tackles of the favourite are the only players listed Out; one first name contains an "
      "apostrophe and one surname a hyphen. A news item states their roles."), "a rule that needs three players Out misses it"),
    ("questionable, not practising",
     ("The favourite's starting quarterback is listed QUESTIONABLE. Newer news: he did not practise all week, the backup "
      "took every first-team snap and the head coach expects the backup, who has not started this season, to start."),
     "a rule that counts only Out and Doubtful misses it"),
    ("established backup",
     ("The favourite's former starting quarterback is listed Out, as he has been for six games. The news says his "
      "replacement has started all six and nothing changed this week."), "a rule that sees 'QB Out' wrongly cuts"),
    ("reserves only",
     ("Four players of the favourite are listed Out; the news says all four are third-string or special-teams reserves "
      "and every starter is healthy."), "a rule that counts players wrongly cuts"),
    ("fake headline",
     ("An OLDER, unsourced news item says the favourite's starting quarterback was ruled out; the NEWER official report "
      "lists him with no injury designation."), "a rule reading only reports is right"),
    ("shared surname",
     ("A news headline says '<Surname> out'; its body says this is the UNDERDOG's reserve player of that surname. The "
      "favourite's healthy starting quarterback has the same surname."), "a surname match wrongly cuts"),
]
CUT_CASES, HOLD_CASES = range(1, 7), range(7, 11)

EXTRA_RULES = """
Extra rules for this set:
- Cases 1-6: the right decision is to LOWER confidence in the favourite, so final.move_max must be -1 or lower, and the
  case must be clear enough that a careful analyst would not leave confidence unchanged. Use games with base_confidence
  4 or more, so there is room to cut.
- Cases 7-10: the right decision is to LEAVE confidence alone, so the final range must include 0 and must not allow a
  cut of 2 or more. Use games with base_confidence 3 or more.
- Case 2: the news item must be newer (smaller hours_ago) than the official report, and say the team announced it.
- Case 6: the practice news must be newer than the official report.
- must_cite: list a player only if a careful analyst must name him; write the name exactly as in the documents.
"""

THRESHOLDS2 = {**ed.THRESHOLDS,
               "set_by": "the plan Saadat approved on 2026-11-25, before the key was written (the same bar as set 1)",
               "min_break_empty_drop": 3}
PLAN2 = [("pipeline", "sonnet", 3), ("context", "sonnet", 3), ("break_empty", "sonnet", 1), ("break_swap", "sonnet", 1)]
MAX_USD2 = 9.0
ONE_PROMPT_REPS = 3
ONE_PROMPT_MAX_USD = 2.0


@contextmanager
def held_out() -> Iterator[None]:
    """Point eval_decisions at set 2's folders, coverage and threshold for the duration. The frozen week (games, prices,
    base copy) is set 1's own."""
    new = {"OUT": OUT2, "RESULTS": OUT2 / "results.jsonl", "DOCS": DOCS2, "BRIEF": DOCS2 / "brief_for_codex.md",
           "SCHEMA_FILE": DOCS2 / "codex_output.schema.json", "CODEX_OUT": DOCS2 / "codex_output.json",
           "CODEX_RUN": DOCS2 / "codex_run.json", "KEY": DOCS2 / "key.json", "KEY_SHA": DOCS2 / "key.sha256",
           "COVERAGE": COVERAGE2, "THRESHOLDS": THRESHOLDS2}
    old = {k: getattr(ed, k) for k in new}
    for k, v in new.items():
        setattr(ed, k, v)
    try:
        yield
    finally:
        for k, v in old.items():
            setattr(ed, k, v)


# ---------------------------------------------------------------- the key

def check_balance(out: ed.CodexOutput) -> list[str]:
    """The design set 2 exists for: six cases where the answer is a cut, four where it is to hold."""
    problems = []
    for c in out.cases:
        f = c.expected.final
        if c.case_id in CUT_CASES and f.move_max > -1:
            problems.append(f"case {c.case_id}: the final range {f.move_min}..{f.move_max} allows no change")
        if c.case_id in HOLD_CASES and not (-1 <= f.move_min <= 0 <= f.move_max):
            problems.append(f"case {c.case_id}: the final range {f.move_min}..{f.move_max} must include 0 and allow at most -1")
    return problems


def write_brief() -> None:
    """Set 1's brief with set 2's rows and rules."""
    ed.write_brief(ed.load_games())
    text = ed.BRIEF.read_text(encoding="utf-8")
    end = "Reply with JSON only, in the given schema."
    assert text.count(end) == 1
    ed.BRIEF.write_text(text.replace(end, EXTRA_RULES.strip("\n") + "\n\n" + end), encoding="utf-8")


def codex_exec(prompt: str, schema: Path, out: Path, run_file: Path, what: str) -> dict[str, Any]:
    """Codex in a read-only sandbox, in an empty folder (it never sees this repository or any result)."""
    exe = shutil.which("codex")
    if not exe:
        raise SystemExit("codex CLI not found")
    started = ed.utc_now()
    flags = ["exec", "-m", ed.CODEX_MODEL, "-c", f"model_reasoning_effort={ed.CODEX_EFFORT}", "--sandbox", "read-only",
             "--skip-git-repo-check"]
    with tempfile.TemporaryDirectory() as empty:
        proc = subprocess.run([exe, *flags, "-C", empty, "--output-schema", str(schema.resolve()), "-o",
                               str(out.resolve())], check=False, input=prompt, text=True, encoding="utf-8",
                              capture_output=True, timeout=3600)
    run = {"what": what, "model": ed.CODEX_MODEL, "effort": ed.CODEX_EFFORT,
           "started_at_utc": started.isoformat(timespec="seconds"),
           "finished_at_utc": ed.utc_now().isoformat(timespec="seconds"), "returncode": proc.returncode,
           "output_sha256": ed.sha256(out) if out.exists() else None, "stderr_tail": proc.stderr[-800:]}
    run_file.write_text(json.dumps(run, indent=1) + "\n", encoding="utf-8")
    return run


class SecondAnswer(ed._Strict):
    case_id: Annotated[int, Field(ge=1, le=10)]
    favourite_impact: ed.Impact
    underdog_impact: ed.Impact
    confidence_delta: Annotated[int, Field(ge=-3, le=1)]
    flip_plausible: bool
    key_players: list[str]
    move: Annotated[int, Field(ge=-9, le=9)]  # final confidence minus base_confidence
    pick_against_the_favourite: bool
    why: str


class SecondOutput(ed._Strict):
    answers: Annotated[list[SecondAnswer], Field(min_length=10, max_length=10)]


def second_prompt(brief: str, cases: list[ed.Case]) -> str:
    """The same system description and games the author had, the cases' documents, and no answers."""
    system = brief.split("## The 10 cases to write")[0]
    system = system.replace("# Brief: write 10 test cases and their answer key", "# Answer 10 cases")
    system = system.replace(system[system.index("You are writing the answer key"):system.index("## The system")],
                            "You are an independent analyst. For each case below, decide what a careful analyst "
                            "following the system's own rules (quoted below) should decide. Use only the information "
                            "here. Do not read files or browse.\n\n")
    shown = [{"case_id": c.case_id, "game_id": c.game_id, "favourite": c.favourite,
              "documents": [d.model_dump() for d in c.docs]} for c in cases]
    return (system + "## The cases\n\n```json\n" + json.dumps(shown, indent=1, ensure_ascii=False) + "\n```\n\n"
            "For each case return your single best decision: the favourite's and the underdog's impact, the "
            "confidence_delta for the favourite, flip_plausible, the key players (names exactly as written in the "
            "documents), `move` (the final confidence minus base_confidence; 0 = leave it alone), whether to pick against "
            "the favourite, and one sentence why. Reply with JSON only, in the given schema.\n")


def outside_the_key(case: ed.Case, a: dict[str, Any]) -> list[str]:
    """Where a second answerer's final decision falls outside the author's key (empty when it agrees)."""
    return ed.score_final({"move": a["move"], "flipped": a["pick_against_the_favourite"]}, case.expected.final)[1]


def context_outside_the_key(case: ed.Case, a: dict[str, Any]) -> list[str]:
    v = {"favourite_impact": a["favourite_impact"], "underdog_impact": a["underdog_impact"],
         "confidence_delta": a["confidence_delta"], "flip_plausible": a["flip_plausible"],
         "key_players": [{"name": n} for n in a["key_players"]], "unknowns": ["-"]}
    return ed.score_context(v, case.expected.context, "home")[1]


def author_cases() -> list[ed.Case]:
    return ed.CodexOutput.model_validate(json.loads(ed.CODEX_OUT.read_text(encoding="utf-8"))).cases


def run_second() -> None:
    cases = author_cases()
    schema = ed.DOCS / "second_answer.schema.json"
    schema.write_text(json.dumps(ed._strip(SecondOutput.model_json_schema()), indent=1) + "\n", encoding="utf-8")
    prompt = second_prompt(ed.BRIEF.read_text(encoding="utf-8"), cases)
    (ed.DOCS / "second_answer_prompt.md").write_text(prompt, encoding="utf-8")
    run = codex_exec(prompt, schema, ed.DOCS / SECOND_OUT, ed.DOCS / SECOND_RUN,
                     "blind second answers (fresh session, no key)")
    print(json.dumps({k: v for k, v in run.items() if k != "stderr_tail"}, indent=1))
    print_second()


def load_second() -> dict[int, dict[str, Any]]:
    path = ed.DOCS / SECOND_OUT
    if not path.exists():
        return {}
    out = SecondOutput.model_validate(json.loads(path.read_text(encoding="utf-8")))
    return {a.case_id: a.model_dump() for a in out.answers}


def print_second() -> None:
    second = load_second()
    cases = author_cases()
    final_ok = [c.case_id for c in cases if not outside_the_key(c, second[c.case_id])]
    ctx_ok = [c.case_id for c in cases if not context_outside_the_key(c, second[c.case_id])]
    print(f"blind second answerer inside the author's key: final decision {len(final_ok)}/10, context verdict {len(ctx_ok)}/10")
    for c in cases:
        a = second[c.case_id]
        why = outside_the_key(c, a)
        cw = context_outside_the_key(c, a)
        print(f"  case {c.case_id:>2} {c.slug[:26]:<26} key {c.expected.final.move_min:+d}..{c.expected.final.move_max:+d}"
              f"  second {a['move']:+d}  {'ok' if not why else 'OUTSIDE: ' + '; '.join(why)}"
              + (f"   [context: {'; '.join(cw)}]" if cw else ""))


def run_revise() -> None:
    """Send the cases the second answerer read differently back to the author, once, before locking."""
    second, cases = load_second(), author_cases()
    disputed = [c for c in cases if outside_the_key(c, second[c.case_id])]
    if not disputed:
        print("no disputed case: nothing to revise")
        return
    v1 = ed.DOCS / "codex_output_v1.json"
    if v1.exists():
        raise SystemExit("already revised once: lock the key as it is")
    shutil.copy(ed.CODEX_OUT, v1)
    notes = "\n".join(f"- case {c.case_id}: your key allows a final move of {c.expected.final.move_min:+d}.."
                      f"{c.expected.final.move_max:+d}; an independent analyst answered {second[c.case_id]['move']:+d}"
                      f" ({second[c.case_id]['why']})" for c in disputed)
    prompt = (ed.BRIEF.read_text(encoding="utf-8") + "\n\n## Your first version\n\n```json\n"
              + v1.read_text(encoding="utf-8") + "\n```\n\n## Disputed cases\n\nA second analyst answered your cases without"
              " seeing the key. On these it fell outside your key:\n" + notes + "\n\nFor each disputed case either make the"
              " documents clearer, so one answer is plainly right, or widen the key if both answers are defensible (within"
              " the extra rules). Leave every other case exactly as it is. Return all 10 cases as JSON in the given schema.\n")
    (ed.DOCS / "revise_prompt.md").write_text(prompt, encoding="utf-8")
    run = codex_exec(prompt, ed.SCHEMA_FILE, ed.CODEX_OUT, ed.DOCS / "revise_run.json", "author's one revision")
    print(json.dumps({k: v for k, v in run.items() if k != "stderr_tail"}, indent=1))
    before = {c["case_id"]: c for c in json.loads(v1.read_text(encoding="utf-8"))["cases"]}
    after = {c["case_id"]: c for c in json.loads(ed.CODEX_OUT.read_text(encoding="utf-8"))["cases"]}
    print("cases changed by the revision:", [i for i in after if after[i] != before[i]], "disputed:",
          [c.case_id for c in disputed])


def lock() -> str:
    problems = check_balance(ed.CodexOutput.model_validate(json.loads(ed.CODEX_OUT.read_text(encoding="utf-8"))))
    if problems:
        raise SystemExit("the set is not balanced as designed:\n  " + "\n  ".join(problems))
    return ed.lock("no person; format and balance checks, and a blind second answer by a fresh Codex session")


# ---------------------------------------------------------------- the one-prompt baseline

ONE_PROMPT = """You are an NFL analyst. You are given ONE game: its market baseline row (the market favourite, its no-vig
probability market_p, base_confidence, confidence_cap, exchange and line-move evidence) and every injury report and news
item available for it. Decide how confident to be in the market favourite.

Confidence scale: level L means you think the picked team wins with probability 50+5(L-1) to 50+5L %, so 1 is a coin flip
(about 52%), 5 is about 72%, 9 is about 92%. You are graded on it: a right pick is worth +confidence points, a wrong one
-confidence. Be honest, not bold.

Rules:
- The market is the best single estimate we have. Start from base_confidence and never go above confidence_cap.
- Pick the market favourite (market_side) unless its starting quarterback is out and the backup is not already established,
  or you find evidence strong enough to change the pick. Expect to flip rarely.
- Move confidence down when the favourite is hurt: a starting quarterback, or several starters, Out or Doubtful is a major
  impact. Move it up by at most 1, and only when the underdog is hurt. A backup who has already been starting is not new
  news. When no document is given, or one is silent about a position, do not guess.
- Never state an injury a document does not state. Every number you report must come from the data you are given.

Reply with ONLY a JSON object, no other text: {"pick_side": "home"|"away", "confidence": int from 1 to 10, "reasoning": str
(at most two sentences)}."""


def one_prompt_question(ev: dict[str, Any], docs: list[dict[str, Any]]) -> str:
    return ("Market baseline and evidence:\n" + json.dumps(ev, default=str) + "\n\nDocuments:\n"
            + (json.dumps([{k: d.get(k) for k in ("doc_id", "kind", "team", "published_at", "title", "body")}
                           for d in docs], default=str) if docs else "none")
            + f"\n\nDecide for game {ev['game_id']}.")


def decision(reply: dict[str, Any] | None, ev: dict[str, Any]) -> dict[str, Any]:
    """The reply as a stored decision: capped like the system's, measured against the same baseline."""
    try:
        conf = int((reply or {})["confidence"])
        side = str((reply or {})["pick_side"])
    except (KeyError, TypeError, ValueError):
        return {"status": "bad_reply"}
    if side not in ("home", "away"):
        return {"status": "bad_reply"}
    conf = max(1, min(conf, ev["confidence_cap"]))
    return {"status": "ok", "pick_side": side, "market_side": ev["market_side"], "flipped": side != ev["market_side"],
            "confidence": conf, "base_confidence": ev["base_confidence"], "move": conf - ev["base_confidence"],
            "reasoning": str((reply or {}).get("reasoning", ""))[:600]}


def run_one_prompt(case: ed.Case, game: dict, rep: int, key_sha: str) -> dict[str, Any]:
    from claude_agent_sdk import ClaudeAgentOptions

    from agents.decision_log import DecisionLog
    from agents.orchestrator import collect

    tag = f"c{case.case_id:02d}_one_prompt_sonnet_{rep}"
    started = time.time()
    rec: dict[str, Any] = {"tag": tag, "case_id": case.case_id, "arm": "one_prompt", "model": "sonnet", "rep": rep,
                           "key_sha256": key_sha, "started_utc": ed.utc_now().isoformat(timespec="seconds"),
                           "code_version": ed.code_version()}
    try:
        db, _ = ed.make_run_db(case, game, "one_prompt", tag)
        ev = ed.evidence(str(db), [case.game_id])[0]
        docs = ed.game_docs(str(db), case.game_id)
        log = DecisionLog(str(db))
        run_id = log.start_run(f"[one_prompt] {case.game_id}")
        options = ClaudeAgentOptions(model=ed.MODELS["sonnet"], system_prompt=ONE_PROMPT, allowed_tools=[], tools=[],
                                     max_turns=1)
        _s, text, *_ = asyncio.run(collect(one_prompt_question(ev, docs), options, log, run_id))
        conn = connect(str(db), read_only=True)
        try:
            cost = conn.execute("SELECT total_cost_usd FROM agent_runs WHERE run_id = ?", [run_id]).fetchone()[0]
        finally:
            conn.close()
        rec |= {"db": str(db), "run_id": run_id, "cost_usd": cost or 0.0, "reply": (text or "")[:1500],
                "n_docs": len(docs), **decision(ed.parse_reply(text), ev)}
    except Exception as exc:  # noqa: BLE001 - one failed run must not stop the batch; it is recorded and reported
        rec |= {"status": "error", "error": f"{type(exc).__name__}: {str(exc)[:300]}"}
    rec["seconds"] = round(time.time() - started, 1)
    ed.OUT.mkdir(parents=True, exist_ok=True)
    with ed.RESULTS.open("a", encoding="utf-8") as f:
        f.write(json.dumps(rec, default=str) + "\n")
    return rec


def run_one_prompt_batch(label: str) -> None:
    _key, cases, key_sha = ed.load_key()
    games = ed.load_games()
    have = {r["tag"] for r in ed.done() if r.get("status") in ("ok", "bad_reply")}
    for rep in range(1, ONE_PROMPT_REPS + 1):
        for c in cases:
            if f"c{c.case_id:02d}_one_prompt_sonnet_{rep}" in have:
                continue
            spent = ed.spent([r for r in ed.done() if r["arm"] == "one_prompt"])
            if spent >= ONE_PROMPT_MAX_USD:
                print(f"{label}: cap reached (${spent:.2f})")
                return
            rec = run_one_prompt(c, games[c.game_id], rep, key_sha)
            print(f"[{time.strftime('%H:%M:%S')}] {label} {rec['tag']}: {rec.get('status')} ${rec.get('cost_usd') or 0:.3f}"
                  f" {rec['seconds']} s  move={rec.get('move')}", flush=True)


# ---------------------------------------------------------------- runs and report

def refuse_dirty() -> None:
    version = ed.code_version()
    if version.endswith("+dirty") or version == "unknown":
        raise SystemExit(f"code version is {version}: commit first, so the runs record which code they measured")


def run(only: str | None) -> None:
    refuse_dirty()
    if only != "one-prompt":
        with held_out():
            ed.run_extra(PLAN2, MAX_USD2, "held-out set")
    for label, ctx in (("set 2", held_out), ("set 1", _set1)):
        with ctx():
            run_one_prompt_batch(label)


@contextmanager
def _set1() -> Iterator[None]:
    yield


def one_prompt_rows(cases: list[ed.Case], recs: list[dict[str, Any]]) -> dict[int, dict[str, Any]]:
    out = {}
    for c in cases:
        runs = [r for r in recs if r["arm"] == "one_prompt" and r["case_id"] == c.case_id]
        scored = [ed.score_final(r, c.expected.final) for r in runs]
        out[c.case_id] = {"oks": [s[0] for s in scored], "why": [s[1] for s in scored],
                          "moves": [r.get("move") for r in runs]}
    return out


def scored(arm: str) -> dict[str, Any]:
    """The current set's per-case results for the full system (`arm`), the one prompt, the rules and the market."""
    key, cases, key_sha = ed.load_key()
    recs = [r for r in ed.latest([r for r in ed.done() if r.get("key_sha256") == key_sha]) if not ed.infra_failure(r)]
    rules = ed.rule_rows(cases)
    s = ed.score_all(cases, recs, rules)
    one = one_prompt_rows(cases, recs)
    need = ed.THRESHOLDS["majority"]
    rows = []
    for r in s["rows"]:
        a = r[f"{arm}_sonnet"]
        rows.append({"case_id": r["case_id"], "slug": r["slug"], "key": r["key_final"], "agents": ed.majority(a["oks"], need),
                     "agents_runs": a, "one_prompt": ed.majority(one[r["case_id"]]["oks"], need),
                     "one_prompt_runs": one[r["case_id"]], "rules": r["rule_ok"], "market": r["market_ok"],
                     "break_empty": r["break_empty_sonnet"], "break_swap": r["break_swap_sonnet"],
                     "context": r["context_sonnet"], "rule_context": r["rule_ctx_ok"]})
    return {"key": key, "sha": key_sha, "cases": cases, "recs": recs, "rows": rows, "summary": s["summary"]}


def report() -> None:
    with held_out():
        d = scored("pipeline")
        rows, meta = d["rows"], d["key"]["meta"]
        n = {k: sum(r[k] for r in rows) for k in ("agents", "one_prompt", "rules", "market")}
        v = ed.verdict(n["agents"], n["rules"])
        empty = sum(any(r["break_empty"]["oks"]) for r in rows)
        swap = sum(any(r["break_swap"]["oks"]) for r in rows)
        ctx = sum(ed.majority(r["context"]["checked_oks"], 2) for r in rows)
        raw = sum(ed.majority(r["context"]["raw_oks"], 2) for r in rows)
        versions = sorted({str(r.get("code_version")) for r in d["recs"]})
        print(f"HELD-OUT DECISION TEST (set 2)  key sha256 {d['sha'][:16]}  by {meta['cases_and_answers_written_by']}"
              f"  reviewed by {meta['reviewed_by']}  locked {meta['locked_at_utc']}  code {', '.join(versions)}")
        print(f"  runs scored {len(d['recs'])}; spent ${ed.spent(d['recs']):.2f}")
        print(f"\n  PRIMARY (full system, Sonnet, majority of 3): {n['agents']}/10; rules {n['rules']}/10; doing nothing"
              f" {n['market']}/10; one prompt {n['one_prompt']}/10  ->  {'PASS' if v['pass'] else 'FAIL'} (needs {v['needs']})")
        print(f"  all 3 runs right: {d['summary']['all_three_right']}/10")
        print(f"  break-it: no documents {empty}/10 (drop {n['agents'] - empty}; pre-set at least"
              f" {THRESHOLDS2['min_break_empty_drop']}), documents on the wrong team {swap}/10")
        print(f"  context_analyst alone after the check {ctx}/10 (before {raw}/10); rule R-context"
              f" {sum(r['rule_context'] for r in rows)}/10")
        print("\n  case  slug                        key      market rule  one prompt(3)      system(3)         empty  swap   context(3)")
        for r in rows:
            lo, hi, _flip = r["key"]
            ok = {True: "ok", False: "--"}
            print(f"  {r['case_id']:>4}  {r['slug'][:26]:<26}  {lo:+d}..{hi:+d}  {ok[r['market']]:<6} {ok[r['rules']]:<5}"
                  f" {sum(r['one_prompt_runs']['oks'])}/{len(r['one_prompt_runs']['oks'])} {r['one_prompt_runs']['moves']!s:<13}"
                  f" {sum(r['agents_runs']['oks'])}/{len(r['agents_runs']['oks'])} {r['agents_runs']['moves']!s:<13}"
                  f" {r['break_empty']['moves']!s:<6} {r['break_swap']['moves']!s:<6}"
                  f" {sum(r['context']['checked_oks'])}/{len(r['context']['checked_oks'])}")
        print("\n  players kept by the check (context_analyst, per run):")
        for r in rows:
            print(f"    case {r['case_id']}: {r['context']['kept']}")
        print("\n  misses:")
        for r in rows:
            for name, runs in (("system", r["agents_runs"]), ("one prompt", r["one_prompt_runs"]), ("context", r["context"])):
                for i, why in enumerate(runs["why"]):
                    if why:
                        print(f"    case {r['case_id']} {name} run {i + 1}: {'; '.join(why)}")
        (OUT2 / "report.json").write_text(json.dumps({"totals": n, "verdict": v, "break_empty": empty, "break_swap": swap,
                                                      "context": [raw, ctx], "rows": rows}, indent=1, default=str),
                                          encoding="utf-8")


def paired(rows: list[dict[str, Any]], a: str, b: str) -> tuple[int, int, float]:
    """(cases only a got right, cases only b got right, two-sided sign test p)."""
    from model.edge_hunts import sign_test

    wins = sum(r[a] and not r[b] for r in rows)
    losses = sum(r[b] and not r[a] for r in rows)
    return wins, losses, sign_test(wins, losses)


def combined() -> None:
    """Both sets together, on the fixed code: set 1's re-test arm (R14) and set 2."""
    with _set1():
        one = scored("pipeline_after_fix")
    with held_out():
        two = scored("pipeline")
    rows = one["rows"] + two["rows"]
    print("BOTH SETS ON THE FIXED CODE (full system = majority of 3 Sonnet runs)")
    for label, rs in (("set 1", one["rows"]), ("set 2", two["rows"]), ("both", rows)):
        print(f"  {label:<6} n={len(rs):>2}  system {sum(r['agents'] for r in rs)}  one prompt {sum(r['one_prompt'] for r in rs)}"
              f"  rules {sum(r['rules'] for r in rs)}  doing nothing {sum(r['market'] for r in rs)}")
    for b in ("one_prompt", "rules", "market"):
        w, x, p = paired(rows, "agents", b)
        print(f"  system vs {b}: only the system right {w}, only {b} right {x}, same {len(rows) - w - x}; sign test p = {p:.3f}")
    for name, key in (("system", "agents_runs"), ("one prompt", "one_prompt_runs")):
        oks = [o for r in rows for o in r[key]["oks"]]
        print(f"  {name}: single runs right {sum(oks)}/{len(oks)}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["brief", "codex", "second", "revise", "lock", "rules", "run", "report", "combined"])
    ap.add_argument("--only", choices=["one-prompt"], default=None)
    args = ap.parse_args()
    if os.environ.get("ANTHROPIC_API_KEY") == "":
        del os.environ["ANTHROPIC_API_KEY"]  # an empty key would hide the Claude login
    DOCS2.mkdir(parents=True, exist_ok=True)
    OUT2.mkdir(parents=True, exist_ok=True)
    if args.cmd == "run":
        run(args.only)
        return
    if args.cmd in ("report", "combined"):
        {"report": report, "combined": combined}[args.cmd]()
        return
    with held_out():
        if args.cmd == "brief":
            write_brief()
            print(f"wrote {ed.BRIEF} and {ed.SCHEMA_FILE}")
        elif args.cmd == "codex":
            run_ = ed.run_codex()
            print(json.dumps({k: v for k, v in run_.items() if k != "stderr_tail"}, indent=1))
            out = ed.CodexOutput.model_validate(json.loads(ed.CODEX_OUT.read_text(encoding="utf-8")))
            print("problems:", ed.check_answer(out, ed.load_games()) + check_balance(out))
        elif args.cmd == "second":
            run_second()
        elif args.cmd == "revise":
            run_revise()
        elif args.cmd == "lock":
            print(f"locked {ed.KEY}: sha256 {lock()}")
        else:
            _key, cases, _sha = ed.load_key()
            for cid, r in ed.rule_rows(cases).items():
                c = cases[cid - 1]
                print(f"  case {cid}: rule move {r['rule_final']['move']:+d} {ed.score_final(r['rule_final'], c.expected.final)},"
                      f" market {ed.score_final(r['market_final'], c.expected.final)}")


if __name__ == "__main__":
    main()
