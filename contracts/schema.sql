-- Sports Edge Agents: DuckDB schema (v0, frozen after the Week 1 contract review).
-- Conventions
--   * game_id is canonical: '<season>_<week 2-digit>_<AWAY>_<HOME>', e.g. '2024_05_DEN_LV' (see contracts/types.py).
--   * Every table that can hold fake data carries is_synthetic; synthetic rows never train a real model.
--   * No foreign keys on purpose (DuckDB restricts updates to referenced rows); relations are noted in
--     comments and checked by tests/test_schema.py.
--   * JSON columns hold flexible payloads; anything we filter or join on is a real column.

-- ---------------------------------------------------------------- reference data

CREATE TABLE IF NOT EXISTS games (
    game_id        VARCHAR PRIMARY KEY,
    season         INTEGER NOT NULL,
    week           INTEGER NOT NULL,
    game_type      VARCHAR NOT NULL DEFAULT 'REG' CHECK (game_type IN ('REG', 'WC', 'DIV', 'CON', 'SB')),
    kickoff        TIMESTAMP,
    home_team      VARCHAR NOT NULL,
    away_team      VARCHAR NOT NULL,
    home_score     INTEGER,
    away_score     INTEGER,
    status         VARCHAR NOT NULL DEFAULT 'scheduled' CHECK (status IN ('scheduled', 'final', 'postponed')),
    is_synthetic   BOOLEAN NOT NULL DEFAULT FALSE
);

-- Per-team, per-game box score + rest. game_id -> games.
CREATE TABLE IF NOT EXISTS team_stats (
    game_id            VARCHAR NOT NULL,
    team               VARCHAR NOT NULL,
    is_home            BOOLEAN NOT NULL,
    points_for         INTEGER,
    points_against     INTEGER,
    total_yards        INTEGER,
    turnovers          INTEGER,
    off_epa_per_play   DOUBLE,
    def_epa_per_play   DOUBLE,
    rest_days          INTEGER,
    is_synthetic       BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (game_id, team)
);

-- Per-player, per-game stat line. game_id -> games. stats is a JSON object of stat name -> number.
CREATE TABLE IF NOT EXISTS player_logs (
    game_id        VARCHAR NOT NULL,
    player_id      VARCHAR NOT NULL,
    player_name    VARCHAR NOT NULL,
    team           VARCHAR NOT NULL,
    position       VARCHAR,
    stats          JSON,
    is_synthetic   BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (game_id, player_id)
);

-- Starting quarterback of each team in each game (the pre-game starter, as nflverse lists it).
-- game_id -> games, (game_id, player_id) -> player_logs when the QB threw a pass.
CREATE TABLE IF NOT EXISTS game_qbs (
    game_id        VARCHAR NOT NULL,
    team           VARCHAR NOT NULL,
    is_home        BOOLEAN NOT NULL,
    player_id      VARCHAR NOT NULL,
    player_name    VARCHAR,
    is_synthetic   BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (game_id, team)
);

-- Injury burden per team per game: sum over players on the report of P(miss) x average snap share
-- over his previous games, by position group (QBs excluded: see game_qbs). game_id -> games.
CREATE TABLE IF NOT EXISTS game_injuries (
    game_id        VARCHAR NOT NULL,
    team           VARCHAR NOT NULL,
    skill_load     DOUBLE NOT NULL DEFAULT 0,   -- WR / TE / RB / FB
    ol_load        DOUBLE NOT NULL DEFAULT 0,   -- T / G / C
    def_load       DOUBLE NOT NULL DEFAULT 0,   -- front seven and secondary
    n_out          INTEGER NOT NULL DEFAULT 0,  -- players ruled Out (excluding QB and specialists)
    is_synthetic   BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (game_id, team)
);

