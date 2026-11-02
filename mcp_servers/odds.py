"""odds-mcp: current odds, line history and no-vig probabilities.

It reads odds snapshots from the local database: nflverse closing lines and live multi-book quotes
ingested from The Odds API (`data/odds_api.py`) land in the same `odds` table.

Run over stdio:  python -m mcp_servers.odds
"""
from __future__ import annotations

from datetime import UTC, datetime

from mcp.server.mcpserver import MCPServer

from contracts.odds import american_to_implied, devig_two_way
from contracts.tools import (
    GetCurrentOddsRequest,
    GetCurrentOddsResponse,
    GetLineHistoryRequest,
    GetLineHistoryResponse,
    ImpliedProbRequest,
    ImpliedProbResponse,
    OddsQuote,
)
from contracts.types import ResultSource
from mcp_servers.common import Database, rows, source_of, tool_errors

QUOTE_FIELDS = list(OddsQuote.model_fields)


def _quote(r: dict) -> OddsQuote:
    return OddsQuote(**{k: r[k] for k in QUOTE_FIELDS})


def get_current_odds(db: Database, req: GetCurrentOddsRequest) -> GetCurrentOddsResponse:
    if req.game_id is None and (req.season is None or req.week is None):
        raise ValueError("Provide game_id, or both season and week")
    # Latest snapshot per (game, book, market, side).
    sql = """
        SELECT o.* FROM odds o JOIN games g USING (game_id)
        WHERE TRUE {where}
        QUALIFY row_number() OVER (
            PARTITION BY o.game_id, o.book, o.market, o.side ORDER BY o.captured_at DESC
        ) = 1
        ORDER BY o.game_id, o.market, o.book, o.side
    """
    where, params = "", []
    if req.game_id is not None:
        where += " AND o.game_id = ?"
        params.append(req.game_id)
    else:
        where += " AND g.season = ? AND g.week = ?"
        params += [req.season, req.week]
    if req.markets:
        where += f" AND o.market IN ({', '.join('?' * len(req.markets))})"
        params += [str(m) for m in req.markets]
    if req.books:
        where += f" AND o.book IN ({', '.join('?' * len(req.books))})"
        params += req.books
    with db.session() as conn:
        found = rows(conn, sql.format(where=where), params)
    # fetched_at = how fresh the data is (newest snapshot), so replays are reproducible.
    fetched = max((r["captured_at"] for r in found), default=datetime.now(UTC).replace(tzinfo=None))
    return GetCurrentOddsResponse(
        quotes=[_quote(r) for r in found], fetched_at=fetched, result_source=source_of(found)
    )


def get_line_history(db: Database, req: GetLineHistoryRequest) -> GetLineHistoryResponse:
    sql = (
        "SELECT lh.*, o.is_synthetic FROM line_history lh JOIN odds o "
        "ON o.game_id = lh.game_id AND o.book = lh.book AND o.market = lh.market "
        "AND o.side = lh.side AND o.captured_at = lh.captured_at "
        "WHERE lh.game_id = ? AND lh.market = ? AND lh.side = ?"
    )
    params: list = [req.game_id, str(req.market), str(req.side)]
    if req.book:
        sql += " AND lh.book = ?"
        params.append(req.book)
    sql += " ORDER BY lh.captured_at, lh.book"
    with db.session() as conn:
        found = rows(conn, sql, params)
    return GetLineHistoryResponse(history=[_quote(r) for r in found], result_source=source_of(found))


def implied_prob(req: ImpliedProbRequest) -> ImpliedProbResponse:
    a, b = req.prices_american
    fair_a, fair_b, over = devig_two_way(a, b)
    return ImpliedProbResponse(
        raw_probs=[american_to_implied(a), american_to_implied(b)],
        fair_probs=[fair_a, fair_b],
        overround=over,
        result_source=ResultSource.COMPUTED,
    )


def build_server(db: Database | None = None) -> MCPServer:
    db = db or Database()
    server = MCPServer(
        "odds-mcp",
        instructions="Sportsbook odds. All probabilities here are exact; never estimate them yourself.",
    )

    @server.tool(name="get_current_odds", description="Latest odds per book/market/side for a game or a week's slate.")
    @tool_errors
    def _current(request: GetCurrentOddsRequest) -> GetCurrentOddsResponse:
        return get_current_odds(db, request)

    @server.tool(name="get_line_history", description="Price/line snapshots over time for one market side.")
    @tool_errors
    def _history(request: GetLineHistoryRequest) -> GetLineHistoryResponse:
        return get_line_history(db, request)

    @server.tool(name="implied_prob", description="Raw and no-vig probabilities for both sides of a two-way market.")
    @tool_errors
    def _implied(request: ImpliedProbRequest) -> ImpliedProbResponse:
        return implied_prob(request)

    return server


def main() -> None:
    build_server().run()


if __name__ == "__main__":
    main()
