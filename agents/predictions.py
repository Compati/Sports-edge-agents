"""Turn the agent's draft week of picks into validated, stored Predictions.

The agent chooses, per game, the winner and its own confidence (1-10) and says which data points it
used. Every number around that is copied by code from the run's own `predict_slate` tool result, which
is also the trace: the market baseline, each source's probability, the baseline confidence. So a stored
prediction never carries a number the tools did not return, and a game the agent skipped is still
predicted from the market baseline: every game of the week gets a pick.
"""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from agents.analysis import (
    assess,
    candidates_from_calls,
    flip_justified,
    move_backing,
    raise_blockers,
)
from agents.guardrail import load_run_calls
from agents.picks import _retrieved, _rows
from contracts.confidence import LEVELS
from contracts.prediction import Prediction
from contracts.verdict import ContextVerdict, GameAnalysis, Objection
from data.db import connect, init_schema


class DraftPrediction(BaseModel):
    game_id: str
    pick_side: Literal["home", "away"]  # the team you pick to win
    confidence: int = Field(ge=1, le=LEVELS)  # your confidence in the pick, 1-10 (see the scale in the prompt)
    # The data points behind the pick, one short item each, e.g. "books 62% / kalshi 66%", "QB out (inj-12)",
    # "lesson auto:band:high (7-10)". REQUIRED whenever you pick against the market or move the
    # confidence away from base_confidence.
    factors: list[str] = Field(default_factory=list)
    reasoning: str  # at most two sentences
    context_doc_ids: list[str] = Field(default_factory=list)  # doc_ids from context tools
    # context_analyst's verdict for this game, copied as returned (omit when it returned none for the game).
    context_verdict: ContextVerdict | None = None
    # Every objection skeptic raised for this game, copied as returned, each with your ruling in `accepted` and
    # `response`. Omit nothing: rejected objections are recorded too.
    objections: list[Objection] = Field(default_factory=list)


class DraftSlate(BaseModel):
    review: str = ""  # what last week's results taught you, and what you changed because of it
    summary: str
    predictions: list[DraftPrediction] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


BASELINE_NOTE = "No analyst note for this game; the market baseline pick stands."


def slate_rows(calls: dict[str, dict], season: int, week: int) -> dict[str, tuple[str, dict, str]]:
    """game_id -> (call_id, predict_slate row, model_version) from the run's successful predict_slate
    calls (the latest call wins when a game appears twice)."""
    found: dict[str, tuple[str, dict, str]] = {}
    for cid, c in calls.items():
        if c["error"] or c["tool"] != "mcp__model__predict_slate":
            continue
        for node in _rows(c["result"]):
            if node.get("season") == season and node.get("week") == week and "rows" in node:
                for row in node["rows"]:
                    if isinstance(row, dict) and "game_id" in row:
                        found[row["game_id"]] = (cid, row, node.get("model_version", "unknown"))
    return found


def _home(row: dict, key: str) -> float | None:
    """A row probability (for market_side) as a home probability."""
    p = row.get(key)
    if p is None:
        return None
    return p if row["market_side"] == "home" else 1 - p


def build_predictions(
    draft: DraftSlate, run_id: str, db_path: str | None, season: int, week: int,
    is_synthetic: bool = False, only: set[str] | None = None,
) -> tuple[list[Prediction], list[str]]:
    """Returns (one prediction per game the tool returned, notes about anything adjusted or dropped).
    With `only`, just those games are predicted (a partial-week run) and the rest are ignored."""
    calls = load_run_calls(db_path, run_id)
    rows = slate_rows(calls, season, week)
    if not rows:
        return [], ["No successful predict_slate call for this week: nothing to predict from."]
    notes: list[str] = []
    if only is not None:
        notes += [f"{gid}: asked for but not in the predict_slate result" for gid in sorted(only - set(rows))]
        rows = {gid: v for gid, v in rows.items() if gid in only}
    drafts: dict[str, DraftPrediction] = {}
    for d in draft.predictions:
        if d.game_id not in rows:
            notes.append(f"{d.game_id}: not in the predict_slate result, ignored")
        elif d.game_id in drafts:
            notes.append(f"{d.game_id}: written twice, kept the first")
        else:
            drafts[d.game_id] = d
    now = datetime.now(UTC).replace(tzinfo=None)
    out: list[Prediction] = []
    for gid, (cid, row, version) in rows.items():
        d = drafts.get(gid)
        base, cap, market_side = row["base_confidence"], row["confidence_cap"], row["market_side"]
        side, conf = market_side, base
        factors = [f.strip() for f in (d.factors if d else []) if f.strip()]
        cited = [i for i in (d.context_doc_ids if d else []) if _retrieved(i, calls)]
        if d:
            side, conf = d.pick_side, d.confidence
            if conf > cap:
                notes.append(f"{gid}: confidence {conf} is more than the evidence allows, limited to {cap}")
                conf = cap
            verdict, objs = assess(d.context_verdict, d.objections, calls)
            if side != market_side and not flip_justified(verdict, objs):
                notes.append(f"{gid}: picked against the market without a verified verdict that allows it or an "
                             "accepted, grounded, high-severity objection; the baseline pick stands")
                side, conf = market_side, base
            if conf > base and (blockers := raise_blockers(verdict, objs, market_side)):
                notes.append(f"{gid}: confidence {conf} is above the baseline {base} but "
                             f"{' and '.join(blockers)}; held at {base}")
                conf = base
            if (side != market_side or conf != base) and not factors:
                notes.append(f"{gid}: departed from the market baseline without stating factors; "
                             "the baseline pick stands")
                side, conf = market_side, base
            if len(cited) < len(d.context_doc_ids):
                notes.append(f"{gid}: dropped cited documents that no tool returned")
        team = row["market_team"] if side == market_side else (
            row["away_team"] if market_side == "home" else row["home_team"])
        try:
            out.append(Prediction(
                run_id=run_id, game_id=gid, season=season, week=week, kickoff=_naive(row.get("kickoff")),
                pick_side=side, pick_team=team, confidence=conf, market_side=market_side,
                base_confidence=base, basis=row["basis"], market_home_p=_home(row, "market_p"),
                book_home_p=_home(row, "book_p"), exchange_home_p=_home(row, "exchange_p"),
                kalshi_home_p=_home(row, "kalshi_p"), polymarket_home_p=_home(row, "polymarket_p"),
                model_home_p=_home(row, "model_p"), n_books=row.get("n_books", 0),
                flags=row.get("flags", []), factors=factors,
                reasoning=d.reasoning.strip() if d and d.reasoning.strip() else BASELINE_NOTE,
                context_doc_ids=cited, trace_call_ids=[cid], source="agent" if d else "baseline",
                model_version=version, created_at=now, is_synthetic=is_synthetic))
        except (ValidationError, ValueError) as exc:
            notes.append(f"{gid}: {exc.errors()[0]['msg'] if isinstance(exc, ValidationError) else exc}")
    return out, notes


