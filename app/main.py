"""Streamlit app: ask the agents, then read the answer as modules (answer, metrics, picks, activity, trace).

Run:  streamlit run app/main.py
Reads the decision log (picks, agent_runs, tool_calls, pick_outcomes) from $DB_PATH.
"""
from __future__ import annotations

import asyncio
import hmac
import json
import os
import sys
import uuid
from pathlib import Path

import duckdb
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

# A host that only clones the repo (Streamlit Community Cloud) may not pip-install the project itself.
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from agents.demo import DEMO_DB, is_demo
from agents.run_export import export_json
from contracts.agents import DISCLAIMER
from data.bootstrap import bootstrap, database_ready
from data.db import connect, init_schema

load_dotenv(".env")  # real environment variables win; must run before DEMO and DB_PATH are read
DEMO = is_demo()
# Public hosting: anyone can open the page, so live agent runs (they spend API credit) need a passcode,
# and visitors get a replay of a recorded run in a database of their own. See docs/HOSTING.md.
PUBLIC = os.environ.get("PUBLIC_MODE") == "1"
MAX_LIVE_RUNS = int(os.environ.get("MAX_LIVE_RUNS", "5"))  # per unlocked session
MAX_PASSCODE_TRIES = 5  # per session
REAL_DB = "var/nfl.duckdb"
SYNTHETIC_DB = "var/sea.duckdb"


def default_db() -> str:
    """$DB_PATH if set, else the real nflverse database when it exists, else the synthetic one."""
    return os.environ.get("DB_PATH") or (REAL_DB if os.path.exists(REAL_DB) else SYNTHETIC_DB)


DB_PATH = DEMO_DB if DEMO else (os.environ.get("DB_PATH") or REAL_DB) if PUBLIC else default_db()


@st.cache_resource(show_spinner="First start: building the database (about a minute)...")
def ensure_database() -> str:
    """On a host that only has the repo, build the database once per server process (data/bootstrap.py).
    Locally the database already exists, so this does nothing unless AUTO_BOOTSTRAP=1."""
    if DEMO or database_ready(DB_PATH):
        return "ready"
    if PUBLIC or os.environ.get("AUTO_BOOTSTRAP") == "1":
        return bootstrap(DB_PATH)
    return "missing"


try:
    ensure_database()
except Exception as exc:  # noqa: BLE001 - say what failed instead of a stack trace
    st.error(f"Could not build the database: {exc}")
    st.stop()


@st.cache_resource(show_spinner=False)
def migrate_db() -> None:
    """Bring an older database up to the current schema (new columns) before the app reads it.
    Runs once per server process; skipped in demo mode, when the file is missing, or when busy."""
    if DEMO or not os.path.exists(DB_PATH):
        return
    try:
        conn = connect(DB_PATH)
    except duckdb.IOException:
        return
    try:
        init_schema(conn)
    finally:
        conn.close()


migrate_db()


# ---- data access ------------------------------------------------------------------------------

def run_db() -> str:
    """The database the Run tab reads: a visitor's own replay database, else the live one."""
    return st.session_state.get("run_db") or DB_PATH


def query_df(sql: str, params: list | None = None, db: str | None = None) -> pd.DataFrame:
    """Short-lived read-only connection, so the MCP servers and logger are never blocked."""
    try:
        conn = connect(db or DB_PATH, read_only=True)
    except duckdb.IOException:
        return pd.DataFrame()
    try:
        return conn.execute(sql, params or []).df()
    except duckdb.CatalogException:  # tables not created yet
        return pd.DataFrame()
    finally:
        conn.close()


def recent_runs() -> pd.DataFrame:
    return query_df(
        "SELECT run_id, started_at, status, question FROM agent_runs ORDER BY started_at DESC LIMIT 20",
        db=run_db())


