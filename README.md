# Sports Edge Agents

A multi-agent NFL moneyline tool that finds **line-shopping value**: a price at one sportsbook that beats the market's own consensus probability. It recommends only and never places bets (see [Responsible use](#responsible-use)).

Built by a team of four as a class project (demo Mon 30 Nov 2026, code freeze Wed 25 Nov).

## The finding that shapes the design

We backtested a logistic-regression model on 2020-2025 against the de-vigged closing line. **The model is worse than the market**: log loss 0.6296 vs 0.6070, flat-stake ROI -8.3% (95% CI -15.8% to -0.9%). Where the model disagrees with the market, the market is right.

So the system is **market-anchored**. Its probability for a game is the market's no-vig consensus (`model/anchor.py`, `MODEL_WEIGHT = 0.0`). The model is kept as a second opinion that the agents explain, never as an edge. A pick exists only when one book's price beats that consensus.

## What it does

Ask *"Which upcoming games have the best moneyline value?"* and the orchestrator:

1. Scans the slate (`scan_slate`): best price per side across books vs the no-vig consensus, with expected value and a tier.
2. Delegates to four specialist sub-agents: market, model, stats, context.
3. Drafts picks only for rows that have a tier, copying prices and probabilities exactly.
4. Passes the draft through a **guardrail** that rejects any number or claim that does not trace to a logged tool call.

An empty answer ("no value this week") is a valid result and is common.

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
                │ Orchestrator agent │  calls scan_slate, delegates, drafts picks
                └─────────┬──────────┘
      ┌──────────────┬────┴─────────┬───────────────┐
┌─────▼──────┐ ┌─────▼──────┐ ┌─────▼──────┐ ┌──────▼───────┐
│market_     │ │model_      │ │stats_      │ │context_      │
│analyst     │ │analyst     │ │analyst     │ │analyst       │
└─────┬──────┘ └─────┬──────┘ └─────┬──────┘ └──────┬───────┘
 odds-mcp       model-mcp       stats-mcp       context-mcp
      └──────────────┴──────┬───────┴───────────────┘
                 DuckDB (var/nfl.duckdb)
        ▲                                    ▲
 refresh: nflverse, The Odds API, news   decision log + guardrail → picks
```

- **Claude Agent SDK** orchestrator with sub-agents defined in `agents/orchestrator.py`. Each sub-agent sees only its own MCP server.
- **Four MCP servers** (`mcp_servers/`): stats, odds, model, context. Numbers come from tools, never from a vector index. Injury reports and news are text in the context server.
- **Decision log** (`agents/decision_log.py`): every tool call is stored with the agent that made it, its arguments and its result.
- **Guardrail** (`agents/guardrail.py`, `agents/picks.py`): every pick number must match a successful tool result; failed calls, invented doc ids and upgraded tiers are rejected. Rejections show up in the answer's caveats.

## Data

| Source | Use |
| --- | --- |
| nflverse | Games, results, injuries, historical closing lines (rebuilt on every refresh) |
| The Odds API | Live multi-book moneylines (1 credit per refresh, free tier 500/month) |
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
- `python -m model.grading`: grades picks once games are final (win/loss, profit units, closing-line value).
- `python -m model.slate_report`: weekly report of pre-kickoff snapshots, with picks broken out by tier. A verdict needs 50 graded games.

## Layout

| Dir | Contents |
| --- | --- |
| `contracts/` | Pydantic models, tool signatures, tiers, `schema.sql` |
| `data/` | DuckDB access, ingest (nflverse, odds API, news, injuries), refresh, collect |
| `mcp_servers/` | `stats`, `odds`, `model`, `context` servers (named so they never shadow the `mcp` SDK) |
| `model/` | Elo, logistic regression, anchor, backtest, grading, slate report |
| `agents/` | Orchestrator, sub-agents, decision log, guardrail, picks, demo replay |
| `app/` | Streamlit UI |
| `demo/` | Recorded run for demo mode |
| `collected/` | Cloud-collected data that cannot be rebuilt |
| `var/` | Local DuckDB files (git-ignored) |

See [PLAN.md](PLAN.md) for what is left, [NOTES.md](NOTES.md) for the dated log and [docs/CONTRIBUTING.md](docs/CONTRIBUTING.md) for team conventions.

## Known limits

- The model does not beat the market; picks come from line shopping only.
- Moneyline only. Spreads and totals are not wired to live books.
- Tiers are uncalibrated and the sample is small.
- Docker is verified for demo mode and the report tab. "Run agents" in the container needs `ANTHROPIC_API_KEY` in `.env` (the container has no Claude Code login).

## Responsible use

Sports betting is legal in some US states and not others. This system makes recommendations only and never places bets. Any staking guidance in the app is capped (1-2% of a bankroll per bet). If betting stops being fun, 1-800-GAMBLER is a free US helpline.
