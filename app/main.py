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

from agents.demo import DEMO_DB, is_demo
from contracts.agents import DISCLAIMER
from data.db import connect

DEMO = is_demo()
DB_PATH = DEMO_DB if DEMO else os.environ.get("DB_PATH", "var/sea.duckdb")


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
        "SELECT run_id, started_at, status, question FROM agent_runs ORDER BY started_at DESC LIMIT 20"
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
        st.dataframe(trace_for_run(run_id), use_container_width=True, hide_index=True)


def main() -> None:
    st.set_page_config(page_title="Sports Edge Agents", layout="wide")
    st.title("Sports Edge Agents")
    if DEMO:
        st.warning(
            "DEMO MODE: replaying a recorded run of real Week 9 data. No model or network is used; "
            "the guardrail checks the recorded tool calls live."
        )
    st.caption(DISCLAIMER)

    if DEMO:
        from agents.demo import golden_question

        question = st.text_input("Question (the recording answers this one)", golden_question(),
                                 disabled=True)
    else:
        question = st.text_input("Ask a question", "Which upcoming games have the best moneyline value?")
    if st.button("Replay recorded run" if DEMO else "Run agents", type="primary"):
        from agents.orchestrator import run  # imported lazily: needs the Claude SDK and an API key

        with st.spinner("Agents are working..."):
            try:
                answer = asyncio.run(run(question, DB_PATH))
            except Exception as exc:  # noqa: BLE001 - show auth/network problems, not a stack trace
                st.error(f"Run failed: {exc}")
            else:
                st.session_state["run_id"] = answer.run_id
                st.session_state["summary"] = answer
    answer = st.session_state.get("summary")
    if answer is not None:
        st.subheader("Answer")
        st.write(answer.summary)
        for c in answer.caveats:
            st.caption(f"⚠ {c}")

    runs = recent_runs()
    if runs.empty:
        st.info(f"No runs logged yet in {DB_PATH}.")
        return
    labels = {r.run_id: f"{r.started_at:%m-%d %H:%M} · {r.status} · {r.question[:60]}"
              for r in runs.itertuples()}
    default = st.session_state.get("run_id", runs.iloc[0]["run_id"])
    run_id = st.selectbox("Run", list(labels), index=list(labels).index(default)
                          if default in labels else 0, format_func=labels.get)
    show_run(run_id)


main()
