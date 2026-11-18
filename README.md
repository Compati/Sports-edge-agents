# Sports Edge Agents

A multi-agent NFL moneyline tool that finds **line-shopping value**: a price at one sportsbook that beats the market's own consensus probability. It recommends only and never places bets (see [Responsible use](#responsible-use)).

Built by a team of four as a class project (demo Mon 30 Nov 2026, code freeze Wed 25 Nov).

**Live app: https://sports-edge-agents.streamlit.app/** (a public demo: the Predictions, Performance and Weekly report tabs, plus a replay of a recorded run. Live agent runs spend API credit, so they are passcode-gated; see [docs/HOSTING.md](docs/HOSTING.md). Free hosting sleeps when idle: open it a few minutes before you need it.)

## The finding that shapes the design

We backtested a logistic-regression model on 2020-2025 against the de-vigged closing line. **The model is worse than the market**: log loss 0.6296 vs 0.6070, flat-stake ROI -8.3% (95% CI -15.8% to -0.9%). Where the model disagrees with the market, the market is right.

So the system is **market-anchored**. Its probability for a game is the market's no-vig consensus (`model/anchor.py`, `MODEL_WEIGHT = 0.0`). The model is kept as a second opinion that the agents explain, never as an edge. A pick exists only when one book's price beats that consensus.

## What it does

Ask *"Which upcoming games have the best moneyline value?"* and the orchestrator:

0. Checks the data is current (`get_data_freshness`): the age of the sportsbook prices, exchange quotes, injury reports, news and results. Stale sportsbook prices (over 6 hours old) lower the confidence cap in code, and the agents must say so.
1. Scans the slate (`scan_slate`): best price per side across books vs the no-vig consensus, with expected value and a tier.
2. Calls the data tools itself (prices, exchanges, rest and form, backtest) and delegates the judging to two agents: `context_analyst` (reads injury reports and news) and `skeptic` (argues against the picks).
3. Drafts picks only for rows that have a tier, copying prices and probabilities exactly.
4. Passes the draft through a **guardrail** that rejects any number or claim that does not trace to a logged tool call.

An empty answer ("no value this week") is a valid result and is common.

### Kalshi and Polymarket tools

