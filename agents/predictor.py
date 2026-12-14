"""The weekly pick cycle: predict every game of the week, grade it afterwards, learn for next week.

Run it twice a week, on a schedule (.github/workflows/weekly-picks.yml): Thursday midday for the early
slate (Thursday to the early Sunday kickoffs) and Sunday just after inactives for everything still unpicked.
Each run only picks games that have not kicked off and have no pre-kickoff pick yet, so runs never overlap
and a late or repeated run is harmless. Each run (it handles one week):
  1. refresh   nflverse (last week's results), sportsbook, Kalshi and Polymarket prices, then grade last
               week's picks and write lessons from the record (the `data.refresh` steps).
  2. predict   one multi-agent run: the orchestrator reads the market baseline for every game
               (`predict_slate`), the lessons, the track record and last week's graded picks (memory),
               has the specialists read injuries, rest, sportsbooks and the Kalshi / Polymarket
               exchanges, then picks a winner and a 1-10 confidence for EVERY game.
  3. store     code copies every number from the logged tool results, stores the picks, and gives any
               game the agent skipped the market baseline pick, so no game is left out.
After the games are final the next run grades them (`model.prediction_grading`) and `model.memory`
turns the results into the lessons the next week reads.

Run:  python -m agents.predictor                          (the next week, every game still unpicked)
      python -m agents.predictor --slate early            (only the games before Sunday's inactives)
      python -m agents.predictor --season 2026 --weeks 9  (a specific week)
"""
from __future__ import annotations

import argparse
import asyncio
import os
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

from claude_agent_sdk import ClaudeAgentOptions

from agents.analysis import candidates_from_calls, injection_notes
from agents.decision_log import DecisionLog
from agents.guardrail import load_run_calls
from agents.orchestrator import (
    SUBAGENTS,
    collect,
    explain_failure,
    get_model,
    get_subagents,
    logging_hooks,
    mcp_config,
)
from agents.predictions import (
    DraftSlate,
    build_analysis,
    build_predictions,
    store_analysis,
    store_predictions,
)
from contracts.agents import DISCLAIMER
from contracts.prediction import Prediction
from data.db import connect, init_schema

PREDICTOR_TOOLS = [
    "Agent",
    "mcp__model__predict_slate",
    "mcp__model__get_data_freshness",
    "mcp__model__get_game_evidence",
    "mcp__memory__recall_lessons",
    "mcp__memory__get_track_record",
    "mcp__memory__get_past_picks",
]

# data.refresh steps that run before games are picked: results, injuries and news in, prices in, the
# previous picks graded and lessons written, and the pre-kickoff market snapshot taken.
WEEKLY_STEPS = ["nflverse", "injuries", "injury_load", "news", "odds", "kalshi", "polymarket",
                "grade_predictions", "grade_lines", "lessons", "snapshot"]

# The early slate ends at this time on the Sunday of the week (16:00 UTC = 11:00 a.m. ET in November):
# before the 1 p.m. inactives, so it includes an early international game. Everything later waits for
# the Sunday run.
EARLY_CUTOFF_HOUR_UTC = 16

