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


class ExchangeVenue(BaseModel):
    """One prediction market's quote pair for a game (the home and away team-to-win contracts)."""

    venue: str  # kalshi | polymarket
    home_p: float | None = None  # normalized mid for the home team; None when the quote is unusable
    away_p: float | None = None  # 1 - home_p
    home_bid: float | None = None
    home_ask: float | None = None
    away_bid: float | None = None
    away_ask: float | None = None
    spread: float | None = None  # the wider of the two sides' ask - bid
    volume: float | None = None  # kalshi: contracts traded; polymarket: USD traded
    liquidity: float | None = None  # polymarket: USD resting in the book
    usable: bool
    note: str = ""  # why it is unusable (wide spread, empty book, thin volume)
    captured_at: UtcDatetime | None = None  # when the price last changed in our snapshots


class VenueGame(BaseModel):
    """One game as one venue sees it. quote is None when the venue has no market for the game yet."""

    game_id: str
    home_team: str
    away_team: str
    kickoff: UtcDatetime | None = None
    quote: ExchangeVenue | None = None


class ExchangeMarketRequest(ToolRequest):
    game_id: str | None = None  # omit to get the whole slate for season/week
    season: int | None = None
    week: int | None = None


class ExchangeMarketResponse(ToolResponse):
    venue: str
    games: list[VenueGame]
    note: str = (
        "Prices are contract prices: probabilities with no vig. usable=false means a wide or empty book: "
        "do not use its home_p. These are a cross-check on the sportsbooks, never a bet."
    )


class ExchangeGame(BaseModel):
    game_id: str
    home_team: str
    away_team: str
    kickoff: UtcDatetime | None = None
    book_home_p: float | None = None  # sportsbook no-vig consensus
    n_books: int = 0
    venues: list[ExchangeVenue] = Field(default_factory=list)
    exchange_home_p: float | None = None  # mean over usable venues
    gap: float | None = None  # exchange_home_p - book_home_p (home side)
    flags: list[str] = Field(default_factory=list)  # exchange_disagrees


class GetExchangeProbsRequest(ToolRequest):
    """Kalshi and Polymarket win probabilities next to the sportsbook consensus."""

    game_id: str | None = None  # omit to get the whole slate for season/week
    season: int | None = None
    week: int | None = None


class GetExchangeProbsResponse(ToolResponse):
    games: list[ExchangeGame]
    note: str = (
        "Exchange prices are contract prices (probabilities, no vig). A venue with usable=false has a "
        "wide or empty book: ignore its home_p. Report them as a cross-check on the books."
    )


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
    odds_stale: bool = False  # sportsbook prices for the week are older than the freshness limit: treat tiers with care
    odds_age_hours: float | None = None  # age of the newest sportsbook quote for the week's upcoming games


class PredictSlateRequest(ToolRequest):
    """The market baseline for EVERY game of a week: one row per game, none dropped."""

    season: int
    week: int
    model_version: str | None = None
    include_final: bool = False


class GamePredictionRow(BaseModel):
    """One game. Probabilities are for `market_side`, the favourite by the baseline."""

    game_id: str
    home_team: str
    away_team: str
    kickoff: UtcDatetime | None = None
    market_side: str  # home | away: the baseline's favourite (probability >= 0.5)
    market_team: str
    market_p: float  # baseline probability of market_side: sportsbook consensus, else exchanges, else model
    basis: str  # books | exchange | model
    book_p: float | None = None  # sportsbook no-vig consensus for market_side
    n_books: int = 0
    exchange_p: float | None = None  # mean of usable Kalshi / Polymarket quotes for market_side (NOT in market_p)
    kalshi_p: float | None = None  # per venue, None when unusable
    polymarket_p: float | None = None
    model_p: float | None = None  # raw model for market_side: a second opinion, not an edge
    flags: list[str] = Field(default_factory=list)  # exchange_disagrees | thin_market | toss_up | stale_line | no_market
    base_confidence: int  # 1-10: the baseline's confidence in market_side, set in code
    confidence_cap: int  # the highest confidence the evidence allows for any pick on this game


class PredictSlateResponse(ToolResponse):
    season: int
    week: int
    model_version: str
    n_games: int
    rows: list[GamePredictionRow]
    skipped: list[str] = Field(default_factory=list)  # game_id: reason (no market and no model)
    odds_stale: bool = False  # true: every confidence_cap below was lowered to CAP_STALE
    odds_age_hours: float | None = None


class GetGameEvidenceRequest(ToolRequest):
    """Everything about each game of a week in one compact row, so an agent need not call five tools per game."""

    season: int
    week: int
    game_ids: list[str] | None = None  # default: every game of the week
    model_version: str | None = None


class TeamForm(BaseModel):
    team: str
    rest_days: int | None = None  # days since the team's previous game
    last_n: int = 0  # finals counted (up to 4, before this game)
    wins: int = 0
    losses: int = 0
    points_for: int = 0
    points_against: int = 0


class GameEvidenceRow(GamePredictionRow):
    """A predict_slate row plus form, rest, line movement and the exchange gap. Probabilities are for market_side."""

    exchange_gap: float | None = None  # exchange_p - book_p: positive = the exchanges like market_side more
    open_book_p: float | None = None  # the books' consensus at the first live snapshot
    line_move: float | None = None  # book_p now minus open_book_p (None with fewer than two snapshots)
    home_form: TeamForm
    away_form: TeamForm
    rest_gap: int | None = None  # |home rest - away rest|
    skeptic_candidate: bool = False  # set in code (model/triage.py): something is off, worth a skeptic's time
    candidate_reasons: list[str] = Field(default_factory=list)


