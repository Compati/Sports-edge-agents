# Contributing

- **What's left:** [PLAN.md](../PLAN.md). **What happened:** [NOTES.md](../NOTES.md).
- Every push: add a new top entry to `NOTES.md` (date and time, what was done, decisions, known issues, next steps) and tick boxes in `PLAN.md`.

## Layout

| Dir | Contents | Area |
|---|---|---|
| `contracts/` | Pydantic models, tool signatures, `schema.sql` (frozen in Week 1; changes need a PR everyone reviews) | A/B |
| `data/` | DuckDB access module, synthetic generator, ingest, `name_map`, odds math | B |
| `mcp_servers/` | `stats`, `odds`, `model` FastMCP servers. Named `mcp_servers` so it never shadows the `mcp` SDK | D |
| `rag/` | Embeddings, index, retriever | B |
| `model/` | Elo, logistic regression, features, backtest, metrics, `artifacts/` for the demo model | C |
| `agents/` | Orchestrator, sub-agents, guardrails, decision-log hooks | A |
| `app/` | Streamlit UI | D |
| `fixtures/` | Frozen odds and transcripts for demo mode (committed) | B/C |
| `var/` | Local DuckDB and caches (git-ignored) | |

## Setup

Use **Python 3.11–3.13** (3.12 recommended). 3.14 fails to install because `nfl_data_py` pins an older numpy.

```bash
cp .env.example .env          # add keys; DEMO_MODE=1 replays the recorded run offline
python -m venv .venv && source .venv/bin/activate   # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
pytest && ruff check .
streamlit run app/main.py
```

Or `docker compose up` and open http://localhost:8501.

## Rules

- Recommend-only: nothing in this repo places bets.
- All numbers shown to the user must trace to a tool call (logged in `tool_calls`).
- Synthetic rows carry `is_synthetic` and never train a real model.
- Never commit `.env` or API keys.

## MCP servers

```bash
python -m data.synthetic                 # create var/sea.duckdb with fake data (once)
python -m mcp_servers.stats              # or odds / model; stdio, reads $DB_PATH
```

Tool arguments are nested: `{"request": {"game_id": "<a game_id from the games table>"}}`. Wrap every new tool with
`@tool_errors` (mcp_servers/common.py) or the caller only sees "Error executing tool".