def picks_for_run(run_id: str) -> pd.DataFrame:
    return query_df(
        "SELECT p.game_id, p.market, p.side, p.line, p.price_american AS price, p.tier, p.model_p, p.fair_p,"
        " p.edge, p.ev, p.reasoning, p.is_synthetic, o.result, o.clv, o.profit_units"
        " FROM picks p LEFT JOIN pick_outcomes o USING (pick_id) WHERE p.run_id = ?"
        " ORDER BY (p.tier = 'strong') DESC, p.ev DESC", [run_id], db=run_db(),
    )


def trace_for_run(run_id: str) -> pd.DataFrame:
    return query_df(
        "SELECT called_at, agent, tool, result_source, latency_ms, error FROM tool_calls"
        " WHERE run_id = ? ORDER BY called_at", [run_id], db=run_db(),
    )


def runs_performance() -> pd.DataFrame:
    """One row per finished run: wall-clock duration, tokens, tool-call count and mean latency."""
    df = query_df(
        "SELECT a.run_id, a.started_at, a.finished_at, a.status, a.demo_mode, a.input_tokens, a.output_tokens,"
        " a.total_cost_usd, a.model_usage, count(t.call_id) AS tool_calls, avg(t.latency_ms) AS avg_latency_ms"
        " FROM agent_runs a LEFT JOIN tool_calls t USING (run_id)"
        " WHERE a.finished_at IS NOT NULL"
        " GROUP BY a.run_id, a.started_at, a.finished_at, a.status, a.demo_mode, a.input_tokens, a.output_tokens,"
        " a.total_cost_usd, a.model_usage"
        " ORDER BY a.started_at DESC LIMIT 50", db=run_db(),
    )
    if df.empty:
        return df
    df["duration_s"] = (df["finished_at"] - df["started_at"]).dt.total_seconds()
    # NaN when neither count was recorded (runs made before token tracking)
    df["total_tokens"] = df[["input_tokens", "output_tokens"]].sum(axis=1, min_count=1)
    df["models"] = df["model_usage"].apply(lambda s: ", ".join(json.loads(s)) if isinstance(s, str) else None)
    return df


def usage_by_model(model_usage: object) -> pd.DataFrame:
    """One row per model from the SDK's per-model usage JSON (empty when none was recorded)."""
    if not isinstance(model_usage, str):
        return pd.DataFrame()
    return pd.DataFrame([{
        "model": name,
        "input tokens": u.get("inputTokens", 0),
        "output tokens": u.get("outputTokens", 0),
        "cache read": u.get("cacheReadInputTokens", 0),
        "cache write": u.get("cacheCreationInputTokens", 0),
        "cost (USD)": u.get("costUSD", 0.0),
    } for name, u in json.loads(model_usage).items()])


def fmt_cost(value: object) -> str:
    return f"${value:.4f}" if pd.notna(value) else "not recorded"


def agent_timing(run_id: str) -> pd.DataFrame:
    return query_df(
        "SELECT agent, count(*) AS calls, round(avg(latency_ms)) AS avg_ms, max(latency_ms) AS max_ms,"
        " count(*) FILTER (WHERE error IS NOT NULL) AS errors"
        " FROM tool_calls WHERE run_id = ? GROUP BY agent ORDER BY calls DESC", [run_id], db=run_db(),
    )


def fmt_tokens(value: float | None) -> str:
    return f"{int(value):,}" if pd.notna(value) else "not recorded"


# ---- modules -----------------------------------------------------------------------------------

def data_as_of() -> str:
    """When the newest sportsbook price in the live database was captured (UTC), for the public header."""
    df = query_df("SELECT max(captured_at) AS t FROM odds WHERE source = 'odds_api'")
    if df.empty or pd.isna(df.iloc[0]["t"]):
        return "no sportsbook prices loaded"
    return f"newest sportsbook price {df.iloc[0]['t']:%Y-%m-%d %H:%M} UTC"


def header() -> None:
    st.title("Sports Edge Agents")
    if PUBLIC:
        st.caption(f"Mode: public demo · data: {data_as_of()} · live agent runs are passcode-gated")
    else:
        st.caption(f"Mode: {'DEMO replay' if DEMO else 'live'} · Database: {DB_PATH}")
    if DEMO:
        st.warning(
            "DEMO MODE: replaying a recorded run of real Week 9 data. No model or network is used; "
            "the guardrail checks the recorded tool calls live."
        )
    st.caption(DISCLAIMER)