SYSTEM_PROMPT = f"""You are the analyst behind a market-anchored NFL game predictor, run at the start of
each week. You pick the winner of EVERY game of one week and give each pick a confidence from 1 to 10,
and you learn from how your earlier weeks were graded.

Confidence scale: level L means you think the picked team wins with probability 50+5(L-1) to 50+5L %,
so 1 is a coin flip (about 52%), 5 is about 72%, 9 is about 92%. You are graded on it: a right pick is
worth +confidence points, a wrong one -confidence, so a confident miss costs the most, and the hit rate
at each level is compared with that probability. Be honest, not bold.

What you have:
- predict_slate: the MARKET BASELINE for every game: the favourite (market_side), market_p (sportsbook
  consensus, else exchanges, else the model), base_confidence, the cap on what the evidence allows
  (confidence_cap) and each source's own probability. The market is the best single estimate we have:
  where our model disagrees with it, history says the market is right. Start from it.
- get_data_freshness: how old the sportsbook prices, exchange quotes, injury reports, news and results are.
  Code lowers confidence_cap when the prices are stale (odds_stale); you report the rest.
- get_game_evidence: one compact row per game: the baseline, every source (books, Kalshi, Polymarket, the
  model), the exchange gap, line movement since the first snapshot, both teams' rest days and last-4 record,
  and skeptic_candidate with candidate_reasons (set in code: something about the game is off). Prices,
  exchanges and form are all in it: you need no separate lookups.
- memory: recall_lessons (what past results taught us), get_track_record (how picks did, by week and by
  confidence level, against the market baseline) and get_past_picks (your earlier picks with the
  reasoning you wrote and the result).
- Two agents, reached with the Agent tool, judge what you cannot. context_analyst reads the injury reports
  and news (you cannot read documents) and returns a JSON verdict per game. skeptic argues AGAINST the market
  favourite on the games you send it, gathers its own evidence, and returns JSON objections that each cite
  evidence; it may find none. They disagree on purpose: you are the judge between them and the market.

Steps:
1. Call predict_slate once for the week you are given. It returns a row for every game. Then call
   get_data_freshness for the same week. If odds_stale is true or a source is missing or stale, name it in
   the summary as a week-level limit, with its age; the caps already reflect stale prices, so do not argue
   past them.
2. Review first. Call recall_lessons, get_track_record and get_past_picks (only_misses=true). Say in
   `review` what last week's results taught you and exactly what you will do differently (for example
   "my 7+ picks hit 55% against 80% implied, so I cap strong favourites at 6"). Follow every active
   lesson. If n_graded is 0, say memory is still empty. Groups under 8 games are noise.
3. Call get_game_evidence once for the games you are picking. Then delegate IN PARALLEL: (a) to
   context_analyst, once, with every game_id and each game's market_team (you MUST: a direct call to its tools
   is refused); (b) to skeptic, once, with the games whose skeptic_candidate is true, giving each one's
   market_team, market_p and candidate_reasons. Skip the skeptic only when no game is a candidate. Both reply
   with JSON.
4. Return one entry per game_id you were asked to pick (the whole week if none were named), none missing. For each:
   - pick_side: home or away. Default to market_side. You may pick the other team only when the verdict for that
     game says flip_plausible, or you accept a skeptic objection with severity high that cites evidence; without
     one of those the code keeps the baseline pick. Expect to flip rarely.
   - confidence (1-10, at most confidence_cap): start from base_confidence. Move it down for a verdict with a
     negative confidence_delta, objections you accept, exchanges that disagree with the books, a key starter
     out, or lessons that show we are overconfident at that level. Move it up only when books, exchanges and
     context all agree and lessons show we are underconfident. The code holds you at base_confidence when a
     verified verdict reports a major impact on the favourite or the skeptic raised a high-severity objection
     with evidence, so do not try to go above it then.
   - context_verdict: copy the verdict context_analyst returned for this game, exactly as returned (leave it out
     when it returned none for the game). Never edit or add to it.
   - objections: copy EVERY objection skeptic returned for this game exactly as returned and rule on each: set
     accepted (true or false) and response (one sentence on why). Accept an objection only when its evidence
     supports it and it should change the pick or the confidence; rejecting one is fine, say why. Leave the
     list empty when the skeptic returned none or you did not send the game.
   - factors: one short item per data point you used (for example "books 62% / kalshi 66%", "QB out
     (inj-12)", "lesson auto:band:high (7-10)"). REQUIRED whenever you pick against the market or set a
     confidence different from base_confidence.
   - reasoning: at most two sentences: the market view, then what you added.
   - context_doc_ids: the doc_ids you relied on.
Rules:
- Every number you write must come from a tool result in this conversation. Copy, never compute.
- Tool arguments go under a "request" key.
- result_source 'fixture' means synthetic data (say so); 'cache' means real stored data.
- summary: how many games, your three most confident picks, the toss-ups, how many objections you accepted
  and rejected, and any week-level limit (games with no market yet, a stale line, a thin market).
- This is a prediction, not betting advice: no stakes, no prices, no recommendation to bet.
- End the summary with: {DISCLAIMER}"""


