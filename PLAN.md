# PLAN: what needs to be done

Living checklist for everyone on the project. Tick boxes as work lands, and add an entry to [NOTES.md](NOTES.md) with every push.
The README describes *what* we're building; this file tracks *what's left*.

**Legend:** `[ ]` todo · `[~]` in progress · `[x]` done · Owner tags: **A** Agent design · **B** Enrichment · **C** Evaluation · **D** Deployment · **?** unassigned
**Staffing variant in use:** TBD (A = four people from day 1, B = solo, C = one founder builds the foundation, then others join by phase)

---

## Status and next steps (updated 2026-11-17 night; demo 30 Nov, freeze 25 Nov)

**Done (all pushed, CI green, 263 tests):** everything in the 2026-11-01 list, plus the weekly graded pick cycle on GitHub Actions (with 10 crons, since GitHub starts runs hours late),
Kalshi and Polymarket tools, a data-freshness tool with a code-enforced stale-price cap, public hosting (`docs/HOSTING.md`: gated live runs, replay, run download, a committed history snapshot so a cold start
builds the database in about 20 s), and the agent restructure: three agents (orchestrator, `context_analyst`, `skeptic`), the numeric specialists as tools, claims checked in code, confidence moves tagged
backed or unbacked. Live-tested on Haiku and Sonnet. Details in NOTES.md ("RESUME HERE" at the top).

**Still to do, in order**
1. ~~Incident log~~ done: `docs/INCIDENTS.md` (5 induced, 14 discovered). Keep adding entries as things break or experiments run.
2. **Verify hosting** on the live URL with the checklist in `docs/HOSTING.md`; put the URL in README.md.
3. **Verify the first scheduled run on the new prompts** (Thursday 19 Nov) and the interactive "Ask the agents" path. Ask path: tested live 18 Nov (`docs/EVALUATION.md` R10); works on Sonnet, returns 0 value picks on Haiku until `DraftPick.side` is fixed.
4. **Ablation**: code baseline vs full agent vs no skeptic on graded games (`game_analysis`); unbacked vs backed confidence moves once about 50 games are graded. Behavioural version done 18 Nov on 13 live runs (`docs/EVALUATION.md` R8): removing the skeptic or context analyst changes no more decisions than a rerun. The graded version cannot reach 50 games before the freeze.
5. **Re-record the demo replay** (it still shows the old five-specialist structure); slides, write-up, rehearsal, backup video.
6. **Teamwork evidence**: teammates commit real work (incident entries, slides, review).
7. **23-25 Nov:** freeze work only. No new features after the 25th.
**Parked (post-demo):** spreads and totals, player props, other sports, tier calibration, a durable run store.

---

## Planning notes from the start of this stretch (planned 2026-11-01)

**Routine at the start of a session (10 minutes):** `git pull`, `python -m data.collect import --db var/nfl.duckdb`,
`python -m data.refresh --db var/nfl.duckdb`, `python -m model.slate_report --db var/nfl.duckdb`. Week 8
games will have been played, so this gives the first graded snapshots (still under the 50-game bar).

**Decisions (answered 2026-11-01)**
1. Multi-agent is **required**: build real sub-agents. It is now the top engineering item.
2. Demo is **Monday 30 November**. Code freeze **Wednesday 25 November**; 26-29 is buffer (US holiday on
   the 26th). That is about three weeks of build time, so scope is cut accordingly (see Schedule).
3. The **Odds API key** will be obtained by the user (done 2026-11-01). It unlocks multi-book prices, line shopping, closing
   line value and the only realistic source of picks.
4. **Team of four, but the user is doing most of the work.** Keep tasks small and well documented so
   teammates can take pieces (see "Hand to teammates").

**Schedule (freeze 25 Nov, demo 30 Nov)**
- **Week of 2 Nov:** sync and first graded week; sub-agents (item 1); Odds API key and ingest the moment it
  exists (it is a new step in `data.refresh` and the cloud workflow).
- **Week of 9 Nov:** demo mode and the guardrail end-to-end test (item 2); app on the real database with
  the weekly report tab; Docker build check (item 3).
- **Week of 16 Nov:** multi-book scan, line shopping, CLV (needs the key); README and notes cleanup
  (item 4); first read of the slate report once it passes 50 games (about 22 Nov).
- **23-25 Nov:** freeze work only: rehearsal on the golden slate, backup video, bug fixes. No new features
  after the 25th.

**Cut to fit three weeks:** spread and total markets, model improvements (late-season feature, opponent
adjustment), the memory tool and lessons, embeddings. They stay in the parked list for after the demo.

**Hand to teammates (small, independent, no deep context needed)**
- Sign up for the Odds API, confirm the free tier covers NFL, put the key in `.env` and add it as the GitHub
  repository secret `ODDS_API_KEY` (Settings, Secrets and variables, Actions).
