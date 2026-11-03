"""memory-mcp: how our graded picks did, the reasoning behind them, and the lessons drawn from them.

Read-only. The eval job (`data.refresh`, or `python -m model.memory refresh`) writes lessons from the
graded record; the agents read them here before picking the next week. See model/memory.py.

Run over stdio:  python -m mcp_servers.memory
"""
from __future__ import annotations

import duckdb
from mcp.server.mcpserver import MCPServer

from contracts.tools import (
    DeviationRecord,
    GetPastPicksRequest,
    GetPastPicksResponse,
    GetTrackRecordRequest,
    GetTrackRecordResponse,
    Lesson,
    PastPick,
    RecallLessonsRequest,
    RecallLessonsResponse,
    RecordBand,
    RecordGroup,
    RecordLevel,
    RecordWeek,
    SourceScores,
)
from contracts.types import ResultSource
from mcp_servers.common import Database, tool_errors
from model import memory

SMALL_SAMPLE = (
    f"Groups under {memory.MIN_N} graded games are noise: do not change a pick because of them."
)


def _empty() -> duckdb.DuckDBPyConnection:
    from data.db import connect, init_schema

    conn = connect(":memory:")
    init_schema(conn)
    return conn


def recall_lessons(db: Database, req: RecallLessonsRequest) -> RecallLessonsResponse:
    with db.session() as conn:
        try:
            found = memory.recall_lessons(conn, req.query, req.limit)
        except duckdb.CatalogException:  # database from before memory existed
            found = []
    return RecallLessonsResponse(
        lessons=[Lesson(lesson_id=r["lesson_id"], text=r["text"], source=r["source"],
                        evidence_query=r["evidence_query"]) for r in found],
        result_source=ResultSource.CACHE)


def get_track_record(db: Database, _req: GetTrackRecordRequest) -> GetTrackRecordResponse:
    with db.session() as conn:
        try:
            rec = memory.track_record(conn)
        except duckdb.CatalogException:  # database from before predictions existed
            rec = memory.track_record(_empty())
    return GetTrackRecordResponse(
        n_graded=rec["n_graded"], overall=RecordGroup(**rec["overall"]), market=RecordGroup(**rec["market"]),
        by_level=[RecordLevel(**r) for r in rec["by_level"]],
        by_band=[RecordBand(**r) for r in rec["by_band"]],
        by_week=[RecordWeek(**r) for r in rec["by_week"]],
        flipped=DeviationRecord(**rec["flipped"]),
        raised=RecordGroup(**rec["raised"]) if rec["raised"] else None,
        lowered=RecordGroup(**rec["lowered"]) if rec["lowered"] else None,
        sources=SourceScores(**rec["sources"]),
        note=("No picked game is final yet: there is no track record to learn from. "
              if not rec["n_graded"] else "") + SMALL_SAMPLE,
        result_source=ResultSource.CACHE)


def get_past_picks(db: Database, req: GetPastPicksRequest) -> GetPastPicksResponse:
    with db.session() as conn:
        try:
            found = memory.past_picks(conn, req.only_misses, req.season, req.week, req.limit)
        except duckdb.CatalogException:
            found = []
    return GetPastPicksResponse(
        picks=[PastPick(**r) for r in found],
        note="" if found else "No graded picks yet.", result_source=ResultSource.CACHE)


def build_server(db: Database | None = None) -> MCPServer:
    db = db or Database()
    server = MCPServer(
        "memory-mcp",
        instructions="Past picks, their results and the lessons drawn from them. Report them exactly as "
                     "returned, with their sample sizes; a small sample is not evidence.",
    )

    @server.tool(name="recall_lessons",
                 description="Active lessons drawn from past graded picks, best match to the query first.")
    @tool_errors
    def _recall(request: RecallLessonsRequest) -> RecallLessonsResponse:
        return recall_lessons(db, request)

    @server.tool(name="get_track_record",
                 description="How past picks did: hit rate and points per week, hit rate vs what the "
                             "confidence implied per level, the agent against the market baseline, picks "
                             "against the market, and which source (books, exchanges, model) was closer.")
    @tool_errors
    def _record(request: GetTrackRecordRequest) -> GetTrackRecordResponse:
        return get_track_record(db, request)

    @server.tool(name="get_past_picks",
                 description="Graded past picks, newest week first, with the confidence, the reasoning "
                             "written at the time and the result. Use only_misses to study the mistakes.")
    @tool_errors
    def _past(request: GetPastPicksRequest) -> GetPastPicksResponse:
        return get_past_picks(db, request)

    return server


def main() -> None:
    build_server().run()


if __name__ == "__main__":
    main()