def public_locked_ask() -> None:
    """What a visitor sees: a replay of a recorded run in their own database, and a passcode box."""
    from agents.demo import golden_question, replay

    st.info(
        "Live agent runs are locked on the public site because each one spends API credit. Replay a recorded "
        "run of real Week 9 data (the guardrail re-checks it live), or browse the other tabs, which use the "
        "current data. The instructor or project owner can unlock live runs with the passcode."
    )
    st.text_input("Question (the recording answers this one)", golden_question(), disabled=True)
    if st.button("Replay recorded run", type="primary"):
        path = st.session_state.setdefault("replay_db", f"var/replays/{uuid.uuid4().hex}.duckdb")
        with st.spinner("Replaying..."):
            answer = replay(path)
        st.session_state["run_db"] = path
        st.session_state["run_id"] = answer.run_id
        st.session_state["summary"] = answer
        st.rerun()
    # The click is handled in a callback, which runs before this script reruns: the box stays open with its
    # message (a message drawn after the click would sit inside an expander that has already collapsed).
    message = st.session_state.get("passcode_msg")
    with st.expander("Instructor / owner access", expanded=bool(message)):
        st.text_input("Passcode", type="password", key="passcode_input")
        st.button("Unlock live runs", on_click=try_unlock)
        if message:
            st.error(message)


def try_unlock() -> None:
    tries = st.session_state.get("passcode_tries", 0)
    if tries >= MAX_PASSCODE_TRIES:
        st.session_state["passcode_msg"] = "Too many attempts in this session. Reload the page to try again."
    elif passcode_ok(st.session_state.get("passcode_input", "")):
        st.session_state["unlocked"] = True
        st.session_state.pop("passcode_msg", None)
    else:
        st.session_state["passcode_tries"] = tries + 1
        st.session_state["passcode_msg"] = "Wrong passcode."


def passcode_ok(entered: str) -> bool:
    expected = os.environ.get("APP_PASSCODE", "")
    return bool(expected) and hmac.compare_digest(entered.encode(), expected.encode())


def ask_module() -> None:
    if PUBLIC and not st.session_state.get("unlocked"):
        with st.container(border=True):
            st.subheader("Ask the agents")
            public_locked_ask()
        return
    with st.container(border=True):
        st.subheader("Ask the agents")
        col1, col_model, col2 = st.columns([4, 2, 1], vertical_alignment="bottom")
        with col1:
            if DEMO:
                from agents.demo import golden_question

                question = st.text_input("Question (the recording answers this one)", golden_question(),
                                         disabled=True)
            else:
                question = st.text_input("Question", "Which upcoming games have the best moneyline value?")
        with col_model:
            from agents.orchestrator import MODEL_CHOICES

            label = st.selectbox("Model", list(MODEL_CHOICES), disabled=DEMO,
                                 help="Used by the orchestrator and all specialist agents for this run.")
        with col2:
            if st.button("Replay recorded run" if DEMO else "Run agents", type="primary",
                         use_container_width=True):
                from agents.orchestrator import (
                    explain_failure,
                    run,  # imported lazily: needs the Claude SDK and an API key
                )

                if PUBLIC and st.session_state.get("live_runs", 0) >= MAX_LIVE_RUNS:
                    st.error(f"Live-run limit reached for this session ({MAX_LIVE_RUNS}). Reload to reset.")
                    return
                st.session_state["live_runs"] = st.session_state.get("live_runs", 0) + 1
                st.session_state.pop("run_db", None)  # read the live database again, not a replay
                with st.spinner("Agents are working..."):
                    try:
                        answer = asyncio.run(run(question, DB_PATH, model=MODEL_CHOICES[label]))
                    except Exception as exc:  # noqa: BLE001 - show auth/network problems, not a stack trace
                        st.error(f"Run failed: {explain_failure(exc)}")
                    else:
                        st.session_state["run_id"] = answer.run_id
                        st.session_state["summary"] = answer
                        st.rerun()