- Slides and the write-up: the material is in NOTES.md (gap analysis, design, results) and the README once
  rewritten. The honest-negative-result story is the core of the talk.
- Run the app from a fresh clone on another machine and report what breaks; try the Docker image.
- Demo rehearsal and a screen-recorded backup video once demo mode exists.
- Review the rewritten README for accuracy; do the 45-minute contract review (or formally drop it).

**Work, in order**
1. **[x] Sub-agents (required) � done 2026-11-01.** Use the Agent SDK's `agents=` definitions: a market/odds analyst, a model
   analyst and a context analyst, with the orchestrator delegating and combining. Log which agent made
   each tool call (`tool_calls.agent`), keep the guardrail and pick tracing unchanged. Done when a live
   run shows delegations, the log attributes calls, and tests cover the attribution.
2. **[x] Demo mode � done 2026-11-01.** A committed golden fixture (one past week of real data in a small database slice), a
   recorded agent run (final answer plus tool-call log) that replays with no model and no network, a
   `DEMO` switch and badge in the app, and the guardrail end-to-end test (inject a fabricated number,
   confirm it is dropped and reported). Done when the app runs the whole demo offline.
3. **[x] App and Docker verified 2026-11-01.** Point the app at the real database, add a "Weekly report" tab (slate report) and a
   market-view table, run the "Run agents" button live, and build the Docker image once with
   `ANTHROPIC_API_KEY` passed through. Done when a fresh clone demonstrates the app.
4. **[x] README done 2026-11-01 (NOTES.md split deliberately left, optional).** Rewrite the README for the market-anchored design and the real architecture;
   split NOTES.md (keep the latest entries, archive the rest) so it can be scanned.
5. **[x] Cleanups done 2026-11-01** (unused tables dropped, `computed` source label, contracts trimmed): drop or document the unused tables, fix the `implied_prob` source label, rename
   or document `Pick.model_p`, resolve the stale PLAN decisions.

**[x] Key arrived 2026-11-01: moneyline multi-book ingest done (spreads/totals, CLV still open).** Was: Odds API ingest as a new step in `data.refresh` and the cloud workflow (key as a
repository secret), then multi-book `scan_slate` rows, CLV, and spreads and totals.

**Post-demo (parked):** spreads and totals. Rerun `model.gap_analysis` on historical spread/total lines
first; scan_slate, tiers, the guardrail match and Odds API ingest are all moneyline-only today.

**Post-demo (parked):** Kalshi / Polymarket prediction-market prices as a cross-check on the sportsbook
consensus; see `docs/IDEAS-prediction-markets.md` (unverified, start with a read-only prototype).

**Checkpoints:** about 22 November, the slate report passes 50 games, so read the first verdict (does the
market win when the model disagrees?). Code freeze a few days before the demo.

---

## Where we are (re-planned 2026-11-01)

**Built and verified:** contracts and schema, synthetic + real nflverse data (2018-2026), 4 MCP servers
(stats, odds, model, context), Elo and `logreg_v3`, point-in-time features, walk-forward backtest with a
market baseline, grading, a single-session orchestrator with decision-log hooks, a guardrail, injury
and news RAG, a Streamlit page, market-anchored reframe. Live agent runs work end to end. CI is green
on every push. 174 tests (2026-11-01).

**Finding that shapes the rest of the plan:** the model does not beat the closing line (log loss 0.630
vs 0.607) and its disagreements with the market carry no information (`python -m model.gap_analysis`).
The product is therefore market-anchored: it reports the market's probability, uses the model as a
labelled second opinion, and flags a bet only when a book's price beats the market consensus. With one
price source (nflverse) it returned no picks; since 2026-11-01 multi-book quotes make line-shopping picks possible. README goal: a working demo; beating the market is a bonus.

**Priorities, in order**
1. ~~**Weekly refresh job**~~ DONE 2026-11-01 (`python -m data.refresh`; scheduled on GitHub Actions 2026-11-01: `.github/workflows/refresh.yml`, `data/collect.py`) (results, injuries, `injury_load`, news, grading). Every week missed loses
   news for good, and the demo needs current data.
2. ~~**Prospective evaluation log**~~ DONE 2026-11-01 (`model.slate_log`, `model.slate_report`; evidence accrues weekly): each week, store `scan_slate` (market, model, gap, assessment) before
   kickoff, then grade it. This replaces "paper-trade picks" (there will be few picks) and tests the
   gap finding out of sample. It is also the Phase 4 weekly feedback report.
3. ~~**Demo mode**~~ DONE 2026-11-01: frozen golden past slate, recorded agent transcript, offline run, "demo data" badge,
   plus the guardrail end-to-end test (inject a fabricated number). Needed for a reliable class demo.
