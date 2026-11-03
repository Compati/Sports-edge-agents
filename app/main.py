"""Streamlit shell: ask a question, see ranked picks with edge, EV and reasoning.

Run:  streamlit run app/main.py
Reads the decision log (picks, agent_runs, tool_calls, pick_outcomes) from $DB_PATH.
"""
from __future__ import annotations

import asyncio
import os

import duckdb
import pandas as pd
import streamlit as st
from dotenv import load_dotenv

from agents.demo import DEMO_DB, is_demo
from contracts.agents import DISCLAIMER
from data.db import connect, init_schema

load_dotenv(".env")  # real environment variables win; must run before DEMO and DB_PATH are read
DEMO = is_demo()
REAL_DB = "var/nfl.duckdb"
SYNTHETIC_DB = "var/sea.duckdb"


def default_db() -> str:
    """$DB_PATH if set, else the real nflverse database when it exists, else the synthetic one."""
    return os.environ.get("DB_PATH") or (REAL_DB if os.path.exists(REAL_DB) else SYNTHETIC_DB)


DB_PATH = DEMO_DB if DEMO else default_db()


def query_df(sql: str, params: list | None = None) -> pd.DataFrame:
    """Short-lived read-only connection, so the MCP servers and logger are never blocked."""
    try:
        conn = connect(DB_PATH, read_only=True)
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
        "SELECT run_id, started_at, status, question, input_tokens, output_tokens FROM agent_runs ORDER BY started_at DESC LIMIT 20"
    )


def picks_for_run(run_id: str) -> pd.DataFrame:
    return query_df(
        "SELECT p.game_id, p.market, p.side, p.line, p.price_american AS price, p.tier, p.model_p, p.fair_p,"
        " p.edge, p.ev, p.reasoning, p.is_synthetic, o.result, o.clv, o.profit_units"
        " FROM picks p LEFT JOIN pick_outcomes o USING (pick_id) WHERE p.run_id = ?"
        " ORDER BY (p.tier = 'strong') DESC, p.ev DESC", [run_id],
    )


def trace_for_run(run_id: str) -> pd.DataFrame:
    return query_df(
        "SELECT called_at, tool, result_source, latency_ms, error FROM tool_calls"
        " WHERE run_id = ? ORDER BY called_at", [run_id],
    )


def show_run(run_id: str) -> None:
    picks = picks_for_run(run_id)
    run_info = query_df("SELECT input_tokens, output_tokens FROM agent_runs WHERE run_id = ?", [run_id])

    if picks.empty:
        st.info("No picks flagged in this run. That is a valid answer: it means no edge cleared the threshold.")
    else:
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

    with st.expander("Tool calls behind this answer"):
        st.dataframe(trace_for_run(run_id), width="stretch", hide_index=True)

    # Token usage footer
    if not run_info.empty:
        input_tok = run_info.iloc[0].get("input_tokens")
        output_tok = run_info.iloc[0].get("output_tokens")
        # Handle NULL/NA values from database
        input_tok = int(input_tok) if pd.notna(input_tok) else 0
        output_tok = int(output_tok) if pd.notna(output_tok) else 0
        total = input_tok + output_tok
        if total > 0:
            st.divider()
            c1, c2, c3 = st.columns(3)
            c1.metric("Input tokens", f"{input_tok:,}")
            c2.metric("Output tokens", f"{output_tok:,}")
            c3.metric("Total", f"{total:,}")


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


@st.cache_resource
def migrate_db() -> None:
    """Bring an older database up to the current schema (new columns) before the app reads it."""
    if DEMO or not os.path.exists(DB_PATH):
        return
    try:
        conn = connect(DB_PATH)
    except duckdb.IOException:  # held by another process: the next writer migrates it
        return
    try:
        init_schema(conn)
    finally:
        conn.close()


def main() -> None:
    st.set_page_config(page_title="Sports Edge Agents", layout="wide")
    migrate_db()
    st.title("Sports Edge Agents")
    if DEMO:
        st.warning(
            "DEMO MODE: replaying a recorded run of real Week 9 data. No model or network is used; "
            "the guardrail checks the recorded tool calls live."
        )
    st.caption(DISCLAIMER)
    ask_tab, predict_tab, report_tab = st.tabs(["Ask the agents", "Predictions", "Weekly report"])
    with report_tab:
        weekly_report()
    with predict_tab:
        predictions_tab()
    with ask_tab:
        ask_tab_body()


def ask_tab_body() -> None:
    col1, col2 = st.columns([3, 1], gap="large")

    with col1:
        st.subheader("Ask the agents")
        if DEMO:
            from agents.demo import golden_question

            question = st.text_input("Question (the recording answers this one)", golden_question(),
                                     disabled=True)
        else:
            question = st.text_input("Question", "Which upcoming games have the best moneyline value?")

    with col2:
        st.subheader("Action")
        if st.button("Replay recorded run" if DEMO else "Run agents", type="primary", width="stretch"):
            from agents.orchestrator import (
                run,  # imported lazily: needs the Claude SDK and an API key
            )

            with st.spinner("Agents are working..."):
                try:
                    answer = asyncio.run(run(question, DB_PATH))
                except Exception as exc:  # noqa: BLE001 - show auth/network problems, not a stack trace
                    st.error(f"Run failed: {exc}")
                else:
                    st.session_state["run_id"] = answer.run_id
                    st.session_state["summary"] = answer
                    st.rerun()

    answer = st.session_state.get("summary")
    if answer is not None:
        st.divider()
        st.subheader("Answer")
        st.write(answer.summary)
        if answer.caveats:
            st.subheader("Caveats")
            for c in answer.caveats:
                st.caption(f"⚠ {c}")

    runs = recent_runs()
    if runs.empty:
        st.info(f"No runs logged yet in {DB_PATH}.")
        return

    st.divider()
    st.subheader("Previous runs")
    labels = {r.run_id: f"{r.started_at:%m-%d %H:%M} · {r.status} · {r.question[:60]}"
              for r in runs.itertuples()}
    default = st.session_state.get("run_id", runs.iloc[0]["run_id"])
    run_id = st.selectbox("Select run to view details", list(labels), index=list(labels).index(default)
                          if default in labels else 0, format_func=labels.get, label_visibility="collapsed")
    show_run(run_id)


main()
