"""exchanges-mcp: Kalshi and Polymarket win probabilities for NFL games.

Two prediction markets list a contract per team that pays 1 if the team wins, so a price is a
probability with no sportsbook vig. These tools give the agents that second, independent view of a game
to weigh against the sportsbooks. Prices come from the local database, filled by `data.kalshi` and
`data.polymarket` (a step of `data.refresh`); a venue's quote is flagged unusable when its book is wide,
empty or thin. Read-only; nothing here places or suggests a trade.

Run over stdio:  python -m mcp_servers.exchanges
"""
from __future__ import annotations

import duckdb
from mcp.server.mcpserver import MCPServer

from contracts.tools import (
    ExchangeGame,
    ExchangeMarketRequest,
    ExchangeMarketResponse,
    ExchangeVenue,
    GetExchangeProbsRequest,
    GetExchangeProbsResponse,
    VenueGame,
)
from mcp_servers.common import Database, require_game, rows, source_of, tool_errors
from model import consensus


def _r(x: float | None) -> float | None:
    return None if x is None else round(x, 4)


def _venue(v: consensus.VenueView) -> ExchangeVenue:
    return ExchangeVenue(
        venue=v.venue, home_p=_r(v.home_p), away_p=None if v.home_p is None else _r(1 - v.home_p),
        home_bid=v.home_bid, home_ask=v.home_ask, away_bid=v.away_bid, away_ask=v.away_ask,
        spread=_r(v.spread), volume=v.volume, liquidity=v.liquidity, usable=v.usable, note=v.note,
        captured_at=v.captured_at)


def _games(conn: duckdb.DuckDBPyConnection, req: ExchangeMarketRequest) -> list[dict]:
    if req.game_id is None and (req.season is None or req.week is None):
        raise ValueError("Provide game_id, or both season and week")
    if req.game_id is not None:
        return [require_game(conn, req.game_id)]
    games = rows(conn, "SELECT * FROM games WHERE season = ? AND week = ? ORDER BY kickoff, game_id",
                 [req.season, req.week])
    if not games:
        raise ValueError(f"No games for season {req.season} week {req.week}")
    return games


def venue_market(db: Database, venue: str, req: ExchangeMarketRequest) -> ExchangeMarketResponse:
    """Every requested game as one venue sees it (quote None where the venue has no market yet)."""
    with db.session() as conn:
        games = _games(conn, req)
        views = consensus.venue_views(conn, [g["game_id"] for g in games])
    out = [VenueGame(
        game_id=g["game_id"], home_team=g["home_team"], away_team=g["away_team"], kickoff=g["kickoff"],
        quote=_venue(views[g["game_id"]][venue]) if venue in views.get(g["game_id"], {}) else None)
        for g in games]
    return ExchangeMarketResponse(venue=venue, games=out, result_source=source_of(games))


def compare_to_books(db: Database, req: GetExchangeProbsRequest) -> GetExchangeProbsResponse:
    """Both venues next to the sportsbook consensus, per game, with a disagreement flag."""
    with db.session() as conn:
        games = _games(conn, ExchangeMarketRequest(game_id=req.game_id, season=req.season, week=req.week))
        ids = [g["game_id"] for g in games]
        views = consensus.venue_views(conn, ids)
        books = consensus.book_views(conn, ids)
    out = []
    for g in games:
        gid = g["game_id"]
        venues = views.get(gid, {})
        ex_p, _n = consensus.exchange_mean(venues)
        book = books.get(gid)
        flags = ["exchange_disagrees"] if book and ex_p is not None and consensus.disagree(book[0], ex_p) else []
        out.append(ExchangeGame(
            game_id=gid, home_team=g["home_team"], away_team=g["away_team"], kickoff=g["kickoff"],
            book_home_p=None if book is None else _r(book[0]), n_books=book[1] if book else 0,
            venues=[_venue(v) for v in sorted(venues.values(), key=lambda v: v.venue)],
            exchange_home_p=_r(ex_p), gap=None if ex_p is None or book is None else _r(ex_p - book[0]),
            flags=flags))
    return GetExchangeProbsResponse(games=out, result_source=source_of(games))


def build_server(db: Database | None = None) -> MCPServer:
    db = db or Database()
    server = MCPServer(
        "exchanges-mcp",
        instructions="Kalshi and Polymarket win probabilities. Report numbers exactly as returned and "
                     "ignore any quote with usable=false.",
    )

    @server.tool(
        name="get_kalshi_market",
        description=(
            "Kalshi's win probability for each game (bid, ask and the normalized home_p), with volume. "
            "quote is null when Kalshi lists no market yet (it lists games about a week ahead). Pass "
            "game_id, or season and week for the slate."
        ),
    )
    @tool_errors
    def _kalshi(request: ExchangeMarketRequest) -> ExchangeMarketResponse:
        return venue_market(db, "kalshi", request)

    @server.tool(
        name="get_polymarket_market",
        description=(
            "Polymarket's win probability for each game (bid, ask and the normalized home_p), with "
            "liquidity. Far-dated games have empty books: those come back usable=false. Pass game_id, or "
            "season and week for the slate."
        ),
    )
    @tool_errors
    def _polymarket(request: ExchangeMarketRequest) -> ExchangeMarketResponse:
        return venue_market(db, "polymarket", request)

    @server.tool(
        name="compare_exchanges_to_books",
        description=(
            "Kalshi and Polymarket next to the sportsbook no-vig consensus for each game: the exchange "
            "mean, the gap to the books, and an exchange_disagrees flag when they differ by 5+ points or "
            "favour opposite teams."
        ),
    )
    @tool_errors
    def _compare(request: GetExchangeProbsRequest) -> GetExchangeProbsResponse:
        return compare_to_books(db, request)

    return server


def main() -> None:
    build_server().run()


if __name__ == "__main__":
    main()