class GetGameEvidenceResponse(ToolResponse):
    season: int
    week: int
    n_games: int
    odds_stale: bool = False
    odds_age_hours: float | None = None
    rows: list[GameEvidenceRow]
    skipped: list[str] = Field(default_factory=list)


class GetDataFreshnessRequest(ToolRequest):
    """How current is the data behind one week's picks?"""

    season: int
    week: int


class SourceFreshnessRow(BaseModel):
    source: str  # sportsbooks | exchanges | injuries | news | results
    status: str  # ok | stale | missing | not_applicable
    newest_at: UtcDatetime | None = None
    age_hours: float | None = None
    detail: str


class GetDataFreshnessResponse(ToolResponse):
    """Measured in code. `odds_stale` is what lowers confidence_cap in predict_slate; the rest is advisory."""

    season: int
    week: int
    as_of: UtcDatetime  # the moment the ages were measured
    sources: list[SourceFreshnessRow]
    odds_stale: bool
    odds_age_hours: float | None = None
    summary: str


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


# ---------------------------------------------------------------- memory-mcp


class Lesson(BaseModel):
    lesson_id: str
    text: str
    source: str
    evidence_query: str | None = None


class RecallLessonsRequest(ToolRequest):
    query: str = ""
    limit: int = Field(default=5, ge=1, le=20)


class RecallLessonsResponse(ToolResponse):
    lessons: list[Lesson]  # confirmed lessons only: a person has checked each one against the evidence


class RecordGroup(BaseModel):
    n: int
    hits: int
    hit_rate: float | None = None
    mean_expected: float | None = None  # what the stated confidence implied (calibrated = hit_rate)
    brier: float | None = None  # the confidence read as a probability, against the result
    points: int = 0  # +confidence for a right pick, -confidence for a wrong one


class RecordLevel(RecordGroup):
    level: int  # confidence 1-10
    expected: float  # what a calibrated agent would hit at this level


class RecordBand(RecordGroup):
    band: str
    expected: float


class RecordWeek(RecordGroup):
    season: int
    week: int
    market_hit_rate: float | None = None  # the market baseline on the same games


class DeviationRecord(BaseModel):
    """Games where the agent departed from the market baseline, against the baseline on those games."""

    n: int
    agent_hits: int = 0
    market_hits: int = 0


class SourceScores(BaseModel):
    paired_games: int = 0  # games that have both a sportsbook and an exchange probability
    brier_book: float | None = None
    brier_exchange: float | None = None
    brier_model: float | None = None
    brier_market: float | None = None  # the baseline (lower is better for all)
    brier_agent: float | None = None  # the agent's confidence read as a probability


class GetTrackRecordRequest(ToolRequest):
    """How our past picks did. Empty until picked games are final."""


class GetTrackRecordResponse(ToolResponse):
    n_graded: int
    overall: RecordGroup
    market: RecordGroup  # the baseline's picks on the same games
    by_level: list[RecordLevel] = Field(default_factory=list)
    by_band: list[RecordBand] = Field(default_factory=list)
    by_week: list[RecordWeek] = Field(default_factory=list)
    flipped: DeviationRecord = Field(default_factory=lambda: DeviationRecord(n=0))  # picked against the market
    raised: RecordGroup | None = None  # confidence above the baseline's
    lowered: RecordGroup | None = None  # confidence below the baseline's
    sources: SourceScores = Field(default_factory=SourceScores)
    note: str = ""


class PastPick(BaseModel):
    game_id: str
    season: int
    week: int
    matchup: str  # AWAY @ HOME
    pick_team: str
    confidence: int
    market_team: str
    base_confidence: int
    reasoning: str
    factors: list[str] = Field(default_factory=list)
    winner: str  # team name, or 'tie'
    score: str  # away-home
    correct: bool | None = None
    points: int


class GetPastPicksRequest(ToolRequest):
    """Our graded picks, newest week first, with the reasoning we wrote at the time."""

    only_misses: bool = False
    season: int | None = None
    week: int | None = None
    limit: int = Field(default=20, ge=1, le=60)


class GetPastPicksResponse(ToolResponse):
    picks: list[PastPick]
    note: str = ""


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
        _spec("get_kalshi_market", "exchanges", ExchangeMarketRequest, ExchangeMarketResponse),
        _spec("get_polymarket_market", "exchanges", ExchangeMarketRequest, ExchangeMarketResponse),
        _spec("compare_exchanges_to_books", "exchanges", GetExchangeProbsRequest, GetExchangeProbsResponse),
        _spec("predict", "model", PredictRequest, PredictResponse),
        _spec("scan_slate", "model", ScanSlateRequest, ScanSlateResponse),
        _spec("predict_slate", "model", PredictSlateRequest, PredictSlateResponse),
        _spec("get_data_freshness", "model", GetDataFreshnessRequest, GetDataFreshnessResponse),
        _spec("get_game_evidence", "model", GetGameEvidenceRequest, GetGameEvidenceResponse),
        _spec("backtest", "model", BacktestRequest, BacktestResponse),
        _spec("model_info", "model", ModelInfoRequest, ModelInfoResponse),
        _spec("search_context", "context", SearchContextRequest, SearchContextResponse),
        _spec("get_game_context", "context", GetGameContextRequest, GetGameContextResponse),
        _spec("recall_lessons", "memory", RecallLessonsRequest, RecallLessonsResponse),
        _spec("get_track_record", "memory", GetTrackRecordRequest, GetTrackRecordResponse),
        _spec("get_past_picks", "memory", GetPastPicksRequest, GetPastPicksResponse),
    ]
}
