# Dev log

Newest entry first. Add an entry with every push: what was done (and the commit), decisions, known issues, next steps.
Task checklist lives in [PLAN.md](PLAN.md).

---

## 2026-10-26 (evening) — Repo scaffolded

**What was done**
- Created package dirs (`contracts data mcp_servers rag model agents app`), `tests/`, `docs/`, `var/`.
- Added `pyproject.toml` (deps + dev extras), `.gitignore`, `.env.example`, `Dockerfile`, `docker-compose.yml`, GitHub Actions CI (ruff + pytest), placeholder Streamlit page, `docs/CONTRIBUTING.md`, and a smoke test that every package imports.
- Local `.venv` on Python 3.12: install OK, 8 tests pass, ruff clean.
- Last push: `a848fb4` (scaffold) on origin/main; a follow-up commit restored three lines from the original `.gitignore` that the scaffold had overwritten (`data/raw/`, `cache/`, `.DS_Store`).

**Decisions made**
- MCP servers live in `mcp_servers/`, not `mcp/`, so they can't shadow the `mcp` SDK.
- Python pinned to `>=3.11,<3.14`.

**Known issues**
- Python 3.14 (this machine's default) can't install the deps because `nfl_data_py` pins an older numpy. Use 3.12.
- Docker build and the CI workflow have not been run.
- `claude-agent-sdk>=0.1` and `mcp>=1.0` are loose lower bounds; pin exact versions once the skeleton works.

**Next steps**
1. Commit and push the scaffold; confirm CI passes on GitHub.
2. Pick staffing variant and owners; get an Odds API key.
3. Write `contracts/schema.sql`, the Pydantic tool models and the `Pick` object.
4. Build the synthetic data generator and odds math with tests.

---

## 2026-10-26 (later) — Core decisions made

**What was done**
- Recorded the decisions in `PLAN.md`. Nothing is committed or pushed yet.

**Decisions made**
- League: NFL. Agent framework: Claude Agent SDK.
- Database: DuckDB only behind a thin data-access module (Postgres/pgvector can be swapped in later).
- Odds: nflverse closing lines for backtests, The Odds API free tier for current odds, frozen fixtures for the demo.

**Known issues**
- Odds API pricing came from third-party sources and conflicts on whether the free tier includes historical data. Needs checking against the provider's own page.

**Next steps**
1. Pick the staffing variant and area owners.
2. Get an Odds API key and confirm the free-tier terms.
3. Scaffold the repo, then freeze the contracts.

---

## 2026-10-26 — Repo cloned, plan and tracking docs written

**What was done**
- Cloned `Compati/Sports-edge-agents` into `apps/sports-edge-agents` (it contained only `README.md`).
- Planned the build: phases for the 6-week timeline, a four-person split, a solo plan, and a hybrid where one person builds a foundation and the others join by phase.
- Added the plan for a decision log (agent runs, tool calls, picks, graded outcomes, model versions, lessons) so past predictions feed back into the project.
- Added the plan for a narrow, read-mostly memory tool for the orchestrator, and an offline demo mode (local model on past data, frozen odds, replayed LLM transcripts, no API calls).
- Created `PLAN.md` and `NOTES.md`.
- Last push: none yet (nothing committed).

**Decisions made**
- None final. Recommendations: NFL, Claude Agent SDK, DuckDB only. All still open in `PLAN.md`.

**Known issues**
- No code yet. Owners for areas A–D and the staffing variant are undecided.

**Next steps**
1. Settle the open decisions in `PLAN.md` (league, framework, database, staffing, odds API).
2. Scaffold the repo layout, CI and `docker-compose`.
3. Freeze the contracts: schema (incl. decision-log tables), MCP tool signatures, agent I/O and the `Pick` object.
4. Build the synthetic data generator and odds math, then the skeleton that answers one question end to end.
