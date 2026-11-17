"""What the two judging agents hand back, and the checked record that is stored.

`ContextVerdict` comes from context_analyst (what the injury reports and news mean for one game);
`Objection` comes from skeptic (a case against the market favourite) with the orchestrator's ruling on it.
Both are copied into the orchestrator's structured answer, then checked by code against the run's own tool
results (agents/analysis.py): an agent can say what it likes, but only claims that trace to a retrieved
document or a tool it really called can influence a prediction.
"""
from __future__ import annotations

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Impact = Literal["none", "minor", "major"]
PlayerStatus = Literal["out", "doubtful", "questionable", "returning", "other"]


class KeyPlayer(BaseModel):
    name: str  # exactly as the cited document writes it
    team: str
    position: str = ""
    status: PlayerStatus
    doc_id: str  # the retrieved document that names this player


class ContextVerdict(BaseModel):
    """context_analyst's judgment for one game. `confidence_delta` is for the MARKET FAVOURITE."""

    game_id: str | None = None
    home_impact: Impact = "none"
    away_impact: Impact = "none"
    key_players: list[KeyPlayer] = Field(default_factory=list)
    favours: Literal["home", "away", "neither"] = "neither"  # which team the news helps
    confidence_delta: int = Field(default=0, ge=-3, le=1)
    flip_plausible: bool = False  # true only when the favourite's starting QB is out and no backup is established
    unknowns: list[str] = Field(default_factory=list)  # what the documents could not tell
    doc_ids: list[str] = Field(default_factory=list)
    rationale: str = ""


ObjectionKind = Literal["injury", "market_gap", "form", "rest", "line_move", "overconfidence", "other"]


class Objection(BaseModel):
    """One argument against the market favourite, from skeptic, plus the orchestrator's ruling on it."""

    game_id: str | None = None
    claim: str
    kind: ObjectionKind = "other"
    severity: Literal["low", "medium", "high"] = "low"
    evidence_ids: list[str] = Field(default_factory=list)  # doc_ids, and the tool names behind numeric evidence
    accepted: bool = False  # the orchestrator's ruling (it fills this in)
    response: str = ""  # one sentence: why accepted or rejected


class GameAnalysis(BaseModel):
    """The checked record behind one prediction. Mirrors the `game_analysis` table."""

    analysis_id: str | None = None
    prediction_id: str
    run_id: str
    game_id: str
    season: int
    week: int
    context_verdict: dict | None = None  # the verdict after checking, with `verified` and `check_notes`
    objections: list[dict] = Field(default_factory=list)  # each with `grounded` and `check_notes`
    skeptic_candidate: bool = False  # code marked the game as worth a skeptic (get_game_evidence)
    candidate_reasons: list[str] = Field(default_factory=list)
    skeptic_consulted: bool = False  # the skeptic made at least one successful tool call in this run
    # What a move away from the baseline rests on: 'none' (no move), or 'verdict' / 'objection' / 'lesson' joined by
    # '+', or 'unbacked' (the orchestrator's own discretion, which no check governs). Tagged, not restricted.
    move_backing: str = "none"
    created_at: datetime
    is_synthetic: bool = False