-- Prospective log of what the market and the model said before kickoff (model/slate_log.py).
-- Append-only, one row per snapshot x game x side. Graded later by joining games.
CREATE TABLE IF NOT EXISTS slate_snapshots (
    snapshot_at        TIMESTAMP NOT NULL,
    game_id            VARCHAR NOT NULL,
    side               VARCHAR NOT NULL CHECK (side IN ('home', 'away')),
    season             INTEGER NOT NULL,
    week               INTEGER NOT NULL,
    kickoff            TIMESTAMP NOT NULL,
    model_version      VARCHAR NOT NULL,
    book               VARCHAR NOT NULL,       -- book with the best price for this side
    price_american     INTEGER NOT NULL,
    fair_p             DOUBLE NOT NULL,        -- market no-vig probability of this side
    model_p            DOUBLE NOT NULL,        -- the model's probability of this side
    gap                DOUBLE NOT NULL,        -- model_p - fair_p
    assessment         VARCHAR NOT NULL,       -- agrees | model_disagrees | late_season_model_unreliable
    estimate_p         DOUBLE NOT NULL,        -- the system's market-anchored probability
    ev                 DOUBLE NOT NULL,        -- best price vs estimate_p
    ev_if_model_right  DOUBLE NOT NULL,
    is_synthetic       BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (snapshot_at, game_id, side)
);

-- Maps each source's ids/names to our canonical ids. entity_type is 'team', 'player' or 'game'.
CREATE TABLE IF NOT EXISTS name_map (
    source         VARCHAR NOT NULL,         -- 'nflverse', 'odds_api', 'rss', ...
    entity_type    VARCHAR NOT NULL CHECK (entity_type IN ('team', 'player', 'game')),
    source_name    VARCHAR NOT NULL,
    canonical_id   VARCHAR NOT NULL,
    PRIMARY KEY (source, entity_type, source_name)
);

-- ---------------------------------------------------------------- odds

-- Append-only price snapshots. One row = one side of one market at one book at one time.
-- Moneyline: side home/away, line NULL. Spread: side home/away, line = that side's handicap.
-- Total: side over/under, line = the total. game_id -> games.
CREATE TABLE IF NOT EXISTS odds (
    odds_id          VARCHAR PRIMARY KEY,
    game_id          VARCHAR NOT NULL,
    book             VARCHAR NOT NULL,
    market           VARCHAR NOT NULL CHECK (market IN ('moneyline', 'spread', 'total')),
    side             VARCHAR NOT NULL CHECK (side IN ('home', 'away', 'over', 'under')),
    line             DOUBLE,
    price_american   INTEGER NOT NULL CHECK (price_american <= -100 OR price_american >= 100),
    captured_at      TIMESTAMP NOT NULL,
    is_closing       BOOLEAN NOT NULL DEFAULT FALSE,
    source           VARCHAR NOT NULL,       -- 'nflverse', 'odds_api', 'fixture', 'synthetic'
    is_synthetic     BOOLEAN NOT NULL DEFAULT FALSE
);

-- Line movement is a view over the snapshots. (nflverse gives closing lines only, so history is
-- thin for old seasons; see PLAN.md odds decision.)
CREATE OR REPLACE VIEW line_history AS
SELECT game_id, book, market, side, line, price_american, captured_at, is_closing, source
FROM odds
ORDER BY game_id, book, market, side, captured_at;

-- ---------------------------------------------------------------- model

-- (model_versions, features and predictions tables were dropped 2026-11-01: nothing wrote to them;
-- models are retrained on the fly and picks/slate_snapshots carry the model_version.)

-- ---------------------------------------------------------------- RAG text

-- Text only. Numbers come from tools, never from here. Retrieval is TF-IDF (rag/index.py).
CREATE TABLE IF NOT EXISTS rag_docs (
    doc_id           VARCHAR PRIMARY KEY,
    kind             VARCHAR NOT NULL CHECK (kind IN ('injury', 'news', 'team_note', 'pick_writeup')),
    team             VARCHAR,
    game_id          VARCHAR,
    published_at     TIMESTAMP,
    title            VARCHAR,
    body             VARCHAR NOT NULL,
    source_url       VARCHAR,
    is_synthetic     BOOLEAN NOT NULL DEFAULT FALSE
);

-- ---------------------------------------------------------------- decision log

-- One row per user question.
CREATE TABLE IF NOT EXISTS agent_runs (
    run_id           VARCHAR PRIMARY KEY,
    started_at       TIMESTAMP NOT NULL,
    finished_at      TIMESTAMP,
    question         VARCHAR NOT NULL,
    plan             JSON,
    model_version    VARCHAR,                -- model used for predictions in this run
    prompt_version   VARCHAR,
    code_version     VARCHAR,                -- git commit
    demo_mode        BOOLEAN NOT NULL DEFAULT FALSE,
    status           VARCHAR NOT NULL DEFAULT 'running' CHECK (status IN ('running', 'ok', 'error', 'rejected')),
    final_answer     VARCHAR,
    input_tokens     INTEGER,                -- tokens sent to Claude
    output_tokens    INTEGER,                -- tokens returned by Claude
    is_synthetic     BOOLEAN NOT NULL DEFAULT FALSE
);

