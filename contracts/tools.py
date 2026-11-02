"""MCP tool signatures: request/response models for every tool, plus a registry.

Responses are pure data. The agent layer assigns a `call_id` when it logs each call to
`tool_calls`; picks cite those ids in `trace_call_ids`.
"""
from __future__ import annotations

from datetime import date, datetime

from pydantic import BaseModel, Field

from contracts.types import Market, ResultSource, Side, UtcDatetime

# ---------------------------------------------------------------- shared row shapes


class Game(BaseModel):
    game_id: str
    season: int
    week: int
    kickoff: UtcDatetime | None = None
    home_team: str
    away_team: str
    home_score: int | None = None
    away_score: int | None = None
    status: str = "scheduled"


class OddsQuote(BaseModel):
    game_id: str
    book: str
    market: Market
    side: Side
    line: float | None = None
    price_american: int
    captured_at: UtcDatetime
    is_closing: bool = False
    source: str


class ToolRequest(BaseModel):
    """Base class so the registry can type-check."""


class ToolResponse(BaseModel):
    result_source: ResultSource = ResultSource.LIVE


# ---------------------------------------------------------------- stats-mcp


class GetTeamGamesRequest(ToolRequest):
    team: str
    season: int | None = None
    before: date | None = None  # point-in-time cutoff
    limit: int = Field(default=20, ge=1, le=300)


class GetTeamGamesResponse(ToolResponse):
    games: list[Game]


class GetPlayerLogsRequest(ToolRequest):
    player_id: str | None = None
    player_name: str | None = None
    team: str | None = None
    season: int | None = None
    last_n: int = Field(default=5, ge=1, le=100)


class PlayerLogRow(BaseModel):
    game_id: str
    player_id: str
    player_name: str
    team: str
    position: str | None = None
    stats: dict[str, float] = Field(default_factory=dict)


class GetPlayerLogsResponse(ToolResponse):
    logs: list[PlayerLogRow]


class GetRestDaysRequest(ToolRequest):
    game_id: str


class GetRestDaysResponse(ToolResponse):
    game_id: str
    home_rest_days: int | None = None
    away_rest_days: int | None = None


# ---------------------------------------------------------------- odds-mcp


class GetCurrentOddsRequest(ToolRequest):
    game_id: str | None = None  # omit to get the whole slate for season/week
    season: int | None = None
    week: int | None = None
    markets: list[Market] = Field(default_factory=lambda: list(Market))
    books: list[str] | None = None


class GetCurrentOddsResponse(ToolResponse):
    quotes: list[OddsQuote]
    fetched_at: UtcDatetime


class GetLineHistoryRequest(ToolRequest):
    game_id: str
    market: Market
    side: Side
    book: str | None = None


class GetLineHistoryResponse(ToolResponse):
    history: list[OddsQuote]  # ordered by captured_at


class ImpliedProbRequest(ToolRequest):
    """Prices for ALL outcomes of one two-way market (e.g. both sides of a spread)."""

    prices_american: list[int] = Field(min_length=2, max_length=2)


class ImpliedProbResponse(ToolResponse):
    raw_probs: list[float]
    fair_probs: list[float]  # no-vig, same order as the request
    overround: float


# ---------------------------------------------------------------- model-mcp


class PredictRequest(ToolRequest):
    game_id: str
    model_version: str | None = None  # default: latest
    as_of: datetime | None = None  # point-in-time cutoff


class PredictResponse(ToolResponse):
    game_id: str
    model_version: str
    home_win_prob: float = Field(gt=0, lt=1)
    pred_margin: float | None = None
    pred_total: float | None = None


class ScanSlateRequest(ToolRequest):
    """Rank every moneyline side of a week's games by expected value."""

    season: int
    week: int
    model_version: str | None = None  # default: latest
    ev_threshold: float = 0.01  # rows at or above it `clears_threshold`; tiers start at 1% (contracts/tiers.py)
    limit: int = Field(default=10, ge=1, le=50)
    include_final: bool = False  # also scan games already played (for replays)


class SlateRow(BaseModel):
    """One side of one game. The system's probability is the market's (see model/anchor.py)."""

    game_id: str
    home_team: str
    away_team: str
    kickoff: UtcDatetime | None = None
    side: Side  # home or away (moneyline)
    book: str  # book offering the best price for this side
    price_american: int
    fair_p: float  # no-vig market probability for this side (mean over books quoting both sides)
    model_p: float  # the raw model's win probability for THIS side: a second opinion, not the estimate
    gap: float  # model_p - fair_p
    assessment: str  # agrees | model_disagrees | late_season_model_unreliable
    estimate_p: float  # the system's probability: fair_p + MODEL_WEIGHT * gap (equals fair_p today)
    edge: float  # estimate_p - fair_p
    ev: float  # expected profit per unit at the best price, using estimate_p: the line-shopping value
    ev_if_model_right: float  # same, using the raw model_p; informational only, history says do not trust it
    clears_threshold: bool  # ev >= ev_threshold
    n_books: int  # books quoting both sides of this game (how thick the market consensus is)
    tier: str | None = None  # "strong" | "lean" | None (below 1%); see contracts/tiers.py