def answer_module() -> None:
    answer = st.session_state.get("summary")
    if answer is None:
        return
    with st.container(border=True):
        st.subheader("Answer")
        st.write(answer.summary)
        for c in answer.caveats:
            st.caption(f"⚠ {c}")


def kpi_module(run_id: str, picks: pd.DataFrame) -> None:
    """Headline numbers for one run: picks by tier, best EV, timing and tokens."""
    perf = runs_performance()
    row = perf[perf["run_id"] == run_id] if not perf.empty else perf
    strong = int((picks["tier"] == "strong").sum()) if not picks.empty else 0
    cols = st.columns(8)
    cols[0].metric("Strong picks", strong)
    cols[1].metric("Lean picks", len(picks) - strong)
    cols[2].metric("Best EV", f"{picks['ev'].max():+.1%}" if not picks.empty else "none")
    if row.empty:
        cols[3].metric("Duration", "running")
        cols[4].metric("Tool calls", "-")
        cols[5].metric("Cost", "-")
        cols[6].metric("Input tokens", "-")
        cols[7].metric("Output tokens", "-")
        return
    r = row.iloc[0]
    if r["demo_mode"]:
        st.caption("Demo replay: timings are for the replay, not a live model call.")
    cols[3].metric("Duration", f"{r['duration_s']:.0f} s")
    cols[4].metric("Tool calls", f"{int(r['tool_calls']):,}")
    cols[5].metric("Cost", fmt_cost(r["total_cost_usd"]))
    cols[6].metric("Input tokens", fmt_tokens(r["input_tokens"]))
    cols[7].metric("Output tokens", fmt_tokens(r["output_tokens"]))


def models_module(run_id: str) -> None:
    """Which models the run used, and what each one cost."""
    perf = runs_performance()
    row = perf[perf["run_id"] == run_id] if not perf.empty else perf
    with st.container(border=True):
        st.subheader("Models and cost")
        usage = usage_by_model(row.iloc[0]["model_usage"]) if not row.empty else pd.DataFrame()
        if usage.empty:
            st.info("No per-model usage was recorded for this run. It was made before cost tracking.")
            return
        st.dataframe(usage, width="stretch", hide_index=True,
                     column_config={"cost (USD)": st.column_config.NumberColumn(format="$%.4f")})
        st.caption("Input tokens include cached reads and writes. The cache columns show how much was cached.")


def picks_module(picks: pd.DataFrame) -> None:
    with st.container(border=True):
        st.subheader("Picks")
        if picks.empty:
            st.info("No picks flagged in this run. That is a valid answer: it means no edge cleared the threshold.")
            return
        if picks["is_synthetic"].any():
            st.warning("DEMO DATA: these picks come from synthetic games and odds.")
        for _, p in picks.iterrows():
            line = f" {p['line']:+g}" if pd.notna(p["line"]) else ""
            with st.container(border=True):
                badge = ":green[STRONG]" if p["tier"] == "strong" else ":orange[LEAN: lower confidence]"
                st.markdown(f"{badge} **{p['game_id']}** · {p['market']} · {p['side']}{line} @ {p['price']:+d}")
                c1, c2, c3 = st.columns(3)
                c1.metric("EV per unit", f"{p['ev']:+.1%}")
                c2.metric("Edge", f"{p['edge']:+.1%}")
                c3.metric("Our estimate / market", f"{p['model_p']:.1%} / {p['fair_p']:.1%}")
                st.write(p["reasoning"])
                if pd.notna(p["result"]):
                    st.caption(f"Graded: {p['result']} · {p['profit_units']:+.2f}u")