-- Every tool call any agent makes. The guardrail checks that numbers in an answer trace to rows here.
-- run_id -> agent_runs.
CREATE TABLE IF NOT EXISTS tool_calls (
    call_id          VARCHAR PRIMARY KEY,
    run_id           VARCHAR NOT NULL,
    agent            VARCHAR NOT NULL,
    tool             VARCHAR NOT NULL,
    args             JSON,
    result           JSON,
    result_source    VARCHAR,                -- 'live', 'cache', 'fixture', 'replay'
    latency_ms       INTEGER,
    error            VARCHAR,
    called_at        TIMESTAMP NOT NULL
);

-- Added after first release (token tracking): databases created earlier get these on the next init_schema.
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS input_tokens INTEGER;
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS output_tokens INTEGER;

-- Bets the system flagged. run_id -> agent_runs, game_id -> games, model_version = the model that was running,
-- trace_call_ids -> tool_calls.call_id.
CREATE TABLE IF NOT EXISTS picks (
    pick_id          VARCHAR PRIMARY KEY,
    run_id           VARCHAR NOT NULL,
    game_id          VARCHAR NOT NULL,
    market           VARCHAR NOT NULL CHECK (market IN ('moneyline', 'spread', 'total')),
    side             VARCHAR NOT NULL CHECK (side IN ('home', 'away', 'over', 'under')),
    line             DOUBLE,
    price_american   INTEGER NOT NULL CHECK (price_american <= -100 OR price_american >= 100),
    model_p          DOUBLE NOT NULL CHECK (model_p > 0 AND model_p < 1), -- the system's estimate (market-anchored), not raw model output
    fair_p           DOUBLE NOT NULL CHECK (fair_p > 0 AND fair_p < 1),
    edge             DOUBLE NOT NULL,        -- estimate - fair_p
    ev               DOUBLE NOT NULL,        -- expected profit per 1 unit staked
    threshold        DOUBLE NOT NULL,        -- EV threshold in force when flagged
    reasoning        VARCHAR NOT NULL,
    context_doc_ids  JSON,
    trace_call_ids   JSON NOT NULL,
    model_version    VARCHAR NOT NULL,
    created_at       TIMESTAMP NOT NULL,
    is_synthetic     BOOLEAN NOT NULL DEFAULT FALSE
);

-- Added after first release: databases created earlier get the column on the next init_schema.
ALTER TABLE picks ADD COLUMN IF NOT EXISTS tier VARCHAR DEFAULT 'strong';

-- Session cost from the SDK, and per-model usage as JSON: {model: {inputTokens, outputTokens, ...}}.
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS total_cost_usd DOUBLE;
ALTER TABLE agent_runs ADD COLUMN IF NOT EXISTS model_usage VARCHAR;

-- Filled by the grading job after the game. pick_id -> picks.
CREATE TABLE IF NOT EXISTS pick_outcomes (
    pick_id                 VARCHAR PRIMARY KEY,
    result                  VARCHAR NOT NULL CHECK (result IN ('win', 'loss', 'push', 'void')),
    closing_line            DOUBLE,
    closing_price_american  INTEGER,
    clv                     DOUBLE,          -- closing implied prob (no-vig) minus implied prob at pick time
    profit_units            DOUBLE NOT NULL, -- flat 1-unit stake
    graded_at               TIMESTAMP NOT NULL
);

-- Orchestrator memory (model/memory.py): lessons the eval job derives from graded predictions, or a human adds.
-- Orchestrator memory: qualitative lessons only. Unconfirmed lessons are never recalled.
CREATE TABLE IF NOT EXISTS lessons (
    lesson_id          VARCHAR PRIMARY KEY,
    text               VARCHAR NOT NULL,
    source             VARCHAR NOT NULL CHECK (source IN ('human', 'eval_job', 'agent')),
    evidence_query     VARCHAR,
    status             VARCHAR NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'confirmed', 'rejected')),
    created_at         TIMESTAMP NOT NULL DEFAULT current_timestamp,
    created_by_run_id  VARCHAR,
    confirmed_at       TIMESTAMP,
    is_synthetic       BOOLEAN NOT NULL DEFAULT FALSE
);