def build_analysis(
    draft: DraftSlate, predictions: list[Prediction], run_id: str, db_path: str | None,
    is_synthetic: bool = False,
) -> list[GameAnalysis]:
    """The checked record behind each stored prediction (call after store_predictions, which assigns the ids)."""
    calls = load_run_calls(db_path, run_id)
    drafts = {d.game_id: d for d in draft.predictions}
    candidates = candidates_from_calls(calls)
    skeptic_ran = any(c.get("agent") == "skeptic" and not c["error"] for c in calls.values())
    now = datetime.now(UTC).replace(tzinfo=None)
    out = []
    for p in predictions:
        d = drafts.get(p.game_id)
        verdict, objs = assess(d.context_verdict, d.objections, calls) if d else (None, [])
        reasons = candidates.get(p.game_id, [])
        # Per game: the skeptic ran and the game was one the code sent it, or it returned an objection for the game.
        consulted = (skeptic_ran and bool(reasons)) or bool(objs)
        backing = "none" if p.source != "agent" else move_backing(
            p.confidence, p.base_confidence, p.flipped, verdict, objs, p.factors, calls)
        out.append(GameAnalysis(
            prediction_id=p.prediction_id or "", run_id=run_id, game_id=p.game_id, season=p.season, week=p.week,
            context_verdict=verdict, objections=objs, skeptic_candidate=bool(reasons), candidate_reasons=reasons,
            skeptic_consulted=consulted, move_backing=backing, created_at=now, is_synthetic=is_synthetic))
    return out


def store_analysis(analyses: list[GameAnalysis], db_path: str | None) -> int:
    conn = connect(db_path)
    try:
        init_schema(conn)
        for a in analyses:
            conn.execute(
                "INSERT INTO game_analysis (analysis_id, prediction_id, run_id, game_id, season, week, context_verdict,"
                " objections, skeptic_candidate, candidate_reasons, skeptic_consulted, created_at, is_synthetic,"
                " move_backing) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [uuid.uuid4().hex[:12], a.prediction_id, a.run_id, a.game_id, a.season, a.week,
                 json.dumps(a.context_verdict) if a.context_verdict is not None else None, json.dumps(a.objections),
                 a.skeptic_candidate, json.dumps(a.candidate_reasons), a.skeptic_consulted, a.created_at,
                 a.is_synthetic, a.move_backing])
    finally:
        conn.close()
    return len(analyses)


def _naive(value: str | datetime | None) -> datetime | None:
    if value is None or isinstance(value, datetime):
        return value
    return datetime.fromisoformat(value).astimezone(UTC).replace(tzinfo=None)


def store_predictions(predictions: list[Prediction], db_path: str | None) -> list[Prediction]:
    """Insert and return the predictions with their ids."""
    stored = []
    conn = connect(db_path)
    try:
        init_schema(conn)
        for p in predictions:
            p = p.model_copy(update={"prediction_id": uuid.uuid4().hex[:12]})
            conn.execute(
                "INSERT INTO game_predictions (prediction_id, run_id, game_id, season, week, kickoff,"
                " pick_side, pick_team, confidence, market_side, base_confidence, basis, market_home_p,"
                " book_home_p, exchange_home_p, kalshi_home_p, polymarket_home_p, model_home_p, n_books,"
                " flags, factors, reasoning, context_doc_ids, trace_call_ids, source, model_version,"
                " created_at, is_synthetic) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [p.prediction_id, p.run_id, p.game_id, p.season, p.week, p.kickoff, p.pick_side,
                 p.pick_team, p.confidence, p.market_side, p.base_confidence, p.basis, p.market_home_p,
                 p.book_home_p, p.exchange_home_p, p.kalshi_home_p, p.polymarket_home_p, p.model_home_p,
                 p.n_books, json.dumps(p.flags), json.dumps(p.factors), p.reasoning,
                 json.dumps(p.context_doc_ids), json.dumps(p.trace_call_ids), p.source, p.model_version,
                 p.created_at, p.is_synthetic])
            stored.append(p)
    finally:
        conn.close()
    return stored