def activity_module(run_id: str) -> None:
    """Per-agent calls, latency and errors, as a table and a bar chart of average latency."""
    timing = agent_timing(run_id)
    with st.container(border=True):
        st.subheader("Agent activity")
        if timing.empty:
            st.caption("No tool calls were logged for this run.")
            return
        table, chart = st.columns([1, 1], gap="large")
        with table:
            st.dataframe(timing, width="stretch", hide_index=True,
                         column_config={"avg_ms": st.column_config.NumberColumn("avg latency (ms)"),
                                        "max_ms": st.column_config.NumberColumn("max latency (ms)")})
        with chart:
            st.caption("Average tool latency by agent (ms)")
            st.bar_chart(timing.set_index("agent")["avg_ms"], horizontal=True)
        errors = int(timing["errors"].sum())
        if errors:
            st.caption(f"{errors} tool call(s) failed in this run. See the trace below.")


def trace_module(run_id: str) -> None:
    with st.expander("Tool call trace"):
        st.dataframe(trace_for_run(run_id), width="stretch", hide_index=True)


def run_selector() -> str | None:
    runs = recent_runs()
    if runs.empty:
        st.info("No runs logged yet." if PUBLIC else f"No runs logged yet in {DB_PATH}.")
        return None
    labels = {r.run_id: f"{r.started_at:%m-%d %H:%M} · {r.status} · {r.question[:60]}"
              for r in runs.itertuples()}
    default = st.session_state.get("run_id", runs.iloc[0]["run_id"])
    return st.selectbox("Select run to view details", list(labels), index=list(labels).index(default)
                        if default in labels else 0, format_func=labels.get, label_visibility="collapsed")


def run_download(run_id: str) -> None:
    """Save one run as JSON: the hosted database is wiped by a restart or redeploy."""
    try:
        data = export_json(run_db(), run_id)
    except (ValueError, duckdb.Error) as exc:
        st.caption(f"Could not export this run: {exc}")
        return
    st.download_button("Download this run (JSON)", data, file_name=f"run_{run_id}.json",
                       mime="application/json", help="The question, answer, every tool call and the picks.")


def run_tab() -> None:
    ask_module()
    answer_module()
    if PUBLIC and not st.session_state.get("unlocked") and not st.session_state.get("run_db"):
        return  # a visitor sees only their own replay, never the owner's logged questions
    run_id = run_selector()
    if run_id is None:
        return
    run_download(run_id)
    picks = picks_for_run(run_id)
    kpi_module(run_id, picks)
    models_module(run_id)
    picks_module(picks)
    activity_module(run_id)
    trace_module(run_id)


# ---- performance tab ---------------------------------------------------------------------------

@st.cache_data(ttl=300, show_spinner=False)
def market_view() -> tuple[int, int, pd.DataFrame] | None:
    """Scan the next unplayed week: best price per side vs the market consensus, with tiers."""
    from contracts.tools import ScanSlateRequest
    from mcp_servers.common import Database
    from mcp_servers.model import scan_slate

    # nflverse can lag and list played games as unplayed, so anchor on the earliest week that has
    # live-book quotes for a game that has not kicked off.
    nxt = query_df("SELECT g.season, g.week FROM games g JOIN odds o USING (game_id)"
                   " WHERE g.status <> 'final' AND NOT g.is_synthetic AND o.source = 'odds_api'"
                   " AND g.kickoff > now()::TIMESTAMP ORDER BY g.season, g.week LIMIT 1")
    if nxt.empty:
        return None
    season, week = int(nxt.iloc[0]["season"]), int(nxt.iloc[0]["week"])
    try:
        resp = scan_slate(Database(DB_PATH), ScanSlateRequest(season=season, week=week, limit=50))
    except ValueError:
        return None
    df = pd.DataFrame([{
        "game": f"{r.away_team} @ {r.home_team}", "side": r.side, "book": r.book,
        "price": r.price_american, "market %": r.fair_p * 100, "EV %": r.ev * 100,
        "books": r.n_books, "tier": r.tier or "-",
    } for r in resp.rows])
    return season, week, df


