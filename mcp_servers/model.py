"""model-mcp: win probabilities, backtests and model metadata.

Serves `logreg_v3` (default), `logreg_v2` and the Elo baseline (`elo_v1`). New models are added by extending
`VERSIONS`; the tool signatures in contracts/tools.py do not change.

Run over stdio:  python -m mcp_servers.model
"""
from __future__ import annotations

from datetime import datetime

from mcp.server.mcpserver import MCPServer

from contracts.odds import american_to_decimal, devig_two_way
from contracts.tiers import tier_for
from contracts.tools import (
    BacktestRequest,
    BacktestResponse,
    ModelInfoRequest,
    ModelInfoResponse,
    PredictRequest,
    PredictResponse,
    ScanSlateRequest,
    ScanSlateResponse,
    SlateRow,
)
from contracts.types import Market
from mcp_servers.common import Database, require_game, rows, source_of, tool_errors
from model import anchor, logreg
from model.backtest import run_backtest
from model.elo import MODEL_VERSION as ELO_VERSION
from model.elo import ratings_before

VERSIONS = (*logreg.FEATURE_SETS, ELO_VERSION)  # first is the default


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
        if version in logreg.FEATURE_SETS:
            return PredictResponse(
                game_id=req.game_id,
                model_version=version,
                home_win_prob=logreg.predict_game(
                    conn, req.game_id, req.as_of, logreg.FEATURE_SETS[version][0]),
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


def scan_slate(db: Database, req: ScanSlateRequest) -> ScanSlateResponse:
    """Model vs market for every game of a week: best price per side, no-vig fair probability, EV."""
    version = _resolve_version(req.model_version)
    status_filter = "" if req.include_final else " AND status <> 'final'"
    with db.session() as conn:
        games = rows(
            conn,
            "SELECT game_id, home_team, away_team, kickoff, week, game_type, is_synthetic FROM games"
            f" WHERE season = ? AND week = ?{status_filter} ORDER BY kickoff, game_id",
            [req.season, req.week],
        )
        if not games:
            kind = "" if req.include_final else "unplayed "
            raise ValueError(f"No {kind}games for season {req.season} week {req.week}")
        ids = [g["game_id"] for g in games]
        if version in logreg.FEATURE_SETS:
            probs = logreg.predict_games(conn, ids, logreg.FEATURE_SETS[version][0])
        else:
            probs = {
                g["game_id"]: ratings_before(conn, g["kickoff"], req.season).home_win_prob(
                    g["home_team"], g["away_team"])
                for g in games
            }
        quotes = rows(
            conn,
            """SELECT o.game_id, o.book, o.side, o.price_american, o.source FROM odds o
               WHERE o.market = 'moneyline' AND o.game_id IN (SELECT game_id FROM games
                     WHERE season = ? AND week = ?)
               QUALIFY row_number() OVER (PARTITION BY o.game_id, o.book, o.side
                                          ORDER BY o.captured_at DESC) = 1""",
            [req.season, req.week],
        )
    # Live books replace nflverse for a game: nflverse odds are a (possibly stale) consensus line,
    # and next to real quotes they win "best price" with prices no book is offering.
    live = {q["game_id"] for q in quotes if q["source"] != "nflverse"}
    by_game: dict[str, dict[str, dict[str, int]]] = {}  # game -> book -> side -> price
    for q in quotes:
        if q["game_id"] in live and q["source"] == "nflverse":
            continue
        by_game.setdefault(q["game_id"], {}).setdefault(q["book"], {})[q["side"]] = q["price_american"]

    out, skipped = [], []
    for g in games:
        gid = g["game_id"]
        books = {b: s for b, s in by_game.get(gid, {}).items() if "home" in s and "away" in s}
        if gid not in probs:
            skipped.append(f"{gid}: no model probability (not enough earlier-season history)")
            continue
        if not books:
            skipped.append(f"{gid}: no two-sided moneyline")
            continue
        fair_home = sum(devig_two_way(s["home"], s["away"])[0] for s in books.values()) / len(books)
        for side, model_p, fair_p in (("home", probs[gid], fair_home),
                                      ("away", 1 - probs[gid], 1 - fair_home)):
            book, price = max(((b, s[side]) for b, s in books.items()),
                              key=lambda bp: american_to_decimal(bp[1]))
            kind = anchor.assessment(fair_p, model_p, g["week"], g["game_type"])
            weight = 0.0 if kind == anchor.LATE_SEASON else anchor.MODEL_WEIGHT
            est = anchor.estimate(fair_p, model_p, weight)
            dec = american_to_decimal(price)
            ev = est * (dec - 1) - (1 - est)
            out.append(SlateRow(
                game_id=gid, home_team=g["home_team"], away_team=g["away_team"],
                kickoff=g["kickoff"], side=side, book=book, price_american=price,
                fair_p=fair_p, model_p=model_p, gap=model_p - fair_p, assessment=kind,
                estimate_p=est, edge=est - fair_p, ev=ev,
                ev_if_model_right=model_p * (dec - 1) - (1 - model_p),
                clears_threshold=ev >= req.ev_threshold, n_books=len(books),
                tier=tier_for(ev, len(books)),
            ))
    out.sort(key=lambda r: r.ev, reverse=True)
    return ScanSlateResponse(
        model_version=version, season=req.season, week=req.week, n_games=len(games),
        n_scanned=len(games) - len(skipped), ev_threshold=req.ev_threshold,
        rows=out[: req.limit], skipped=skipped, result_source=source_of(games),
    )


def backtest(db: Database, req: BacktestRequest) -> BacktestResponse:
    version = _resolve_version(req.model_version)
    unsupported = [m for m in req.markets if m != Market.MONEYLINE]
    if unsupported:
        raise ValueError(f"Backtest supports moneyline only for now, got {[str(m) for m in unsupported]}")
    if req.end_season < req.start_season:
        raise ValueError("end_season must be >= start_season")
    with db.session() as conn:
        if version in logreg.FEATURE_SETS:
            probs = logreg.walk_forward(
                conn, first_test=req.start_season, features=logreg.FEATURE_SETS[version][0])
            return run_backtest(conn, req.start_season, req.end_season, req.ev_threshold,
                                probs=probs, model_version=version)
        return run_backtest(conn, req.start_season, req.end_season, req.ev_threshold)


def model_info(db: Database, req: ModelInfoRequest) -> ModelInfoResponse:
    version = _resolve_version(req.model_version)
    with db.session() as conn:
        final = rows(conn, "SELECT kickoff, is_synthetic FROM games WHERE status = 'final'")
    trained = max((r["kickoff"] for r in final), default=None)
    is_logreg = version in logreg.FEATURE_SETS
    with db.session() as conn:
        metrics = logreg.metrics(conn, logreg.FEATURE_SETS[version][0]) if is_logreg else {}
    return ModelInfoResponse(
        model_version=version,
        kind="logreg" if is_logreg else "elo",
        trained_through=trained.date() if trained else None,
        feature_version=logreg.FEATURE_SETS[version][1] if is_logreg else None,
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

    @server.tool(
        name="scan_slate",
        description=(
            "Every moneyline side of a week: the market's no-vig probability (fair_p, the system's "
            "estimate), the model's second opinion (model_p, gap, assessment) and the best price. "
            "Rows are ranked by ev, the value of the best price against the market estimate, so a "
            "row clears the threshold only when a book beats the consensus. Each row has a tier "
            "(strong, lean or null) set by the tool from its ev and n_books. All pick numbers can "
            "be copied from its rows."
        ),
    )
    @tool_errors
    def _scan(request: ScanSlateRequest) -> ScanSlateResponse:
        return scan_slate(db, request)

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
