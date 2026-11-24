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
from contracts.tiers import FLOOR, RANK, Tier, tier_for
from contracts.types import Side
from data.db import connect, init_schema


class DraftPick(BaseModel):
    game_id: str
    market: str
    side: Side  # typed so the model must answer home/away; free text ("NO (away)") dropped every pick
    line: float | None = None
    price_american: int
    estimate_p: float  # the system's probability for the picked side (scan_slate `estimate_p`)
    fair_p: float  # no-vig probability of the picked side
    tier: Tier  # copied from the scan_slate row; code never lets it exceed what the EV supports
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


def _rows(node):
    """Every dict inside a tool result; strings that hold JSON (MCP text blocks) are opened."""
    for _ in range(3):  # results are JSON text, sometimes JSON-encoded twice
        if not isinstance(node, str):
            break
        try:
            node = json.loads(node)
        except ValueError:
            return
    if isinstance(node, dict):
        yield node
        node = list(node.values())
    if isinstance(node, list):
        for item in node:
            yield from _rows(item)


def _tier_in_results(draft: DraftPick, calls: dict[str, dict]) -> bool:
    """The claimed tier must be on a scan row for this game and side in a successful tool result."""
    for c in calls.values():
        if c["error"] or draft.game_id not in c["result"]:
            continue
        for row in _rows(c["result"]):
            if (row.get("game_id") == draft.game_id and row.get("side") == draft.side
                    and row.get("tier") == draft.tier):
                return True
    return False


def _retrieved(doc_id: str, calls: dict[str, dict]) -> bool:
    """A cited document must appear in a successful tool result of this run."""
    return any(not c["error"] and doc_id in c["result"] for c in calls.values())


def build_picks(
    answer: DraftAnswer,
    run_id: str,
    db_path: str | None,
    model_version: str = "elo_v1",
    is_synthetic: bool = False,
) -> tuple[list[Pick], list[str]]:
    """Returns (accepted picks sorted best EV first, rejection reasons)."""
    calls = load_run_calls(db_path, run_id)
    accepted, rejected = [], []
    for d in answer.picks:
        ev = expected_value(d.estimate_p, d.price_american)
        # A tier can be claimed lower than the EV supports (thin consensus) but never higher.
        ev_tier = tier_for(ev, n_books=99)
        if ev_tier is None or RANK[d.tier] > RANK[ev_tier]:
            rejected.append(f"{d.game_id} {d.market} {d.side}: EV {ev:+.1%} does not support a "
                            f"{d.tier} pick")
            continue
        if not _tier_in_results(d, calls):
            rejected.append(f"{d.game_id} {d.market} {d.side}: tier '{d.tier}' does not appear in "
                            "any tool result for this game")
            continue
        try:
            pick = Pick(
                run_id=run_id, game_id=d.game_id, market=d.market, side=d.side, line=d.line,
                price_american=d.price_american, model_p=d.estimate_p, fair_p=d.fair_p,
                edge=d.estimate_p - d.fair_p, ev=ev,
                threshold=FLOOR[d.tier], tier=d.tier, reasoning=d.reasoning, trace_call_ids=_trace(d, calls) or [""],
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
    accepted.sort(key=lambda p: (-RANK[p.tier], -p.ev))
    return accepted, rejected


def store_picks(picks: list[Pick], db_path: str | None) -> None:
    conn = connect(db_path)
    try:
        init_schema(conn)
        for p in picks:
            conn.execute(
                "INSERT INTO picks (pick_id, run_id, game_id, market, side, line, price_american,"
                " model_p, fair_p, edge, ev, threshold, tier, reasoning, context_doc_ids, trace_call_ids,"
                " model_version, created_at, is_synthetic) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                [
                    p.pick_id, p.run_id, p.game_id, str(p.market), str(p.side), p.line,
                    p.price_american, p.model_p, p.fair_p, p.edge, p.ev, p.threshold, p.tier, p.reasoning,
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