4. ~~**Odds API**~~ DONE 2026-11-01 for moneyline (spreads and totals parked): second and later books enable line shopping, the only source of
   picks in the reframe, and open lines for CLV. Then spreads and totals.
5. **Model improvements**, judged by `model.gap_analysis` (late-season rest/clinch first).
6. Housekeeping: README rewrite and Docker check DONE 2026-11-01; contract review still open.

**Cut / deprioritised:** memory tool and lessons, Postgres/pgvector, embeddings, gradient boosting,
nightly scheduler beyond item 1.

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
- [x] Staffing: team of four, user doing most of the work for now (2026-11-01); owners per area not assigned
- [x] Get The Odds API key (done 2026-11-01; in `.env` and the GitHub secret; free tier 500 credits/month, 1 credit per refresh; historical odds not used)

## Blocked / waiting on
- Nothing blocked. (The Odds API key arrived 2026-11-01.)

## Parked items (now scheduled in the priorities above)
- [x] (done 2026-11-01, `data/refresh.py`) **Weekly refresh job**: one command to update nflverse results, injuries, `injury_load`, news, then grade finished picks. Without it the data and the news archive go stale (news cannot be backfilled; every missed run is lost).
- [ ] **Spread and total markets**: extend `predict`, `backtest` and `scan_slate` beyond moneyline (needs a margin model).
- [x] Odds API ingest, moneyline only (done 2026-11-01, `data/odds_api.py`); open lines for CLV and spreads/totals still to do

---