Two prediction markets list a contract per team that pays 1 if the team wins, so a price is a probability
with no sportsbook vig. The `exchanges` MCP server gives the agents that second view: `get_kalshi_market`,
`get_polymarket_market` (each game's bid, ask and normalized home probability, with volume or liquidity) and
`compare_exchanges_to_books` (both venues next to the sportsbook consensus, with a flag when they differ by 5+
points). The orchestrator calls them directly, and the skeptic checks them. A quote from a wide, empty or thin
book comes back `usable: false`, and a game the venue has not listed yet comes back null. Prices are ingested
into their own `exchange_quotes` table by `data.kalshi` and `data.polymarket` (steps of `data.refresh`), never
into `odds`, so an exchange never counts as a sportsbook in `scan_slate`, the tiers or any pick. The agents
weigh the exchanges themselves; nothing blends them in.

### The weekly pick cycle (every game, graded, learned from)

It runs on a schedule (below), or by hand with `python -m agents.predictor` (one week at a time;
`--season 2026 --weeks 9` picks a specific one, `--slate early` only the games before Sunday's inactives). Each
run only picks games that have not kicked off and have no pre-kickoff pick yet. Each run:

1. **Refreshes** results, sportsbook / Kalshi / Polymarket prices, **grades last week's picks** and **writes
   lessons** from the record (the `data.refresh` steps `nflverse`, `odds`, `kalshi`, `polymarket`,
   `grade_predictions`, `lessons`; `--no-refresh` skips them).
2. **Picks every game** with the full multi-agent team. The orchestrator reads the market baseline for each
   game (`predict_slate`: favourite, sportsbook-based probability, a baseline confidence and a cap on what the
   evidence supports), then **reviews**: active lessons, the track record and its own graded misses with the
   reasoning it wrote (`memory` server). It reads one compact evidence row per game (`get_game_evidence`: the
   baseline, every source, form, rest, line movement), then delegates to two agents that really judge:
   `context_analyst` returns a structured verdict on what the injury reports and news mean for each game, and
   `skeptic` (sent only the games that code marks as worth it) argues against the market favourite with its own
   evidence. The orchestrator rules between them and the market. It returns a winner, a **1-10 confidence** and
   the factors it used for each game, plus a written review of what it is changing because of last week.
3. **Stores** the picks. Code copies every number from the logged tool results, keeps the market baseline pick
   beside the agent's, and gives any skipped game the baseline pick, so no game is left out.

Confidence: level L means a win probability of 50+5(L-1) to 50+5L % (1 is a coin flip, 5 about 72%, 9 about
92%). The agent sets it, bounded by what the evidence allows (no market: at most 2; fewer than 3 sources: at
most 5). A pick against the market, or a confidence different from the baseline, must state its factors.

**Scheduled runs (GitHub Actions, no computer of yours involved).** `.github/workflows/weekly-picks.yml` runs:

| When (US Eastern, Nov-Jan) | Picks |
| --- | --- |
| Thursday 12:00 (backup 14:30) | the early slate: Thursday night, any Friday/Saturday game, and an early international Sunday game |
| Sunday 11:45 (backup 12:20) | every game still unpicked: the 1 p.m., late and Sunday/Monday night games, after inactives are out |

Each run first imports `collected/`, brings in results, injuries, news and prices, grades the previous picks and
rewrites the lessons, then picks, and commits the picks, prices and news back to `collected/` (private repo).
A backup or late run only picks what is still unpicked, so nothing is picked twice. Setup, once: add the
repository secrets `ANTHROPIC_API_KEY` and `ODDS_API_KEY` (Settings, Secrets and variables, Actions); each run costs
about a dollar of API credit. Times are UTC in the file and assume Eastern Standard Time: check them when the clocks
change. To see the picks locally: `git pull`, then `python -m data.collect import --db var/nfl.duckdb`. A lesson you
veto (`python -m model.memory reject <id>`) is recorded in `lessons_vetoed.txt`: commit it so the scheduled runs
honour it. To test it without using up the picks: Actions, Weekly picks, Run workflow, with **Dry run** ticked. It does
the full refresh and picks the games but commits nothing (so the scheduled runs still pick them) and uploads the
picks and log as the run's `dry-run` artifact. Without Dry run, a manual run is a real run.

**Grading and learning.** After kickoff, a pick scores +confidence if right and -confidence if wrong (a tie is 0),
and its confidence is read as a probability for a Brier score, next to the market baseline's own pick and
each source's probability. `model.memory` then reports hit rate and points per week, hit rate against what the
confidence implied per level, the agent against the market baseline, picks against the market, and which source
(books, exchanges, model) was closer. Clear gaps with enough games (8, or 5 for picks against the market) become
lessons ("high-confidence picks were overconfident: 55% vs 80% implied") that are active immediately and are
read by the next week's run; a lesson is withdrawn if the evidence fades, and `python -m model.memory reject
<id>` vetoes one for good. The app's **Predictions** tab shows the week's picks, the report card and the lessons.

### Confidence tiers

| Tier | Rule |
| --- | --- |
| strong | EV ≥ 3% and at least 3 books quoting the game |
| lean | EV 1-3%, or a bigger edge on a thin market (fewer than 3 books) |
| none | EV < 1%: not a pick |

Tiers are computed in code (`contracts/tiers.py`). The agent may lower a tier but never raise it, and the tier must appear on a row in a successful tool result. They are not yet calibrated: nothing shows strong beats lean until enough picks are graded.

## Architecture

```
                          User question
                               │
                     ┌─────────▼──────────┐
                     │ Orchestrator agent │  judge: decides winner + confidence
                     └─────────┬──────────┘
        ┌──────────────────────┼───────────────────────┐
  data tools (code)     ┌──────▼───────┐        ┌──────▼───────┐
  predict_slate         │context_      │        │skeptic       │
  get_game_evidence     │analyst       │        │(only flagged │
  odds, exchanges,      │verdict/game  │        │ games)       │
  stats, backtest,      └──────┬───────┘        └──────┬───────┘
  freshness, memory      context-mcp          context, odds, exchanges, stats
        └──────────────────────┴───────────────────────┘
                      DuckDB (var/nfl.duckdb)
   code checks every verdict and objection against the run's tool results (agents/analysis.py)
        ▲                                    ▲
 refresh: nflverse, The Odds API, news   decision log + guardrail → picks
```

- **Claude Agent SDK** orchestrator with two sub-agents defined in `agents/orchestrator.py`, each with scoped tools. The numeric specialists that used to be agents (market, exchanges, model, stats) became tools: they only restated tool output, so they were not deciding anything.
- **Two judging agents, checked by code** (`agents/analysis.py`): a key player in a verdict counts only if a retrieved document names them; an objection counts only if every piece of evidence is a retrieved document or a tool the skeptic really called. Two rules bind the orchestrator: no confidence above the baseline when a verified verdict reports a major impact on the favourite or a grounded high-severity objection exists, and no pick against the market without a verified verdict or an accepted grounded high objection. The checked record is stored per prediction in `game_analysis`, including a `move_backing` tag on every confidence move (`verdict`, `objection`, `lesson`, or `unbacked` when it rests only on the orchestrator's own discretion). Tagged, not restricted: graded games will show whether unbacked moves help.
- **Six MCP servers** (`mcp_servers/`): stats, odds, exchanges (Kalshi, Polymarket), model (also `predict_slate`), context, memory. Numbers come from tools, never from a vector index. Injury reports and news are text in the context server.
- **Decision log** (`agents/decision_log.py`): every tool call is stored with the agent that made it, its arguments and its result.
- **Guardrail** (`agents/guardrail.py`, `agents/picks.py`): every pick number must match a successful tool result; failed calls, invented doc ids and upgraded tiers are rejected. Rejections show up in the answer's caveats.

## Data

| Source | Use |
| --- | --- |
| nflverse | Games, results, injuries, historical closing lines (rebuilt on every refresh) |
| The Odds API | Live multi-book moneylines (1 credit per refresh, free tier 500/month) |
| Kalshi | Game-winner contract prices (public API, no key). A tool for the agents, never a bet |
| Polymarket | Game-winner market prices (public Gamma API, no key). Same use. Far-dated books are empty and ignored |
| News RSS | Context documents |

nflverse lags: games just played can still show as unplayed. `scan_slate` ignores nflverse quotes whenever live books quote the game, and the agents flag the lag.

`.github/workflows/refresh.yml` refreshes on a schedule and commits only data that cannot be rebuilt (`collected/`: news, live odds, slate snapshots).

## Quick start

Use Python 3.11-3.13 (3.12 recommended; 3.14 fails on `nfl_data_py`'s numpy pin).

```bash
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
cp .env.example .env     # add ANTHROPIC_API_KEY and ODDS_API_KEY
```

Build and refresh the real database:

```bash
python -m data.nflverse --db var/nfl.duckdb --start 2018 --end 2026
git pull && python -m data.collect import --db var/nfl.duckdb   # add the cloud-collected odds and snapshots
python -m data.refresh --db var/nfl.duckdb --from-season 2018
```

Run the app (it reads `.env` and uses `DB_PATH`; with no `DB_PATH` it uses `var/nfl.duckdb` when present, else the synthetic `var/sea.duckdb`):

```bash
streamlit run app/main.py
```

Tabs: **Ask the agents** (Run agents button, ranked picks with tier badges, tool-call trace) and **Weekly report** (how snapshots and graded picks did, current market view).

From the command line: `python -m agents.orchestrator "Which Week 9 games have the best moneyline value?"` (uses `DB_PATH` from `.env`).

### Demo mode (offline)

Set `DEMO_MODE=1` in `.env` and run `streamlit run app/main.py`. It replays a recorded real run (`demo/golden_run.json`) with no model or network calls. The guardrail and pick builder still run live on the recorded tool calls. Re-record with `python -m agents.demo record --db var/nfl.duckdb --run <run_id>`.

### Docker

```bash
docker compose up --build        # http://localhost:8501
```

Add `DEMO_MODE=1` in `.env` to replay the recorded run with no database or API key. For real data, build `var/nfl.duckdb` once (no Python needed on the host; it lands in the mounted `./var`):

```bash
docker compose run --rm app python -m data.nflverse --db var/nfl.duckdb --start 2018 --end 2026
docker compose run --rm app python -m data.collect import --db var/nfl.duckdb
docker compose run --rm app python -m data.refresh --db var/nfl.duckdb --from-season 2018
```

The app is only reachable from the machine running it (`127.0.0.1`), because it has no login and Run agents spends API credit.

### Tests

```bash
pytest && ruff check .
```

## Evaluation

- `python -m model.gap_analysis --db var/nfl.duckdb`: walk-forward model vs market, gap buckets, shrinkage sweep (the backtest itself is `model/backtest.py`, also served by the model server's `backtest` tool).
- `python -m model.edge_hunts [calibration|qb|injury|exchange|all] --db var/nfl.duckdb`: four more edge searches against the closing line (favourite calibration, QB-out flips, injury-load signal, exchanges vs books), each with an interval. Written up in [docs/INCIDENTS.md](docs/INCIDENTS.md), the incident log (induced and discovered entries).
- `python -m model.grading`: grades picks once games are final (win/loss, profit units, closing-line value).
- `python -m model.slate_report`: weekly report of pre-kickoff snapshots, with picks broken out by tier. A verdict needs 50 graded games.
- `python -m model.prediction_grading` then `python -m model.memory report`: grade the weekly picks and read the report card.

## Layout

| Dir | Contents |
| --- | --- |
| `contracts/` | Pydantic models, tool signatures, tiers, `schema.sql` |
| `data/` | DuckDB access, ingest (nflverse, odds API, Kalshi, Polymarket, news, injuries), refresh, collect |
| `mcp_servers/` | `stats`, `odds`, `model`, `context` servers (named so they never shadow the `mcp` SDK) |
| `model/` | Elo, logistic regression, anchor, consensus (books + exchanges), backtest, grading, slate report, prediction grading, memory |
| `agents/` | Orchestrator, the two judging agents, their checks (`analysis.py`), decision log, guardrail, picks, demo replay |
| `app/` | Streamlit UI |
| `demo/` | Recorded run for demo mode |
| `collected/` | Cloud-collected data that cannot be rebuilt |
| `var/` | Local DuckDB files (git-ignored) |

See [PLAN.md](PLAN.md) for what is left, [NOTES.md](NOTES.md) for the dated log, [docs/INCIDENTS.md](docs/INCIDENTS.md) for what broke and what we tried, and [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) for team conventions.

## Known limits

- The model does not beat the market; picks come from line shopping only.
- Moneyline only. Spreads and totals are not wired to live books.
- Kalshi and Polymarket list a game about a week ahead (Polymarket's earlier books are empty). Picks for a
  week that has no market yet rest on the model alone with confidence capped at 2, so pick each week as it
  starts. A tie is not scored as a hit or a miss (Kalshi settles it at 50 cents).
- Nothing yet shows that the exchanges beat the sportsbooks. The memory report compares their Brier scores
  once picks are graded, and a lesson says so when the gap is clear.
- Picks live in the local database (they are not collected in CI), so the grading and lesson steps need a local run (`agents.predictor` does it).
- Tiers are uncalibrated and the sample is small.
- Docker is verified for demo mode and the report tab. "Run agents" in the container needs `ANTHROPIC_API_KEY` in `.env` (the container has no Claude Code login).

## Responsible use

Sports betting is legal in some US states and not others. This system makes recommendations only and never places bets. Any staking guidance in the app is capped (1-2% of a bankroll per bet). If betting stops being fun, 1-800-GAMBLER is a free US helpline.
