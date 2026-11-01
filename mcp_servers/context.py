"""context-mcp: injury reports and other text, retrieved point-in-time.

Run over stdio:  python -m mcp_servers.context
"""
from __future__ import annotations

from mcp.server.mcpserver import MCPServer

from contracts.tools import (
    ContextDoc,
    GetGameContextRequest,
    GetGameContextResponse,
    SearchContextRequest,
    SearchContextResponse,
)
from contracts.types import ResultSource
from mcp_servers.common import Database, require_game, source_of, tool_errors
from rag.index import candidates, rank

GAME_KINDS = ["injury", "news"]
MAX_NEWS_PER_TEAM = 3


def _doc(row: dict, score: float) -> ContextDoc:
    return ContextDoc(**{k: v for k, v in row.items() if k != "is_synthetic"}, score=score)


def _source(rows: list[dict]) -> ResultSource:
    return source_of(rows) if rows else ResultSource.CACHE


def search_context(db: Database, req: SearchContextRequest) -> SearchContextResponse:
    with db.session() as conn:
        pool = candidates(conn, req.team, req.game_id, req.kinds, req.as_of)
    ranked = rank(pool, req.query, req.limit)
    return SearchContextResponse(
        docs=[_doc(d, s) for d, s in ranked], result_source=_source([d for d, _ in ranked])
    )


def get_game_context(db: Database, req: GetGameContextRequest) -> GetGameContextResponse:
    """Per team: this game's newest injury report and recent news, published before kickoff / as_of."""
    with db.session() as conn:
        game = require_game(conn, req.game_id)
        times = [t for t in (req.as_of, game["kickoff"]) if t is not None]
        cutoff = min(times) if times else None
        found, missing = [], []
        for team in (game["home_team"], game["away_team"]):
            pool = candidates(conn, team=team, kinds=GAME_KINDS, as_of=cutoff)
            # Only this game's documents: an older week's list of injuries would mislead.
            this_game = [d for d in pool if d["game_id"] == req.game_id]
            injuries = [d for d in this_game if d["kind"] == "injury"][:1]  # newest report only
            news = [d for d in this_game if d["kind"] == "news"][:MAX_NEWS_PER_TEAM]
            found += injuries + news
            if not injuries:
                missing.append(team)
    return GetGameContextResponse(
        game_id=req.game_id, as_of=cutoff, home_team=game["home_team"], away_team=game["away_team"],
        docs=[_doc(d, 0.0) for d in found], missing_teams=missing, result_source=_source(found),
    )


def build_server(db: Database | None = None) -> MCPServer:
    db = db or Database()
    server = MCPServer(
        "context-mcp",
        instructions=(
            "Injury reports and other text. Cite doc_id values; do not state injuries that a "
            "document does not state."
        ),
    )

    @server.tool(
        name="search_context",
        description=(
            "Search injury/news text by keywords with optional team, game, kind and as_of filters. "
            "Documents published after as_of are never returned."
        ),
    )
    @tool_errors
    def _search(request: SearchContextRequest) -> SearchContextResponse:
        return search_context(db, request)

    @server.tool(
        name="get_game_context",
        description=(
            "The pre-game injury report (newest published before kickoff) and up to three recent news stories "
            "for each team of a game. "
            "Titles flag a quarterback who is Out/Doubtful/Questionable."
        ),
    )
    @tool_errors
    def _game_context(request: GetGameContextRequest) -> GetGameContextResponse:
        return get_game_context(db, request)

    return server


def main() -> None:
    build_server().run()


if __name__ == "__main__":
    main()