-- ---------------------------------------------------------------- prediction markets (Kalshi, Polymarket)

-- Append-only snapshots of exchange prices for a game's winner. Kept apart from `odds` on purpose: an
-- exchange is not a sportsbook, and in `odds` it would count as a book in scan_slate (best price,
-- n_books, no-vig consensus). One row = one side (home/away team to win) at one venue at one time.
-- Prices are probabilities (0-1): a contract that pays 1 if the team wins. A row is only written when the
-- bid, ask or last price changed since the previous snapshot. game_id -> games.
CREATE TABLE IF NOT EXISTS exchange_quotes (
    quote_id         VARCHAR PRIMARY KEY,
    game_id          VARCHAR NOT NULL,
    venue            VARCHAR NOT NULL CHECK (venue IN ('kalshi', 'polymarket')),
    side             VARCHAR NOT NULL CHECK (side IN ('home', 'away')),
    bid              DOUBLE,                 -- best bid for this side winning (NULL when the book is empty)
    ask              DOUBLE,                 -- best ask
    last             DOUBLE,                 -- last traded price
    volume           DOUBLE,                 -- kalshi: contracts traded; polymarket: USD traded
    liquidity        DOUBLE,                 -- polymarket only: USD resting in the order book
    market_ref       VARCHAR,                -- kalshi market ticker / polymarket event slug
    captured_at      TIMESTAMP NOT NULL,     -- when we fetched it (UTC)
    is_synthetic     BOOLEAN NOT NULL DEFAULT FALSE
);

-- ---------------------------------------------------------------- game predictions + memory

-- One winner prediction per game per weekly run. The agent chooses pick_side and confidence; the market
-- baseline (what predict_slate computed from the books, else exchanges, else the model) is stored beside
-- it, so grading can tell whether the agent's judgement beat the market. Every probability is copied by
-- code from a logged predict_slate result and is for the HOME team. Append-only: a re-run adds rows and
-- grading uses the latest one made before kickoff. (Named game_predictions: older databases still hold an
-- unused `predictions` table.) run_id -> agent_runs, game_id -> games, trace_call_ids -> tool_calls.
CREATE TABLE IF NOT EXISTS game_predictions (
    prediction_id      VARCHAR PRIMARY KEY,
    run_id             VARCHAR NOT NULL,
    game_id            VARCHAR NOT NULL,
    season             INTEGER NOT NULL,
    week               INTEGER NOT NULL,
    kickoff            TIMESTAMP,
    pick_side          VARCHAR NOT NULL CHECK (pick_side IN ('home', 'away')),   -- the agent's pick
    pick_team          VARCHAR NOT NULL,
    confidence         INTEGER NOT NULL CHECK (confidence BETWEEN 1 AND 10),     -- the agent's, for pick_side
    market_side        VARCHAR NOT NULL CHECK (market_side IN ('home', 'away')), -- the baseline's favourite
    base_confidence    INTEGER NOT NULL CHECK (base_confidence BETWEEN 1 AND 10),-- the baseline's level
    basis              VARCHAR NOT NULL,       -- books | exchange | model
    market_home_p      DOUBLE NOT NULL,        -- baseline home win probability
    book_home_p        DOUBLE,                 -- sportsbook no-vig consensus
    exchange_home_p    DOUBLE,                 -- mean of the usable exchange quotes
    kalshi_home_p      DOUBLE,
    polymarket_home_p  DOUBLE,
    model_home_p       DOUBLE,                 -- raw model: a second opinion
    n_books            INTEGER NOT NULL DEFAULT 0,
    flags              JSON,                   -- exchange_disagrees, thin_market, toss_up, ...
    factors            JSON,                   -- the data points the agent says it used (books, kalshi, lessons, ...)
    reasoning          VARCHAR NOT NULL,
    context_doc_ids    JSON,
    trace_call_ids     JSON NOT NULL,
    source             VARCHAR NOT NULL DEFAULT 'agent' CHECK (source IN ('agent', 'baseline')),
    model_version      VARCHAR NOT NULL,
    created_at         TIMESTAMP NOT NULL,
    is_synthetic       BOOLEAN NOT NULL DEFAULT FALSE
);

