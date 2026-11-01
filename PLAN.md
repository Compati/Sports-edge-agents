# PLAN: what needs to be done

Living checklist for everyone on the project. Tick boxes as work lands, and add an entry to [NOTES.md](NOTES.md) with every push.
The README describes *what* we're building; this file tracks *what's left*.

**Legend:** `[ ]` todo · `[~]` in progress · `[x]` done · Owner tags: **A** Agent design · **B** Enrichment · **C** Evaluation · **D** Deployment · **?** unassigned
**Staffing variant in use:** TBD (A = four people from day 1, B = solo, C = one founder builds the foundation, then others join by phase)

---

## Open decisions (resolve in Week 1)
- [x] League: **NFL** (decided 2026-10-26)
- [x] Agent framework: **Claude Agent SDK** (decided 2026-10-26)
- [x] Database: **DuckDB only**, behind one thin data-access module so Postgres/pgvector can be swapped in later. Ingest writes to a staging file then swaps; MCP servers read-only; only the logging hook writes. Vector search via DuckDB `vss` or numpy cosine. (decided 2026-10-26)
- [x] Odds sources (decided 2026-10-26; verify current pricing in Week 1):
  - Backtest odds: nflverse/`nfl_data_py` closing spread/total/moneyline (free; closing lines only, no line history)
  - Current odds: The Odds API free tier (500 credits/month), cached aggressively, 1–2 NFL pulls/day
  - Demo: frozen past-slate fixtures, no credits needed
  - Upgrade option: The Odds API $30 tier if we need line history for CLV (decide after the Week 4 data pull)
- [ ] Staffing variant (A / B / C above) and the owner for each area
- [ ] Get The Odds API key and confirm free-tier terms (does it include historical NFL?)

## Blocked / waiting on
- Odds API key (for the Odds API ingest below).

## Parked: circle back after the big-gap investigation (parked 2026-11-02)
- [ ] **Weekly refresh job**: one command to update nflverse results, injuries, `injury_load`, news, then grade finished picks. Without it the data and the news archive go stale (news cannot be backfilled; every missed run is lost).
- [ ] **Spread and total markets**: extend `predict`, `backtest` and `scan_slate` beyond moneyline (needs a margin model).
- [ ] Odds API ingest (per-book prices, open lines, CLV): blocked on a key.

---

