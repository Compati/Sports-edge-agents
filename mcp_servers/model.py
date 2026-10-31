"""model-mcp: win probabilities, backtests and model metadata.

Serves `logreg_v2` (default) and the Elo baseline (`elo_v1`). New models are added by extending
`VERSIONS`; the tool signatures in contracts/tools.py do not change.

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
from model import logreg
from model.backtest import run_backtest
from model.elo import MODEL_VERSION as ELO_VERSION
from model.elo import ratings_before

VERSIONS = (logreg.MODEL_VERSION, ELO_VERSION)  # first is the default


def _resolve_version(requested: str | None) -> str:
    if requested is None:
        return VERSIONS[0]
    if requested in VERSIONS:
        return requested
    raise ValueError(f"Unknown model_version '{requested}'. Available: {', '.join(VERSIONS)}")


def predict(db: Database, req: PredictRequest) -> PredictResponse:
    version = _resolve_version(req.model_version)
    with db.session() as conn:
        game = require_game(conn, req.game_id)
        # Never use information from at or after kickoff, nor after the caller's as_of.
        cutoff = min([t for t in (req.as_of, game["kickoff"]) if t is not None], default=datetime.max)
        if version == logreg.MODEL_VERSION:
            return PredictResponse(
                game_id=req.game_id,
                model_version=version,
                home_win_prob=logreg.predict_game(conn, req.game_id, req.as_of),
                result_source=source_of([game]),
            )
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
    version = _resolve_version(req.model_version)
    unsupported = [m for m in req.markets if m != Market.MONEYLINE]
    if unsupported:
        raise ValueError(f"Backtest supports moneyline only for now, got {[str(m) for m in unsupported]}")
    if req.end_season < req.start_season:
        raise ValueError("end_season must be >= start_season")
    with db.session() as conn:
        if version == logreg.MODEL_VERSION:
            probs = logreg.walk_forward(conn, first_test=req.start_season)
            return run_backtest(conn, req.start_season, req.end_season, req.ev_threshold,
                                probs=probs, model_version=version)
        return run_backtest(conn, req.start_season, req.end_season, req.ev_threshold)


def model_info(db: Database, req: ModelInfoRequest) -> ModelInfoResponse:
    version = _resolve_version(req.model_version)
    with db.session() as conn:
        final = rows(conn, "SELECT kickoff, is_synthetic FROM games WHERE status = 'final'")
    trained = max((r["kickoff"] for r in final), default=None)
    is_logreg = version == logreg.MODEL_VERSION
    with db.session() as conn:
        metrics = logreg.metrics(conn) if is_logreg else {}
    return ModelInfoResponse(
        model_version=version,
        kind="logreg" if is_logreg else "elo",
        trained_through=trained.date() if trained else None,
        feature_version=logreg.FEATURE_VERSION if is_logreg else None,
        metrics=metrics,
        is_synthetic=bool(final) and all(r["is_synthetic"] for r in final),
        result_source=source_of(final),
    )


def build_server(db: Database | None = None) -> MCPServer:
    db = db or Database()
    server = MCPServer(
        "model-mcp",
        instructions="Model win probabilities and backtests. Report model numbers exactly as returned.",
    )

    @server.tool(name="predict", description="Pre-game home win probability (point-in-time). logreg_v2 is the default; elo_v1 also returns an expected margin.")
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