class ScanSlateResponse(ToolResponse):
    model_version: str
    season: int
    week: int
    n_games: int  # games in the slate
    n_scanned: int  # games with both a model probability and a two-sided moneyline
    ev_threshold: float
    rows: list[SlateRow]  # best ev (market-anchored) first, at most `limit`
    skipped: list[str] = Field(default_factory=list)  # game_id: reason


class BacktestRequest(ToolRequest):
    model_version: str | None = None
    start_season: int
    end_season: int
    markets: list[Market] = Field(default_factory=lambda: [Market.MONEYLINE])
    ev_threshold: float = 0.03


class BacktestResponse(ToolResponse):
    model_version: str
    n_games: int
    n_bets: int
    log_loss: float
    brier: float
    market_log_loss: float | None = None  # de-vigged closing line on the same games: the bar to beat
    roi: float  # flat 1-unit stake
    roi_ci_low: float
    roi_ci_high: float
    avg_clv: float | None = None


class ModelInfoRequest(ToolRequest):
    model_version: str | None = None


class ModelInfoResponse(ToolResponse):
    model_version: str
    kind: str
    trained_through: date | None = None
    feature_version: str | None = None
    metrics: dict[str, float] = Field(default_factory=dict)
    is_synthetic: bool = False


# ---------------------------------------------------------------- context-mcp (RAG)


class ContextDoc(BaseModel):
    doc_id: str  # cite this in a pick's context_doc_ids
    kind: str  # injury | news | team_note | pick_writeup
    team: str | None = None
    game_id: str | None = None
    published_at: UtcDatetime | None = None
    title: str | None = None
    body: str
    source_url: str | None = None
    score: float = 0.0  # text similarity to the query (0 when there was no query)


class SearchContextRequest(ToolRequest):
    query: str = ""  # keywords; empty returns the newest matching documents
    team: str | None = None
    game_id: str | None = None
    kinds: list[str] | None = None
    as_of: datetime | None = None  # point-in-time cutoff: documents published later are never returned
    limit: int = Field(default=5, ge=1, le=20)


class SearchContextResponse(ToolResponse):
    docs: list[ContextDoc]


class GetGameContextRequest(ToolRequest):
    game_id: str
    as_of: datetime | None = None  # default: kickoff


class GetGameContextResponse(ToolResponse):
    game_id: str
    as_of: UtcDatetime | None = None
    home_team: str
    away_team: str
    docs: list[ContextDoc]  # per team: newest injury report, then up to 3 news stories
    missing_teams: list[str] = Field(default_factory=list)  # teams with no injury report published yet


# ---------------------------------------------------------------- memory (Phase 2+)


class Lesson(BaseModel):
    lesson_id: str
    text: str
    source: str
    evidence_query: str | None = None


class RecallLessonsRequest(ToolRequest):
    query: str
    limit: int = Field(default=5, ge=1, le=20)


class RecallLessonsResponse(ToolResponse):
    lessons: list[Lesson]  # confirmed lessons only


class ProposeLessonRequest(ToolRequest):
    text: str
    evidence_query: str | None = None


class ProposeLessonResponse(ToolResponse):
    lesson_id: str
    status: str = "pending"


# ---------------------------------------------------------------- registry


class ToolSpec(BaseModel):
    model_config = {"arbitrary_types_allowed": True}

    name: str
    server: str
    request: type[ToolRequest]
    response: type[ToolResponse]


def _spec(name: str, server: str, req: type[ToolRequest], resp: type[ToolResponse]) -> ToolSpec:
    return ToolSpec(name=name, server=server, request=req, response=resp)


TOOLS: dict[str, ToolSpec] = {
    s.name: s
    for s in [
        _spec("get_team_games", "stats", GetTeamGamesRequest, GetTeamGamesResponse),
        _spec("get_player_logs", "stats", GetPlayerLogsRequest, GetPlayerLogsResponse),
        _spec("get_rest_days", "stats", GetRestDaysRequest, GetRestDaysResponse),
        _spec("get_current_odds", "odds", GetCurrentOddsRequest, GetCurrentOddsResponse),
        _spec("get_line_history", "odds", GetLineHistoryRequest, GetLineHistoryResponse),
        _spec("implied_prob", "odds", ImpliedProbRequest, ImpliedProbResponse),
        _spec("predict", "model", PredictRequest, PredictResponse),
        _spec("scan_slate", "model", ScanSlateRequest, ScanSlateResponse),
        _spec("backtest", "model", BacktestRequest, BacktestResponse),
        _spec("model_info", "model", ModelInfoRequest, ModelInfoResponse),
        _spec("search_context", "context", SearchContextRequest, SearchContextResponse),
        _spec("get_game_context", "context", GetGameContextRequest, GetGameContextResponse),
        _spec("recall_lessons", "memory", RecallLessonsRequest, RecallLessonsResponse),
        _spec("propose_lesson", "memory", ProposeLessonRequest, ProposeLessonResponse),
    ]
}
