"""stats-mcp: games, player logs and rest days from the local database.

Run over stdio:  python -m mcp_servers.stats
"""
from __future__ import annotations

import json

from mcp.server.mcpserver import MCPServer

from contracts.tools import (
    Game,
    GetPlayerLogsRequest,
    GetPlayerLogsResponse,
    GetRestDaysRequest,
    GetRestDaysResponse,
    GetTeamGamesRequest,
    GetTeamGamesResponse,
    PlayerLogRow,
)
from mcp_servers.common import Database, require_game, rows, source_of, tool_errors

GAME_FIELDS = list(Game.model_fields)


def get_team_games(db: Database, req: GetTeamGamesRequest) -> GetTeamGamesResponse:
    sql = "SELECT * FROM games WHERE (home_team = ? OR away_team = ?)"
    params: list = [req.team.upper()] * 2
    if req.season is not None:
        sql += " AND season = ?"
        params.append(req.season)
    if req.before is not None:  # point-in-time cutoff
        sql += " AND kickoff < ?"
        params.append(req.before)
    sql += " ORDER BY kickoff DESC LIMIT ?"
    params.append(req.limit)
    with db.session() as conn:
        found = rows(conn, sql, params)
    return GetTeamGamesResponse(
        games=[Game(**{k: r[k] for k in GAME_FIELDS}) for r in found],
        result_source=source_of(found),
    )


def get_player_logs(db: Database, req: GetPlayerLogsRequest) -> GetPlayerLogsResponse:
    if not (req.player_id or req.player_name or req.team):
        raise ValueError("Provide at least one of player_id, player_name or team")
    sql = (
        "SELECT p.*, g.kickoff FROM player_logs p JOIN games g USING (game_id) WHERE TRUE"
    )
    params: list = []
    if req.player_id:
        sql += " AND p.player_id = ?"
        params.append(req.player_id)
    if req.player_name:
        sql += " AND p.player_name ILIKE ?"
        params.append(f"%{req.player_name}%")
    if req.team:
        sql += " AND p.team = ?"
        params.append(req.team.upper())
    if req.season is not None:
        sql += " AND g.season = ?"
        params.append(req.season)
    sql += " ORDER BY g.kickoff DESC LIMIT ?"
    params.append(req.last_n)
    with db.session() as conn:
        found = rows(conn, sql, params)
    logs = [
        PlayerLogRow(
            game_id=r["game_id"], player_id=r["player_id"], player_name=r["player_name"],
            team=r["team"], position=r["position"],
            stats=json.loads(r["stats"]) if r["stats"] else {},
        )
        for r in found
    ]
    return GetPlayerLogsResponse(logs=logs, result_source=source_of(found))


def get_rest_days(db: Database, req: GetRestDaysRequest) -> GetRestDaysResponse:
    with db.session() as conn:
        require_game(conn, req.game_id)
        found = rows(conn, "SELECT * FROM team_stats WHERE game_id = ?", [req.game_id])
    by_side = {r["is_home"]: r["rest_days"] for r in found}
    return GetRestDaysResponse(
        game_id=req.game_id,
        home_rest_days=by_side.get(True),
        away_rest_days=by_side.get(False),
        result_source=source_of(found),
    )


def build_server(db: Database | None = None) -> MCPServer:
    db = db or Database()
    server = MCPServer(
        "stats-mcp",
        instructions="Team games, player logs and rest days. Use before= for point-in-time queries.",
    )

    @server.tool(name="get_team_games", description="Recent games for a team (newest first).")
    @tool_errors
    def _games(request: GetTeamGamesRequest) -> GetTeamGamesResponse:
        return get_team_games(db, request)

    @server.tool(name="get_player_logs", description="Recent per-game stat lines for a player or team.")
    @tool_errors
    def _logs(request: GetPlayerLogsRequest) -> GetPlayerLogsResponse:
        return get_player_logs(db, request)

    @server.tool(name="get_rest_days", description="Days of rest each team had before a game.")
    @tool_errors
    def _rest(request: GetRestDaysRequest) -> GetRestDaysResponse:
        return get_rest_days(db, request)

    return server


def main() -> None:
    build_server().run()  # stdio; database from $DB_PATH


if __name__ == "__main__":
    main()
