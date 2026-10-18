# Sports Edge Agents

A multi-agent system that compares a prediction model's win probabilities against sportsbook odds and flags bets with positive expected value (EV).

Built by a team of four as a 6-week class project. **The goal is a working demo.** A model that actually beats the betting market is a bonus, not a requirement.

> This project only recommends. It never places bets. See [Responsible use](#responsible-use).

---

## What it does

A user asks something like *"Any value on tonight's slate?"* and the system:

1. Pulls recent and historical team and player stats.
2. Pulls current odds across sportsbooks and converts them to no-vig implied probabilities.
3. Runs the prediction model to get its own probabilities.
4. Compares the two, retrieves relevant context (injuries, news, past notes), and returns ranked picks with reasoning and the size of the edge.

## Scope

**In scope (v1)**
- One league: NFL or NBA *(to be decided in week 1)*
- Pre-game markets: moneyline, spread, totals
- Backtest on past seasons; one week of live paper trading
- Streamlit app for the demo

**Out of scope**
- Live in-game betting
- Automated bet placement
- Player props
- Multiple leagues

## Architecture

```
                     User question
                          │
                ┌─────────▼──────────┐
                │ Orchestrator agent │  plans, delegates, rejects any number
                └─────────┬──────────┘  that doesn't trace to a tool call
      ┌──────────────┬────┴─────────┬───────────────┐
┌─────▼─────┐  ┌─────▼─────┐  ┌─────▼─────┐  ┌──────▼──────┐
│Stats agent│  │Odds agent │  │Model agent│  │Context agent│
└─────┬─────┘  └─────┬─────┘  └─────┬─────┘  └──────┬──────┘
┌─────▼─────┐  ┌─────▼─────┐  ┌─────▼─────┐  ┌──────▼──────┐
│ stats-mcp │  │ odds-mcp  │  │ model-mcp │  │  RAG index  │
└─────┬─────┘  └─────┬─────┘  └─────┬─────┘  └──────┬──────┘
      └──────────────┴──────┬───────┴───────────────┘
         DuckDB / Postgres: games, odds, features, embeddings
                            ▲
         Nightly ingest: league stats, odds API, news RSS
```

### MCP vs RAG

- **MCP servers for all numbers.** Stats, odds and model predictions are exact values and are queried through tools, never retrieved from a vector index.
- **RAG only for text.** Injury reports, news, and past pick notes are embedded in pgvector and searched semantically.

| Component | Purpose |
| --- | --- |
| `stats-mcp` | `get_team_games`, `get_player_logs`, `get_rest_days` over the game database |
| `odds-mcp` | `get_current_odds`, `get_line_history`, `implied_prob`; wraps and caches the odds API |
| `model-mcp` | `predict`, `backtest`, `model_info` served from the trained model |
| RAG index | Injury and news text, team notes, past pick write-ups |

## Modeling

- **Baseline:** Elo ratings, then logistic regression on point-in-time features. Gradient boosting only if time allows.
- **Edge:** remove the bookmaker margin, then compute expected value. Flag a bet only when EV clears a threshold (start at 3%).
- **Evaluation:** walk-forward backtests, log loss, Brier score, closing line value (CLV), and flat-stake ROI with confidence intervals.

Results are reported honestly, including if the model shows no edge.

## Data

| Source | Use | Cost |
| --- | --- | --- |
| `nflverse` / `nfl_data_py` or `nba_api` | Historical stats | Free |
| The Odds API (or similar) | Current and historical odds | Free tier, then credits |
| News and injury RSS | RAG index | Free |
| Synthetic generator | Development data for weeks 1–3 | Free |

All data is keyed by a canonical `game_id`, with a name-mapping table across sources.

## Tech stack

Python · Claude Agent SDK or LangGraph · MCP Python SDK (FastMCP) · DuckDB / Postgres + pgvector · pandas, scikit-learn · Streamlit · Docker Compose

## Team and ownership

Everyone builds every part together. Each area has one owner who answers when it breaks, can explain why it's built that way, and notices when it stops working.

| Area | Owner | Responsible for |
| --- | --- | --- |
| Agent design | TBD | Orchestrator and agents, prompts and hand-offs, guardrails |
| Enrichment | TBD | Schema, synthetic data, ingest, odds conversion, features, RAG index |
| Evaluation | TBD | Model, backtest, metrics, checking agent runs match the backtest |
| Deployment | TBD | Docker, MCP servers, scheduling, API keys and credits, app, demo day |

## Timeline (6 weeks)

| Week | Phase | Gate |
| --- | --- | --- |
| 1 | Agree on league, owners, schema, MCP tool signatures, synthetic data | All four sign off on the contracts |
| 2–3 | Build in parallel on synthetic data | One question runs end to end to a ranked pick |
| 4 | Swap in real data, retrain, rerun backtest | A past-slate run matches the backtest |
| 5 | Test and harden: caching, UI polish, backup video | Code freeze |
| 6 | Paper trade one week, write-up, slides, rehearse | **Demo day** |

### Protecting the demo

- Demo on a past slate that's already been run and checked, not live games.
- Cache odds and API responses so the demo works offline or out of credits.
- Record a backup video of a full run in week 5.
- Freeze code a few days before presenting.

## Responsible use

Sports betting is legal in some US states and not others. This system makes recommendations only and never places bets. Any staking guidance in the app is capped (1–2% of a bankroll per bet). If betting stops being fun, 1-800-GAMBLER is a free US helpline.
