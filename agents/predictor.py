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

from agents.decision_log import DecisionLog
from agents.orchestrator import (
    SUBAGENTS,
    collect,
    get_model,
    get_subagents,
    logging_hooks,
    mcp_config,
)
from agents.predictions import DraftSlate, build_predictions, store_predictions
from contracts.agents import DISCLAIMER
from contracts.prediction import Prediction
from data.db import connect, init_schema

PREDICTOR_TOOLS = [
    "Agent",
    "mcp__model__predict_slate",
    "mcp__model__get_data_freshness",
    "mcp__memory__recall_lessons",
    "mcp__memory__get_track_record",
    "mcp__memory__get_past_picks",
]

# data.refresh steps that run before games are picked: results, injuries and news in, prices in, the
# previous picks graded and lessons written, and the pre-kickoff market snapshot taken.
WEEKLY_STEPS = ["nflverse", "injuries", "injury_load", "news", "odds", "kalshi", "polymarket",
                "grade_predictions", "lessons", "snapshot"]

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

What the tools give you:
- predict_slate: the MARKET BASELINE for every game: the favourite (market_side), market_p (sportsbook
  consensus, else exchanges, else the model), base_confidence, the cap on what the evidence allows
  (confidence_cap) and each source's own probability. The market is the best single estimate we have:
  where our model disagrees with it, history says the market is right. Start from it.
- get_data_freshness: how old the sportsbook prices, exchange quotes, injury reports, news and results are.
  Code lowers confidence_cap when the prices are stale (odds_stale); you report the rest.
- exchange_analyst: Kalshi and Polymarket win probabilities, how liquid they are, and whether they
  disagree with the sportsbooks. A second, independent market: weigh it, ignore an unusable quote.
- context_analyst: injury reports and news. stats_analyst: rest days and recent form. market_analyst:
  sportsbook prices and line movement. You cannot call their tools; delegate in parallel.
- memory: recall_lessons (what past results taught us), get_track_record (how picks did, by week and by
  confidence level, against the market baseline) and get_past_picks (your earlier picks with the
  reasoning you wrote and the result).

Steps:
1. Call predict_slate once for the week you are given. It returns a row for every game. Then call
   get_data_freshness for the same week. If odds_stale is true or a source is missing or stale, name it in
   the summary as a week-level limit, with its age; the caps already reflect stale prices, so do not argue
   past them.
2. Review first. Call recall_lessons, get_track_record and get_past_picks (only_misses=true). Say in
   `review` what last week's results taught you and exactly what you will do differently (for example
   "my 7+ picks hit 55% against 80% implied, so I cap strong favourites at 6"). Follow every active
   lesson. If n_graded is 0, say memory is still empty. Groups under 8 games are noise.
3. You MUST delegate (Agent tool) once to exchange_analyst and once to context_analyst, each with every
   game_id (or the season and week) in a single request, before you decide any pick. You cannot call their
   tools yourself: a direct call is refused. Use stats_analyst or market_analyst only where a pick turns on
   rest, form or a moving line.
4. Return one entry per game_id you were asked to pick (the whole week if none were named), none missing. For each:
   - pick_side: home or away. Default to market_side. Pick the other team only when a retrieved document
     states something decisive (for example the favourite's starting quarterback is Out) or a lesson says
     to; expect to do this rarely.
   - confidence (1-10, at most confidence_cap): start from base_confidence. Move it down when the
     exchanges disagree with the books, a key starter is out, or lessons show we are overconfident at that
     level; move it up only when books, exchanges and context all agree and lessons show we are
     underconfident. Never go above confidence_cap.
   - factors: one short item per data point you used (for example "books 62% / kalshi 66%", "QB out
     (inj-12)", "lesson auto:band:high (7-10)"). REQUIRED whenever you pick against the market or set a
     confidence different from base_confidence.
   - reasoning: at most two sentences: the market view, then what you added.
   - context_doc_ids: the doc_ids you relied on.
Rules:
- Every number you write must come from a tool result in this conversation. Copy, never compute.
- Tool arguments go under a "request" key.
- result_source 'fixture' means synthetic data (say so); 'cache' means real stored data.
- summary: how many games, your three most confident picks, the toss-ups, and any week-level limit (games
  with no market yet, a stale line, a thin market).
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
    db_path: str | None, season: int, week: int, slate: str = "all", now: datetime | None = None
) -> list[str]:
    """Games to pick now: not final, not kicked off, no pre-kickoff pick yet; for the early slate only
    those kicking off before the Sunday cutoff."""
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
            and (slate != "early" or kickoff < cutoff)]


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
    notes += [f"{agent} was not consulted in this run" for agent in missing_specialists(db_path, run_id)]
    return PredictionRun(run_id, season, week, draft.summary, draft.review, stored,
                         list(draft.caveats) + notes)


def missing_specialists(db_path: str | None, run_id: str) -> list[str]:
    """Specialists the run was told to use (exchanges, context) that made no successful tool call."""
    conn = connect(db_path, read_only=True)
    try:
        used = {r[0] for r in conn.execute(
            "SELECT DISTINCT agent FROM tool_calls WHERE run_id = ? AND error IS NULL", [run_id]).fetchall()}
    finally:
        conn.close()
    return [a for a in ("exchange_analyst", "context_analyst") if a not in used]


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
                        first_season: int | None = None) -> tuple[list[PredictionRun], list[str]]:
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
        ids = eligible_games(db_path, s, w, slate)
        if not ids:
            print(f"season {s} week {w} ({slate} slate): no game left to pick (all picked, started or final).")
            continue
        print(f"season {s} week {w} ({slate} slate): picking {len(ids)} games")
        run = await predict_week(s, w, db_path, only=ids)
        print(format_run(run))
        runs.append(run)
    if not targets:
        print("No upcoming games to pick.")
    return runs, failures


def main() -> None:
    from dotenv import load_dotenv

    load_dotenv(".env")
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--season", type=int, default=None)
    ap.add_argument("--weeks", type=int, nargs="+", default=None)
    ap.add_argument("--slate", choices=["early", "all"], default="all",
                    help="early: only games before Sunday's inactives; all: every game still unpicked")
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
    if bool(args.season) != bool(args.weeks):
        raise SystemExit("give both --season and --weeks, or neither")
    _runs, failures = asyncio.run(predict_weeks(
        args.season, args.weeks, args.db, refresh=not args.no_refresh, slate=args.slate,
        first_season=args.from_season))
    if failures:  # the picks above still stand; a red scheduled run tells you the data was incomplete
        raise SystemExit("\n".join([f"{len(failures)} refresh step(s) failed:", *failures]))


if __name__ == "__main__":
    main()
