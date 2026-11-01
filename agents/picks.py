"""Turn the model's draft picks into validated, guardrail-checked, stored Picks.

The LLM supplies only what it read from tools (game, market, side, line, price, estimate_p, fair_p)
plus reasoning. Code computes edge and EV, attaches trace_call_ids by finding the logged calls
whose results contain those numbers, and drops anything that fails Pick validation or the guardrail.
"""
from __future__ import annotations

import json
import uuid
from datetime import UTC, datetime

from pydantic import BaseModel, Field, ValidationError

from agents.guardrail import ABS_TOL, check_pick, load_run_calls, numbers_in
from contracts.agents import OrchestratorAnswer
from contracts.odds import expected_value
from contracts.pick import Pick
from data.db import connect, init_schema

DEFAULT_THRESHOLD = 0.03


class DraftPick(BaseModel):
    game_id: str
    market: str
    side: str
    line: float | None = None
    price_american: int
    estimate_p: float  # the system's probability for the picked side (scan_slate `estimate_p`)
    fair_p: float  # no-vig probability of the picked side
    reasoning: str
    context_doc_ids: list[str] = Field(default_factory=list)  # doc_ids from context tools


class DraftAnswer(BaseModel):
    summary: str
    picks: list[DraftPick] = Field(default_factory=list)
    caveats: list[str] = Field(default_factory=list)


def _has(numbers: list[float], value: float) -> bool:
    return any(abs(n - value) <= ABS_TOL or abs((1 - n) - value) <= ABS_TOL for n in numbers)


def _trace(draft: DraftPick, calls: dict[str, dict]) -> list[str]:
    """Successful calls that carry one of the pick's numbers.

    estimate_p and price must come from a call that names the game. fair_p may come from any call:
    it is usually the output of the odds math tool (`implied_prob`), which takes prices, not games.
    """
    ids = []
    for cid, c in calls.items():
        if c["error"]:
            continue
        nums = numbers_in(c["result"])
        about_game = draft.game_id in c["result"]
        if _has(nums, draft.fair_p) or (
            about_game and (_has(nums, draft.estimate_p) or _has(nums, draft.price_american))
        ):
            ids.append(cid)
    return ids


def _retrieved(doc_id: str, calls: dict[str, dict]) -> bool:
    """A cited document must appear in a successful tool result of this run."""
    return any(not c["error"] and doc_id in c["result"] for c in calls.values())


def build_picks(
    answer: DraftAnswer,
    run_id: str,
    db_path: str | None,
    model_version: str = "elo_v1",
    threshold: float = DEFAULT_THRESHOLD,
    is_synthetic: bool = False,
) -> tuple[list[Pick], list[str]]:
    """Returns (accepted picks sorted best EV first, rejection reasons)."""
    calls = load_run_calls(db_path, run_id)
    accepted, rejected = [], []
    for d in answer.picks:
        try:
            pick = Pick(
                run_id=run_id, game_id=d.game_id, market=d.market, side=d.side, line=d.line,
                price_american=d.price_american, model_p=d.estimate_p, fair_p=d.fair_p,
                edge=d.estimate_p - d.fair_p, ev=expected_value(d.estimate_p, d.price_american),
                threshold=threshold, reasoning=d.reasoning, trace_call_ids=_trace(d, calls) or [""],
                context_doc_ids=[i for i in d.context_doc_ids if _retrieved(i, calls)],
                model_version=model_version, created_at=datetime.now(UTC).replace(tzinfo=None),
                is_synthetic=is_synthetic,
            )
        except (ValidationError, ValueError) as exc:
            rejected.append(f"{d.game_id} {d.market} {d.side}: {exc.errors()[0]['msg'] if isinstance(exc, ValidationError) else exc}")
            continue
        verdict = check_pick(pick, calls)
        if verdict.ok:
            accepted.append(pick.model_copy(update={"pick_id": uuid.uuid4().hex[:12]}))
        else:
            rejected.append(f"{d.game_id} {d.market} {d.side}: " + "; ".join(verdict.problems))
    accepted.sort(key=lambda p: p.ev, reverse=True)
    return accepted, rejected


def store_picks(picks: list[Pick], db_path: str | None) -> None:
    conn = connect(db_path)
    try:
        init_schema(conn)
        for p in picks:
            conn.execute(
                "INSERT INTO picks (pick_id, run_id, game_id, market, side, line, price_american,"
                " model_p, fair_p, edge, ev, threshold, reasoning, context_doc_ids, trace_call_ids,"
                " model_version, created_at, is_synthetic) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    p.pick_id, p.run_id, p.game_id, str(p.market), str(p.side), p.line,
                    p.price_american, p.model_p, p.fair_p, p.edge, p.ev, p.threshold, p.reasoning,
                    json.dumps(p.context_doc_ids), json.dumps(p.trace_call_ids), p.model_version,
                    p.created_at, p.is_synthetic,
                ],
            )
    finally:
        conn.close()


def to_answer(question: str, run_id: str, draft: DraftAnswer, picks: list[Pick],
              rejected: list[str]) -> OrchestratorAnswer:
    caveats = list(draft.caveats) + [f"Dropped by guardrail: {r}" for r in rejected]
    return OrchestratorAnswer(
        run_id=run_id, question=question, picks=picks, summary=draft.summary, caveats=caveats,
    )
