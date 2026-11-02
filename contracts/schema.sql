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

CREATE TABLE IF NOT EXISTS model_versions (
    model_version    VARCHAR PRIMARY KEY,    -- e.g. 'elo_v1', 'logreg_v1'
    kind             VARCHAR NOT NULL,       -- 'elo', 'logreg', 'gbm'
    trained_through  DATE,
    feature_version  VARCHAR,
    metrics          JSON,
    artifact_path    VARCHAR,
    created_at       TIMESTAMP NOT NULL DEFAULT current_timestamp,
    is_synthetic     BOOLEAN NOT NULL DEFAULT FALSE
);

-- Point-in-time features: as_of is the cutoff; nothing after it may be used. game_id -> games.
CREATE TABLE IF NOT EXISTS features (
    game_id          VARCHAR NOT NULL,
    feature_version  VARCHAR NOT NULL,
    as_of            TIMESTAMP NOT NULL,
    feats            JSON NOT NULL,
    is_synthetic     BOOLEAN NOT NULL DEFAULT FALSE,
    PRIMARY KEY (game_id, feature_version, as_of)
);

-- Model outputs. game_id -> games, model_version -> model_versions.
CREATE TABLE IF NOT EXISTS predictions (
    prediction_id    VARCHAR PRIMARY KEY,
    game_id          VARCHAR NOT NULL,
    model_version    VARCHAR NOT NULL,
    as_of            TIMESTAMP NOT NULL,
    home_win_prob    DOUBLE NOT NULL CHECK (home_win_prob > 0 AND home_win_prob < 1),
    pred_margin      DOUBLE,                 -- expected home margin of victory
    pred_total       DOUBLE,
    is_synthetic     BOOLEAN NOT NULL DEFAULT FALSE
);

-- ---------------------------------------------------------------- RAG text

-- Text only. Numbers come from tools, never from here. embedding is filled by rag/.
CREATE TABLE IF NOT EXISTS rag_docs (
    doc_id           VARCHAR PRIMARY KEY,
    kind             VARCHAR NOT NULL CHECK (kind IN ('injury', 'news', 'team_note', 'pick_writeup')),
    team             VARCHAR,
    game_id          VARCHAR,
    published_at     TIMESTAMP,
    title            VARCHAR,
    body             VARCHAR NOT NULL,
    source_url       VARCHAR,
    embedding        FLOAT[],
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

-- Bets the system flagged. run_id -> agent_runs, game_id -> games, model_version -> model_versions,
-- trace_call_ids -> tool_calls.call_id.
CREATE TABLE IF NOT EXISTS picks (
    pick_id          VARCHAR PRIMARY KEY,
    run_id           VARCHAR NOT NULL,
    game_id          VARCHAR NOT NULL,
    market           VARCHAR NOT NULL CHECK (market IN ('moneyline', 'spread', 'total')),
    side             VARCHAR NOT NULL CHECK (side IN ('home', 'away', 'over', 'under')),
    line             DOUBLE,
    price_american   INTEGER NOT NULL CHECK (price_american <= -100 OR price_american >= 100),
    model_p          DOUBLE NOT NULL CHECK (model_p > 0 AND model_p < 1),
    fair_p           DOUBLE NOT NULL CHECK (fair_p > 0 AND fair_p < 1),
    edge             DOUBLE NOT NULL,        -- model_p - fair_p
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