def performance_tab() -> None:
    perf = runs_performance()
    if perf.empty:
        st.info("No finished runs yet.")
        return
    live = perf[(~perf["demo_mode"].astype(bool)) & (perf["status"] == "ok")]

    with st.container(border=True):
        st.subheader("Benchmarks")
        if live.empty:
            st.info("No finished live runs yet. Demo replays are not benchmarked.")
        else:
            tokens = live["total_tokens"].dropna()
            costs = live["total_cost_usd"].dropna()
            c1, c2, c3, c4, c5 = st.columns(5)
            c1.metric("Live runs", len(live))
            c2.metric("Median duration", f"{live['duration_s'].median():.0f} s")
            c3.metric("Median tokens per run", f"{tokens.median():,.0f}" if not tokens.empty else "not recorded")
            c4.metric("Median cost per run", fmt_cost(costs.median()) if not costs.empty else "not recorded")
            c5.metric("Total spend", f"${costs.sum():.4f}" if not costs.empty else "not recorded")
            st.caption("Medians use live runs with status ok. Demo replays are excluded.")

    if not live.empty:
        with st.container(border=True):
            st.subheader("Duration trend")
            st.line_chart(live.sort_values("started_at").set_index("started_at")["duration_s"])

    with st.container(border=True):
        st.subheader("Run history")
        st.dataframe(
            perf[["started_at", "status", "demo_mode", "models", "duration_s", "tool_calls", "total_tokens",
                  "total_cost_usd", "avg_latency_ms"]],
            width="stretch", hide_index=True,
            column_config={
                "started_at": st.column_config.DatetimeColumn("started (UTC)", format="MM-DD HH:mm"),
                "models": st.column_config.TextColumn("models"),
                "duration_s": st.column_config.NumberColumn("duration (s)", format="%.0f"),
                "total_tokens": st.column_config.NumberColumn("tokens", format="%d"),
                "total_cost_usd": st.column_config.NumberColumn("cost (USD)", format="$%.4f"),
                "avg_latency_ms": st.column_config.NumberColumn("avg tool latency (ms)", format="%.0f"),
            },
        )


# ---- weekly report tab (unchanged content) ----------------------------------------------------

def weekly_report() -> None:
    from model.slate_report import evaluate, format_report

    st.subheader("How the pre-kickoff snapshots did")
    try:
        conn = connect(DB_PATH, read_only=True)
    except duckdb.IOException:
        st.info("Database is busy; try again in a moment.")
        return
    try:
        rep = evaluate(conn)
    except duckdb.CatalogException:
        st.info("No snapshots yet.")
        return
    finally:
        conn.close()
    st.code(format_report(rep), language=None)
    tiers = rep.get("picks_by_tier", {})
    if tiers:
        st.dataframe(pd.DataFrame(tiers).T.rename_axis("tier"), width="stretch")

    st.subheader("Market view: next unplayed week")
    view = market_view()
    if view is None:
        st.info("No upcoming games with prices.")
        return
    season, week, df = view
    st.caption(f"{season} week {week}. Best price per side against the no-vig consensus.")
    st.dataframe(df, width="stretch", hide_index=True,
                 column_config={"market %": st.column_config.NumberColumn(format="%.1f"),
                                "EV %": st.column_config.NumberColumn(format="%+.1f")})


def predictions_for_week(season: int, week: int) -> pd.DataFrame:
    """The latest pick of every game of the week, with the result once it is graded.
    Probabilities are shown for the team the agent picked."""
    def side(col: str) -> str:
        return f"CASE p.pick_side WHEN 'home' THEN p.{col} ELSE 1 - p.{col} END * 100"

    return query_df(
        "SELECT g.kickoff, g.away_team || ' @ ' || g.home_team AS game, p.pick_team AS pick,"
        " p.confidence, p.pick_side <> p.market_side AS against_market, p.base_confidence AS market_conf,"
        f" {side('market_home_p')} AS market_pct, {side('book_home_p')} AS books_pct,"
        f" {side('kalshi_home_p')} AS kalshi_pct, {side('polymarket_home_p')} AS polymarket_pct,"
        f" {side('model_home_p')} AS model_pct, p.basis, p.flags, o.actual, o.correct, o.points,"
        " p.reasoning, p.created_at"
        " FROM game_predictions p JOIN games g USING (game_id)"
        " LEFT JOIN game_prediction_outcomes o USING (prediction_id)"
        " WHERE p.season = ? AND p.week = ? AND NOT p.is_synthetic"
        " QUALIFY row_number() OVER (PARTITION BY p.game_id ORDER BY p.created_at DESC) = 1"
        " ORDER BY g.kickoff, game", [season, week],
    )