-- Filled by model/prediction_grading.py once the game is final. prediction_id -> game_predictions.
-- correct / market_correct: the agent's pick and the baseline's pick (NULL on a tie).
-- points: +confidence for a right pick, -confidence for a wrong one (a tie is 0).
-- brier_agent scores the agent's confidence read as a probability (model/confidence.expected_hit_rate);
-- the other brier_* score each source's home probability against the same result.
CREATE TABLE IF NOT EXISTS game_prediction_outcomes (
    prediction_id    VARCHAR PRIMARY KEY,
    actual           VARCHAR NOT NULL CHECK (actual IN ('home', 'away', 'tie')),
    correct          BOOLEAN,
    market_correct   BOOLEAN,
    points           INTEGER NOT NULL,
    home_score       INTEGER NOT NULL,
    away_score       INTEGER NOT NULL,
    brier_agent      DOUBLE NOT NULL,
    brier_market     DOUBLE NOT NULL,
    brier_book       DOUBLE,
    brier_exchange   DOUBLE,
    brier_model      DOUBLE,
    graded_at        TIMESTAMP NOT NULL
);

-- The checked record behind one prediction: what context_analyst concluded about the injury/news text, and what
-- the skeptic argued, each after agents/analysis.py checked it against the run's own tool results. JSON text.
-- context_verdict carries `verified` and `check_notes`; each objection carries `grounded`, `accepted` (the
-- orchestrator's ruling) and `check_notes`. skeptic_candidate / candidate_reasons are the code's trigger
-- (model/triage.py); skeptic_consulted says the skeptic really ran. prediction_id -> game_predictions.
CREATE TABLE IF NOT EXISTS game_analysis (
    analysis_id        VARCHAR PRIMARY KEY,
    prediction_id      VARCHAR NOT NULL,
    run_id             VARCHAR NOT NULL,
    game_id            VARCHAR NOT NULL,
    season             INTEGER NOT NULL,
    week               INTEGER NOT NULL,
    context_verdict    VARCHAR,
    objections         VARCHAR,
    skeptic_candidate  BOOLEAN NOT NULL DEFAULT FALSE,
    candidate_reasons  VARCHAR,
    skeptic_consulted  BOOLEAN NOT NULL DEFAULT FALSE,
    created_at         TIMESTAMP NOT NULL,
    is_synthetic       BOOLEAN NOT NULL DEFAULT FALSE,
    move_backing       VARCHAR
);
-- Added after the first live run: databases that already have game_analysis get the column on the next init_schema.
-- 'none' = the confidence stayed at the baseline; otherwise what the move rests on (agents/analysis.py move_backing):
-- 'verdict', 'objection', 'lesson', combined with '+', or 'unbacked' = the orchestrator's own discretion.
ALTER TABLE game_analysis ADD COLUMN IF NOT EXISTS move_backing VARCHAR;

-- Paper spread and total picks (agents/line_picker.py), kept apart from the moneyline record. One row per game
-- per market. line is the picked side's handicap (spread) or the total; line and price are copied by code.
CREATE TABLE IF NOT EXISTS line_picks (
    line_pick_id     VARCHAR PRIMARY KEY,
    run_id           VARCHAR NOT NULL,
    game_id          VARCHAR NOT NULL,
    season           INTEGER NOT NULL,
    week             INTEGER NOT NULL,
    kickoff          TIMESTAMP,
    market           VARCHAR NOT NULL CHECK (market IN ('spread', 'total')),
    side             VARCHAR NOT NULL CHECK (side IN ('home', 'away', 'over', 'under')),
    line             DOUBLE NOT NULL,
    price_american   INTEGER NOT NULL,
    baseline_side    VARCHAR NOT NULL,       -- underdog (spread) or under (total)
    lean             INTEGER NOT NULL CHECK (lean BETWEEN 0 AND 3),
    reasoning        VARCHAR NOT NULL,
    source           VARCHAR NOT NULL CHECK (source IN ('agent', 'baseline')),
    created_at       TIMESTAMP NOT NULL,
    is_synthetic     BOOLEAN NOT NULL DEFAULT FALSE
);

-- Filled by model/line_grading.py. clv_points: line taken against the closing line, positive = better.
CREATE TABLE IF NOT EXISTS line_pick_outcomes (
    line_pick_id     VARCHAR PRIMARY KEY,
    result           VARCHAR NOT NULL CHECK (result IN ('win', 'loss', 'push')),
    closing_line     DOUBLE,
    clv_points       DOUBLE,
    profit_units     DOUBLE NOT NULL,
    graded_at        TIMESTAMP NOT NULL
);
