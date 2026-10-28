"""model-mcp: win probabilities, backtests and model metadata.

Serves the Elo baseline (`elo_v1`). The Evaluation owner adds logistic regression etc. by
extending `_resolve_version`; the tool signatures in contracts/tools.py do not change.

Run over stdio:  python -m mcp_servers.model
"""
from __future__ import annotations

from datetime import datetime

from mcp.server.mcpserver import MCPServer

from contracts.tools import (
    BacktestRequest,
    BacktestResponse,
    ModelInfoRequest,
    ModelInfoResponse,
    PredictRequest,
    PredictResponse,
)
from contracts.types import Market
from mcp_servers.common import Database, require_game, rows, source_of, tool_errors
from model.backtest import run_backtest
from model.elo import MODEL_VERSION, ratings_before


def _resolve_version(requested: str | None) -> str:
    if requested in (None, MODEL_VERSION):
        return MODEL_VERSION
    raise ValueError(f"Unknown model_version '{requested}'. Available: {MODEL_VERSION}")


def predict(db: Database, req: PredictRequest) -> PredictResponse:
    version = _resolve_version(req.model_version)
    with db.session() as conn:
        game = require_game(conn, req.game_id)
        kickoff = game["kickoff"]
        # Never use information from at or after kickoff, nor after the caller's as_of.
        cutoff = min([t for t in (req.as_of, kickoff) if t is not None], default=datetime.max)
        elo = ratings_before(conn, cutoff, game["season"])
        home, away = game["home_team"], game["away_team"]
        return PredictResponse(
            game_id=req.game_id,
            model_version=version,
            home_win_prob=elo.home_win_prob(home, away),
            pred_margin=elo.pred_margin(home, away),
            result_source=source_of([game]),
        )


def backtest(db: Database, req: BacktestRequest) -> BacktestResponse:
    _resolve_version(req.model_version)
    unsupported = [m for m in req.markets if m != Market.MONEYLINE]
    if unsupported:
        raise ValueError(f"Backtest supports moneyline only for now, got {[str(m) for m in unsupported]}")
    if req.end_season < req.start_season:
        raise ValueError("end_season must be >= start_season")
    with db.session() as conn:
        return run_backtest(conn, req.start_season, req.end_season, req.ev_threshold)


def model_info(db: Database, req: ModelInfoRequest) -> ModelInfoResponse:
    version = _resolve_version(req.model_version)
    with db.session() as conn:
        final = rows(conn, "SELECT kickoff, is_synthetic FROM games WHERE status = 'final'")
    trained = max((r["kickoff"] for r in final), default=None)
    return ModelInfoResponse(
        model_version=version,
        kind="elo",
        trained_through=trained.date() if trained else None,
        feature_version=None,
        metrics={},
        is_synthetic=bool(final) and all(r["is_synthetic"] for r in final),
        result_source=source_of(final),
    )


def build_server(db: Database | None = None) -> MCPServer:
    db = db or Database()
    server = MCPServer(
        "model-mcp",
        instructions="Model win probabilities and backtests. Report model numbers exactly as returned.",
    )

    @server.tool(name="predict", description="Pre-game home win probability and expected margin (point-in-time).")
    @tool_errors
    def _predict(request: PredictRequest) -> PredictResponse:
        return predict(db, request)

    @server.tool(name="backtest", description="Walk-forward moneyline backtest: log loss, Brier, ROI with CI, CLV.")
    @tool_errors
    def _backtest(request: BacktestRequest) -> BacktestResponse:
        return backtest(db, request)

    @server.tool(name="model_info", description="Model version, training cutoff and whether it was trained on synthetic data.")
    @tool_errors
    def _info(request: ModelInfoRequest) -> ModelInfoResponse:
        return model_info(db, request)

    return server


def main() -> None:
    build_server().run()


if __name__ == "__main__":
    main()