@dataclass
class PredictionRun:
    run_id: str
    season: int
    week: int
    summary: str
    review: str = ""
    predictions: list[Prediction] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)  # caveats from the agent and from the guardrail


def upcoming_weeks(db_path: str | None, n: int = 1, now: datetime | None = None) -> list[tuple[int, int]]:
    """(season, week) of the next `n` weeks with a game that has not kicked off."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    conn = connect(db_path, read_only=True)
    try:
        return [(r[0], r[1]) for r in conn.execute(
            "SELECT DISTINCT season, week FROM games WHERE status <> 'final' AND NOT is_synthetic"
            " AND kickoff > ? ORDER BY season, week LIMIT ?", [now, n]).fetchall()]
    finally:
        conn.close()


def early_cutoff(kickoffs: list[datetime]) -> datetime:
    """End of the early slate: the Sunday on or after the week's first kickoff, at the cutoff hour."""
    first = min(kickoffs)
    sunday = first.date() + timedelta(days=(6 - first.weekday()) % 7)
    return datetime(sunday.year, sunday.month, sunday.day, EARLY_CUTOFF_HOUR_UTC)


def eligible_games(
    db_path: str | None, season: int, week: int, slate: str = "all", now: datetime | None = None,
    until: datetime | None = None,
) -> list[str]:
    """Games to pick now: not final, not kicked off, no pre-kickoff pick yet; for the early slate only
    those kicking off before the Sunday cutoff; with `until`, only those kicking off at or before it
    (one kickoff slate at a time, as the hourly gate asks)."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    conn = connect(db_path)
    try:
        init_schema(conn)
        games = conn.execute(
            "SELECT game_id, kickoff FROM games WHERE season = ? AND week = ? AND NOT is_synthetic"
            " AND kickoff IS NOT NULL ORDER BY kickoff, game_id", [season, week]).fetchall()
        open_ids = {r[0] for r in conn.execute(
            "SELECT game_id FROM games WHERE season = ? AND week = ? AND status <> 'final'"
            " AND kickoff > ?", [season, week, now]).fetchall()}
        picked = {r[0] for r in conn.execute(
            "SELECT DISTINCT game_id FROM game_predictions WHERE season = ? AND week = ?"
            " AND NOT is_synthetic AND created_at < kickoff", [season, week]).fetchall()}
    finally:
        conn.close()
    cutoff = early_cutoff([k for _, k in games]) if games else None
    return [gid for gid, kickoff in games if gid in open_ids and gid not in picked
            and (slate != "early" or kickoff < cutoff) and (until is None or kickoff <= until)]


def weekly_refresh(
    db_path: str | None, steps: list[str] | None = None, first_season: int | None = None
) -> list[str]:
    """Run the pre-pick `data.refresh` steps. A step that fails is reported, never fatal.
    `first_season` rebuilds history from that season (a fresh database, as in CI, needs 2018)."""
    from data.refresh import current_season, default_steps, run_steps

    wanted = steps or WEEKLY_STEPS
    season = current_season()
    chosen = [s for s in default_steps(db_path, season, first_season) if s[0] in wanted]
    return [f"{'ok  ' if r.ok else 'FAIL'} {r.name}: {r.detail}" for r in run_steps(chosen)]


async def predict_week(
    season: int, week: int, db_path: str | None = None, max_turns: int = 40,
    only: list[str] | None = None,
) -> PredictionRun:
    """One agent run for one week; the picks are checked against the log and stored. `only` limits the
    run to those game_ids (the rest of the week is ignored even though predict_slate returns it)."""
    db_path = db_path or os.environ.get("DB_PATH")
    conn = connect(db_path)
    try:
        init_schema(conn)  # older databases need the prediction and memory tables
    finally:
        conn.close()
    question = f"Pick the winner of every game of season {season} week {week}, with a confidence for each."
    if only is not None:
        question = (f"Pick the winner of ONLY these games of season {season} week {week}, with a confidence "
                    f"for each: {', '.join(only)}. predict_slate returns the whole week; ignore the other "
                    "games (they are picked in another run) and return exactly these game_ids.")
    log = DecisionLog(db_path)
    run_id = log.start_run(question)
    options = ClaudeAgentOptions(
        model=get_model(),
        system_prompt=SYSTEM_PROMPT,
        mcp_servers=mcp_config(db_path),
        agents=get_subagents(),
        allowed_tools=[*PREDICTOR_TOOLS, *(t for a in SUBAGENTS.values() for t in a.tools)],
        tools=["Agent"],
        max_turns=max_turns,
        output_format={"type": "json_schema", "schema": DraftSlate.model_json_schema()},
        hooks=logging_hooks(log, run_id, PREDICTOR_TOOLS),
    )
    structured, text, *_ = await collect(question, options, log, run_id)
    if structured is None:
        return PredictionRun(run_id, season, week, text or "No answer produced.",
                             notes=["No structured output; no picks were recorded."])
    draft = DraftSlate.model_validate(structured)
    preds, notes = build_predictions(draft, run_id, db_path, season, week, only=set(only) if only else None)
    stored = store_predictions(preds, db_path)
    analyses = build_analysis(draft, stored, run_id, db_path)
    store_analysis(analyses, db_path)
    notes += analysis_notes(analyses) + injection_notes(load_run_calls(db_path, run_id))
    notes += [f"{agent} was not consulted in this run" for agent in missing_specialists(db_path, run_id)]
    return PredictionRun(run_id, season, week, draft.summary, draft.review, stored,
                         list(draft.caveats) + notes)


def missing_specialists(db_path: str | None, run_id: str) -> list[str]:
    """Agents the run was told to use that made no successful tool call: context_analyst always, and the skeptic
    whenever get_game_evidence marked a game as a candidate."""
    calls = load_run_calls(db_path, run_id)
    used = {c["agent"] for c in calls.values() if not c["error"]}
    needed = ["context_analyst"] + (["skeptic"] if candidates_from_calls(calls) else [])
    return [a for a in needed if a not in used]


def analysis_notes(analyses: list) -> list[str]:
    """Plain-language notes on claims the code could not back (a visible record of an agent inventing something)."""
    unverified = [a.game_id for a in analyses if a.context_verdict and not a.context_verdict["verified"]]
    ungrounded = sum(1 for a in analyses for o in a.objections if not o["grounded"])
    accepted = sum(1 for a in analyses for o in a.objections if o["accepted"] and o["grounded"])
    notes = []
    if unverified:
        notes.append(f"context verdicts the documents did not back (reset to no effect): {', '.join(unverified)}")
    if ungrounded:
        notes.append(f"{ungrounded} skeptic objection(s) cited evidence that was not retrieved or called; they cannot count")
    if accepted:
        notes.append(f"{accepted} grounded skeptic objection(s) were accepted")
    return notes


def format_run(r: PredictionRun) -> str:
    lines = [f"[run {r.run_id}] season {r.season} week {r.week}: {len(r.predictions)} games", ""]
    if r.review:
        lines += ["REVIEW: " + r.review, ""]
    lines += [r.summary, ""]
    for p in sorted(r.predictions, key=lambda p: (p.kickoff or datetime.max, p.game_id)):
        mark = ""
        if p.flipped:
            mark = "  *AGAINST MARKET*"
        elif p.confidence != p.base_confidence:
            mark = f"  (market {p.base_confidence})"
        lines.append(f"{p.game_id:<16} {p.pick_team:<4} conf {p.confidence:>2}/10{mark}  "
                     f"[{p.basis} {p.market_home_p if p.market_side == 'home' else 1 - p.market_home_p:.0%}]"
                     f"  {p.reasoning}")
    lines += [f"! {n}" for n in r.notes]
    return "\n".join(lines)


async def predict_weeks(season: int | None, weeks: list[int] | None, db_path: str | None,
                        refresh: bool = True, slate: str = "all",
                        first_season: int | None = None,
                        until: datetime | None = None) -> tuple[list[PredictionRun], list[str]]:
    """Refresh, then pick. Returns (the runs, the refresh steps that failed)."""
    failures: list[str] = []
    if refresh:
        for line in weekly_refresh(db_path, first_season=first_season):
            print(f"refresh {line}")
            if line.startswith("FAIL"):
                failures.append(line)
    targets = [(season, w) for w in weeks] if season and weeks else upcoming_weeks(db_path)
    if len(targets) > 1:
        print("note: weeks picked in one sitting cannot learn from each other; run each week as it starts.")
    runs = []
    for s, w in targets:
        ids = eligible_games(db_path, s, w, slate, until=until)
        label = f"{slate} slate" + (f", kickoffs up to {until:%a %H:%M} UTC" if until else "")
        if not ids:
            print(f"season {s} week {w} ({label}): no game left to pick (all picked, started or final).")
            continue
        print(f"season {s} week {w} ({label}): picking {len(ids)} games")
        run = await predict_week(s, w, db_path, only=ids)
        print(format_run(run))
        runs.append(run)
    if not targets:
        print("No upcoming games to pick.")
    return runs, failures


def line_pass(db_path: str | None, slate: str, season: int | None = None,
              weeks: list[int] | None = None, until: datetime | None = None) -> list[str]:
    """The paper spread and total picks, after the moneyline picks are safely stored. A failure here is
    reported, never fatal to them."""
    from agents.line_picker import enabled, pick_lines

    if not enabled():
        return []
    try:
        for s, w in [(season, w) for w in weeks] if season and weeks else upcoming_weeks(db_path):
            print(asyncio.run(pick_lines(s, w, db_path, slate, until=until)))
    except Exception as exc:  # noqa: BLE001 - reported, and the moneyline picks stand
        return [f"FAIL line picks: {explain_failure(exc)}"]
    return []


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--season", type=int, default=None)
    ap.add_argument("--weeks", type=int, nargs="+", default=None)
    ap.add_argument("--slate", choices=["early", "all"], default="all",
                    help="early: only games before Sunday's inactives; all: every game still unpicked")
    ap.add_argument("--until", default=None, metavar="UTC_ISO",
                    help="only games kicking off at or before this UTC time, e.g. 2026-12-13T21:25 "
                         "(the hourly gate passes one kickoff slate at a time)")
    ap.add_argument("--from-season", type=int, default=None,
                    help="rebuild history from this season first (a fresh database needs 2018)")
    ap.add_argument("--no-refresh", action="store_true",
                    help="skip the results, price, grading and lesson refresh before picking")
    ap.add_argument("--model", default=None,
                    help="orchestrator model: alias (opus, sonnet, haiku) or full id; default env SEA_MODEL, else the built-in default")
    ap.add_argument("--subagent-model", default=None,
                    help="model for the specialist sub-agents; default env SEA_SUBAGENT_MODEL, else same as the orchestrator")
    args = ap.parse_args()
    if args.model:
        os.environ["SEA_MODEL"] = args.model
    if args.subagent_model:
        os.environ["SEA_SUBAGENT_MODEL"] = args.subagent_model
    until = datetime.fromisoformat(args.until) if args.until else None
    if bool(args.season) != bool(args.weeks):
        raise SystemExit("give both --season and --weeks, or neither")
    try:
        _runs, failures = asyncio.run(predict_weeks(
            args.season, args.weeks, args.db, refresh=not args.no_refresh, slate=args.slate,
            first_season=args.from_season, until=until))
    except Exception as exc:
        hint = explain_failure(exc)
        if hint != str(exc):  # a known cause (a missing key) ends the log with a plain sentence and exit code 1
            raise SystemExit(f"PICKER FAILED: {hint}") from exc
        raise
    failures += line_pass(args.db, args.slate, args.season, args.weeks, until=until)
    if failures:  # the picks above still stand; a red scheduled run tells you the data was incomplete
        raise SystemExit("\n".join([f"{len(failures)} refresh step(s) failed:", *failures]))


if __name__ == "__main__":
    main()