## Phase 0: Foundations (Week 1). Gate: all sign off on the contracts
- [x] ? Repo scaffold: `contracts/ data/ mcp_servers/ rag/ model/ agents/ app/ tests/ docs/` (done 2026-10-26; `mcp_servers` not `mcp` to avoid shadowing the SDK)
- [~] D `docker-compose.yml`, `.env.example`, CI (lint + pytest) written; pytest and ruff pass locally; Docker build and CI run not yet verified
- [x] B `contracts/schema.sql`: games, team_stats, player_logs, name_map, odds (+ `line_history` view), features, predictions, model_versions, rag_docs (done 2026-10-26, pending contract review)
- [x] B Decision-log tables: agent_runs, tool_calls, picks, pick_outcomes, lessons, with `is_synthetic` flags (done 2026-10-26, pending contract review)
- [x] A MCP tool signatures as Pydantic models + registry in `contracts/tools.py` (the 9 README tools plus `recall_lessons` / `propose_lesson`) (done 2026-10-26, pending contract review)
- [x] A Agent I/O (`contracts/agents.py`) and the validated `Pick` (`contracts/pick.py`) (done 2026-10-26, pending contract review)
- [x] B Synthetic data generator `data/synthetic.py` (done 2026-10-27): 3 seasons x 18 weeks, 32 teams, team stats, QB logs, 2 books x open/close odds on 3 markets, RAG text, upcoming slate; deterministic by seed; `python -m data.synthetic`
- [~] B Odds math: conversions, two-way vig removal and EV done in `contracts/odds.py` with tests; still to do: multi-way markets, alternative de-vig methods, odds-mcp wiring
- [ ] C Metric definitions: log loss, Brier, CLV, flat-stake ROI + confidence intervals
- [ ] ? `docs/CONTRIBUTING.md` and a one-page brief per area (what exists, what's stubbed, definition of done)
- [ ] ? 45-minute contract review with everyone before code depends on the contracts

## Phase 1: Vertical slice (Weeks 2–3). Gate: one question runs end to end to a ranked pick
- [x] D `stats-mcp`, `odds-mcp`, `model-mcp` over the database (done 2026-10-27; MCPServer from mcp 2.x; odds read from the `odds` table, live Odds API ingest still Phase 2)
- [x] C Elo baseline `elo_v1` and logistic regression `logreg_v1` (`model/features.py`, `model/logreg.py`); `logreg_v3` (QB + injury burden) log loss 0.631; none beats the market close (0.610)
- [~] C Walk-forward moneyline backtest done (`model/backtest.py`: log loss, Brier, ROI + bootstrap CI, CLV); spread/total markets still to do
- [x] B Point-in-time feature pipeline (+ leakage test) (`model/features.py`, 2026-10-31)
- [x] B RAG index: real nflverse injury reports (`data/injuries.py`, `rag/index.py`, context-mcp), TF-IDF retrieval, point-in-time (2026-11-02); news/embeddings still to do
- [x] A Orchestrator (single session, live run verified 2026-11-01) + Stats/Odds/Model/Context agents; hand-offs and prompts
- [~] A Guardrail: `agents/guardrail.py` checks picks against logged tool calls (done, tested); wired into the orchestrator via `agents/picks.py`, verified in a live run
- [ ] A Decision-log hooks: every run writes `agent_runs`, `tool_calls`, `picks`
- [x] D Streamlit shell showing ranked picks, edge size and reasoning (done 2026-10-31, `app/main.py`; run button untested live)
- [ ] C Synthetic-data version of the offline demo model (see Demo mode below)

## Phase 2: Real data (Week 4). Gate: a past-slate agent run matches the backtest numbers
- [~] B nflverse historical ingest done 2026-10-31 (`data/nflverse.py`, 2018-2026); `name_map` has teams only, players/other sources still to do
- [ ] B Odds API ingest with caching; credit budget tracked (D)
- [x] B Injury reports and news RSS in the RAG index (`data/injuries.py`, `data/news.py`); no backfill possible for news
- [ ] C Retrain on real data, rerun walk-forward backtest, reconcile with an agent run
- [x] C Grading job: fill `pick_outcomes` (done 2026-10-31, `model/grading.py`)
- [ ] A Prompt tuning on real data; collect failure cases
- [ ] A/C Memory tool, read-only `recall_lessons` over `lessons` (confirmed lessons only)

## Phase 3: Harden (Week 5). Gate: code freeze
- [ ] D Response caching and offline mode; run with network off and zero odds credits
- [ ] A Guardrail tests (inject a fabricated number, confirm it is rejected)
- [ ] C+B Demo mode: model artifact trained on past seasons + frozen past-slate odds fixtures
- [ ] A+D Record-and-replay of LLM transcripts for the golden slate; live toggle
- [ ] D UI polish, "demo data" badge, backup video of a full run
- [ ] A (stretch) Memory tool can propose lessons as `pending`
- [ ] ? Code freeze a few days before presenting

## Phase 4: Paper trade and demo (Week 6). Demo day
- [ ] C One week of live paper trading, logged in `picks` / `pick_outcomes`
- [ ] C Weekly feedback report: calibration, CLV and ROI by market, edge bucket, model version
- [ ] C Write-up with honest results, including if there is no edge
- [ ] ? Slides and rehearsal on the golden past slate
- [ ] D Demo-day logistics (laptop, offline check, backup video)

---

## Cross-cutting (from day 1)
- [ ] Tests on odds math with known vig examples
- [ ] Point-in-time feature leakage test
- [ ] Golden-slate fixture for the demo
- [ ] Synthetic rows flagged `is_synthetic`, never used to train a real model
- [ ] Recommend-only: never place bets; staking guidance capped at 1–2% of bankroll

## Cut list if time runs short (cut in this order)
Gradient boosting → logistic regression (keep Elo) → separate Stats agent → Postgres/pgvector → nightly scheduler → memory tool → live paper trade (replay a past week instead)