def predictions_tab() -> None:
    from model.memory import format_report, track_record

    st.subheader("Weekly picks")
    st.caption(
        "Run at the start of each week: `python -m agents.predictor` (it first brings in results, grades "
        "last week and writes lessons). Every game gets a pick and a 1-10 confidence (level L = 50+5(L-1) to "
        "50+5L % win probability). A right pick scores +confidence, a wrong one -confidence.")
    weeks = query_df("SELECT DISTINCT season, week FROM game_predictions WHERE NOT is_synthetic"
                     " ORDER BY season DESC, week DESC")
    if weeks.empty:
        st.info("No picks yet. Run the command above.")
    else:
        labels = [f"{r.season} week {r.week}" for r in weeks.itertuples()]
        season, week = (int(x) for x in st.selectbox("Week", labels, index=0).split(" week "))
        df = predictions_for_week(season, week)
        graded = df["correct"].dropna()
        c1, c2, c3, c4, c5 = st.columns(5)
        c1.metric("Games", len(df))
        c2.metric("Average confidence", f"{df['confidence'].mean():.1f} / 10")
        c3.metric("Graded", f"{len(graded)} / {len(df)}")
        c4.metric("Hit rate", f"{graded.astype(float).mean():.0%}" if len(graded) else "-")
        c5.metric("Points", f"{int(df['points'].sum(skipna=True)):+d}" if len(graded) else "-")
        if (df["basis"] == "model").any():
            st.warning(f"{int((df['basis'] == 'model').sum())} games have no market yet (model only, "
                       "confidence capped at 2). Run again closer to the week once books list them.")
        df["result"] = df["correct"].map({True: "right", False: "wrong"}).fillna("")
        df.loc[df["actual"] == "tie", "result"] = "tie"
        st.dataframe(
            df[["kickoff", "game", "pick", "confidence", "against_market", "market_conf", "market_pct",
                "books_pct", "kalshi_pct", "polymarket_pct", "model_pct", "flags", "result", "points",
                "reasoning"]],
            width="stretch", hide_index=True,
            column_config={c: st.column_config.NumberColumn(format="%.1f") for c in (
                "market_pct", "books_pct", "kalshi_pct", "polymarket_pct", "model_pct")})

    st.subheader("Report card: how past picks did")
    try:
        conn = connect(DB_PATH, read_only=True)
    except duckdb.IOException:
        st.info("Database is busy; try again in a moment.")
        return
    try:
        st.code(format_report(track_record(conn)), language=None)
    except duckdb.CatalogException:
        st.info("No picks graded yet.")
    finally:
        conn.close()
    lessons = query_df("SELECT status, lesson_id, text FROM lessons WHERE NOT is_synthetic"
                       " ORDER BY (status = 'confirmed') DESC, created_at")
    if not lessons.empty:
        st.caption("Lessons: the 'confirmed' ones are active and are read by the agents before the next "
                   "week. Veto one with `python -m model.memory reject <lesson_id>`.")
        st.dataframe(lessons, width="stretch", hide_index=True)


def main() -> None:
    st.set_page_config(page_title="Sports Edge Agents", layout="wide")
    header()
    run_tab_ui, predict_tab_ui, performance_tab_ui, report_tab_ui = st.tabs(
        ["Run", "Predictions", "Performance", "Weekly report"])
    with run_tab_ui:
        run_tab()
    with predict_tab_ui:
        predictions_tab()
    with performance_tab_ui:
        performance_tab()
    with report_tab_ui:
        weekly_report()


main()