## Phase 0: Foundations (Week 1). Gate: all sign off on the contracts
- [x] ? Repo scaffold: `contracts/ data/ mcp_servers/ rag/ model/ agents/ app/ tests/ docs/` (done 2026-10-26; `mcp_servers` not `mcp` to avoid shadowing the SDK)
- [x] D `docker-compose.yml`, `.env.example`, CI (lint + pytest): CI green on every push since 2026-10-26; Docker image built and verified 2026-11-01
- [x] B `contracts/schema.sql`: games, team_stats, player_logs, name_map, odds (+ `line_history` view), features, predictions, model_versions, rag_docs (done 2026-10-26, pending contract review; features, predictions and model_versions dropped 2026-11-01, unused)
- [x] B Decision-log tables: agent_runs, tool_calls, picks, pick_outcomes, lessons, with `is_synthetic` flags (done 2026-10-26, pending contract review)
- [x] A MCP tool signatures as Pydantic models + registry in `contracts/tools.py` (the 9 README tools plus `recall_lessons` / `propose_lesson`) (done 2026-10-26, pending contract review)
- [x] A Agent I/O (`contracts/agents.py`) and the validated `Pick` (`contracts/pick.py`) (done 2026-10-26, pending contract review)
- [x] B Synthetic data generator `data/synthetic.py` (done 2026-10-27): 3 seasons x 18 weeks, 32 teams, team stats, QB logs, 2 books x open/close odds on 3 markets, RAG text, upcoming slate; deterministic by seed; `python -m data.synthetic`
- [~] B Odds math: conversions, two-way vig removal and EV done in `contracts/odds.py` with tests; still to do: multi-way markets, alternative de-vig methods, odds-mcp wiring
- [x] C Metric definitions: log loss, Brier, CLV, flat-stake ROI + bootstrap CI (`model/backtest.py`, market baseline added 2026-11-01); CLV empty on real data until the Odds API gives open lines
- [~] ? `docs/CONTRIBUTING.md` exists; the one-page brief per area (what exists, what's stubbed, definition of done) is still to do
- [ ] ? 45-minute contract review with everyone before code depends on the contracts

## Phase 1: Vertical slice (Weeks 2–3). Gate: one question runs end to end to a ranked pick
- [x] D `stats-mcp`, `odds-mcp`, `model-mcp` over the database (done 2026-10-27; MCPServer from mcp 2.x; odds read from the `odds` table, live Odds API ingest still Phase 2)
- [x] C Elo baseline `elo_v1` and logistic regression `logreg_v1` (`model/features.py`, `model/logreg.py`); `logreg_v3` (QB + injury burden) log loss 0.631; none beats the market close (0.610)
- [~] C Walk-forward moneyline backtest done (`model/backtest.py`: log loss, Brier, ROI + bootstrap CI, CLV); spread/total markets still to do
- [x] B Point-in-time feature pipeline (+ leakage test) (`model/features.py`, 2026-10-31)
- [x] B RAG index: real nflverse injury reports (`data/injuries.py`, `rag/index.py`, context-mcp), TF-IDF retrieval, point-in-time (2026-10-31); news/embeddings still to do
- [x] A Orchestrator (single session, live run verified 2026-11-01) + Stats/Odds/Model/Context agents; hand-offs and prompts
- [x] A Guardrail: `agents/guardrail.py` checks picks against logged tool calls; wired in via `agents/picks.py`, verified live and by end-to-end tests (2026-11-01)
- [x] A Decision-log hooks: every run writes `agent_runs`, `tool_calls`, `picks` (`agents/decision_log.py`, verified live)
- [x] D Streamlit shell showing ranked picks, edge size and reasoning (done 2026-10-31, `app/main.py`; run button verified live 2026-11-01)
- [x] C Offline demo: superseded by a recorded real run (2026-11-01, `demo/golden_run.json`)

## Phase 2: Real data (Week 4). Gate: a past-slate agent run matches the backtest numbers
- [~] B nflverse historical ingest done 2026-10-31 (`data/nflverse.py`, 2018-2026); `name_map` has teams only, players/other sources still to do
- [x] B Odds API ingest, moneyline (2026-11-01): append-only rows, 1 credit per refresh, free tier 500/month; spreads/totals parked
- [x] B Injury reports and news RSS in the RAG index (`data/injuries.py`, `data/news.py`); no backfill possible for news
- [x] C Retrain on real data, rerun walk-forward backtest, reconcile with an agent run (agent calls `backtest`; its numbers match `model.gap_analysis`)
- [x] C Grading job: fill `pick_outcomes` (done 2026-10-31, `model/grading.py`)
- [x] A Prompt tuning on real data: tracing, injuries/news, market anchoring, context_analyst for every discussed game, tiers (2026-11-01)
- [ ] A/C Memory tool, read-only `recall_lessons` over `lessons` (confirmed lessons only): parked, post-demo

## Phase 3: Harden (Week 5). Gate: code freeze
- [x] D Offline mode: demo mode runs with no network, model or credits (2026-11-01)
- [x] A Guardrail tests (fabricated price/probability, invented doc id, failed calls, tier upgrade) (2026-11-01, `tests/test_demo.py`)
- [x] C+B Demo mode: recorded real run replayed offline (2026-11-01); no separate model artifact needed
- [x] A+D Record-and-replay of the golden run; live toggle is `DEMO_MODE` (2026-11-01)
- [~] D Demo badge done; UI polish and the screen-recorded backup video still to do
- [ ] A (stretch) Memory tool can propose lessons as `pending`
- [ ] ? Code freeze a few days before presenting

## Phase 4: Paper trade and demo (Week 6). Demo day
- [ ] C One week of live logging: `scan_slate` snapshots before kickoff (market, model, gap) graded after the games, plus any `picks`. Few or no picks expected with one book (see priority 2)
- [~] C Weekly feedback report built (`model.slate_report`, by tier; Weekly report tab in the app), waiting for 50 graded games: calibration, log loss vs market, gap-bucket outcomes, CLV (needs open lines) and ROI of any picks, by model version
- [x] C Independent evaluation (2026-11-19, `docs/EVALUATION.md`): outcomes vs a like-for-like baseline, lesson-loop audit, value-tier replay, claim-check probes, live consistency/ablation/attack runs, Ask path, groundedness
- [x] C Answer-keyed decision test (2026-11-22, `docs/EVALUATION.md` R13): 10 cases and answers by Codex, locked before any run; 8/10 vs rules 6 (pass); per-agent rule baselines, break-it, judge checks
- [x] C Re-test after the review fixes (2026-11-24, R14) and the final run before the lock (2026-11-25, R15): held-out set 10/10 vs rules 3, one prompt 9; control audit 55/55 rules protected; Week 12 rehearsal; Week 11 graded
- [~] C Write-up with honest results (Week 9 done: docs/week-09-results.md; add a section per week): no edge over the closing line, the gap analysis, and the market-anchored design (`NOTES.md` has the material)
- [ ] ? Slides and rehearsal on the golden past slate
- [ ] D Demo-day logistics (laptop, offline check, backup video)

---

## Cross-cutting (from day 1)
- [x] Tests on odds math with known vig examples
- [x] Point-in-time feature leakage test (`tests/test_features.py`, `tests/test_injury_load.py`, `tests/test_context.py`)
- [x] Golden-run fixture for the demo (`demo/golden_run.json`; a recording, not a database slice)
- [x] Synthetic rows flagged `is_synthetic`; real data lives in its own database file (`var/nfl.duckdb`)
- [x] Recommend-only: never place bets; disclaimer on every answer (staking guidance capped at 1–2% of bankroll)

## Cut list if time runs short (cut in this order)
Gradient boosting → logistic regression (keep Elo) → separate Stats agent → Postgres/pgvector → nightly scheduler → memory tool → live paper trade (replay a past week instead)
