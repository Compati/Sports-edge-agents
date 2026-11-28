"""model-mcp: win probabilities, backtests and model metadata.

Serves `logreg_v3` (default), `logreg_v2` and the Elo baseline (`elo_v1`). New models are added by extending
`VERSIONS`; the tool signatures in contracts/tools.py do not change.

Run over stdio:  python -m mcp_servers.model
"""
from __future__ import annotations

from datetime import UTC, datetime

from mcp.server.mcpserver import MCPServer

from contracts import confidence
from contracts.odds import american_to_decimal, devig_two_way
from contracts.tiers import tier_for
from contracts.tools import (
    BacktestRequest,
    BacktestResponse,
    GameEvidenceRow,
    GamePredictionRow,
    GetDataFreshnessRequest,
    GetDataFreshnessResponse,
    GetGameEvidenceRequest,
    GetGameEvidenceResponse,
    ModelInfoRequest,
    ModelInfoResponse,
    PredictRequest,
    PredictResponse,
    PredictSlateRequest,
    PredictSlateResponse,
    ScanSlateRequest,
    ScanSlateResponse,
    SlateRow,
    SourceFreshnessRow,
    TeamForm,
)
from contracts.types import Market, ResultSource
from mcp_servers.common import Database, require_game, rows, source_of, tool_errors
from model import anchor, consensus, freshness, logreg, triage
from model.backtest import run_backtest
from model.elo import MODEL_VERSION as ELO_VERSION
from model.elo import ratings_before

VERSIONS = (*logreg.FEATURE_SETS, ELO_VERSION)  # first is the default


def _now() -> datetime:
    """Naive UTC, like every timestamp in the database. A function so tests can pin the clock."""
    return datetime.now(UTC).replace(tzinfo=None)


def get_data_freshness(db: Database, req: GetDataFreshnessRequest) -> GetDataFreshnessResponse:
    now = _now()
    with db.session() as conn:
        f = freshness.compute(conn, req.season, req.week, now)
    return GetDataFreshnessResponse(
        season=req.season, week=req.week, as_of=now, odds_stale=f.odds_stale, odds_age_hours=f.odds_age_hours,
        summary=f.summary, result_source=ResultSource.COMPUTED,
        sources=[SourceFreshnessRow(source=s.source, status=s.status, newest_at=s.newest_at, age_hours=s.age_hours,
                                    detail=s.detail) for s in f.sources])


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
        if not req.include_final:
            # nflverse marks a game final hours after the whistle (or never, if nobody refreshed): a game past its
            # kickoff is not a pick to offer, whatever its status says. Synthetic demo games keep their fake dates.
            now = _now()
            games = [g for g in games if g["is_synthetic"] or g["kickoff"] is None or g["kickoff"] > now]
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
        fresh = freshness.compute(conn, req.season, req.week, _now())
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
        rows=out[: req.limit], skipped=skipped, odds_stale=fresh.odds_stale,
        odds_age_hours=fresh.odds_age_hours, result_source=source_of(games),
    )


def _model_probs(conn, games: list[dict], version: str, season: int) -> dict[str, float]:
    ids = [g["game_id"] for g in games]
    if version in logreg.FEATURE_SETS:
        return logreg.predict_games(conn, ids, logreg.FEATURE_SETS[version][0])
    return {g["game_id"]: ratings_before(conn, g["kickoff"], season).home_win_prob(
        g["home_team"], g["away_team"]) for g in games}


def predict_slate(db: Database, req: PredictSlateRequest) -> PredictSlateResponse:
    """The market baseline for every game of a week, with every source beside it.

    market_p is the sportsbooks' no-vig consensus (else usable exchanges, else the model). Kalshi and
    Polymarket are reported next to it, not mixed in: the agents weigh them. base_confidence (1-10) is
    the baseline's, computed here; the agent sets its own.
    """
    version = _resolve_version(req.model_version)
    status_filter = "" if req.include_final else " AND status <> 'final'"
    with db.session() as conn:
        games = rows(
            conn,
            "SELECT game_id, home_team, away_team, kickoff, is_synthetic FROM games"
            f" WHERE season = ? AND week = ?{status_filter} ORDER BY kickoff, game_id",
            [req.season, req.week])
        if not games:
            raise ValueError(f"No games for season {req.season} week {req.week}")
        ids = [g["game_id"] for g in games]
        probs = _model_probs(conn, games, version, req.season)
        books = consensus.book_views(conn, ids)
        venues = consensus.venue_views(conn, ids)
        fresh = freshness.compute(conn, req.season, req.week, _now())
    stale = fresh.odds_stale
    out, skipped = [], []
    for g in games:
        gid = g["game_id"]
        book = books.get(gid)
        views = venues.get(gid, {})
        ex_home, n_venues = consensus.exchange_mean(views)
        home_p, basis = consensus.baseline(None if book is None else book[0], ex_home, probs.get(gid))
        if home_p is None:
            skipped.append(f"{gid}: no sportsbook, exchange or model probability")
            continue
        home = home_p >= 0.5

        def side_p(p: float | None, home: bool = home) -> float | None:
            return None if p is None else round(p if home else 1 - p, 4)

        market_p = side_p(home_p)
        n_books = book[1] if book else 0
        flags = []
        if book and ex_home is not None and consensus.disagree(book[0], ex_home):
            flags.append("exchange_disagrees")
        if basis == "model":
            flags.append("no_market")
        elif n_books + n_venues < confidence.MIN_SOURCES_FOR_FULL_SCALE:
            flags.append("thin_market")
        if book and book[2] == "nflverse":
            flags.append("stale_line")
        if stale and basis != "model":
            flags.append("stale_data")
        if market_p < 0.55:
            flags.append("toss_up")
        kalshi, poly = views.get("kalshi"), views.get("polymarket")
        out.append(GamePredictionRow(
            game_id=gid, home_team=g["home_team"], away_team=g["away_team"], kickoff=g["kickoff"],
            market_side="home" if home else "away", market_team=g["home_team" if home else "away_team"],
            market_p=market_p, basis=basis, book_p=side_p(None if book is None else book[0]),
            n_books=n_books, exchange_p=side_p(ex_home),
            kalshi_p=side_p(kalshi.home_p if kalshi and kalshi.usable else None),
            polymarket_p=side_p(poly.home_p if poly and poly.usable else None),
            model_p=side_p(probs.get(gid)), flags=flags,
            base_confidence=confidence.base_confidence(market_p, basis, n_books, n_venues, stale),
            confidence_cap=confidence.confidence_cap(basis, n_books, n_venues, stale),
        ))
    return PredictSlateResponse(
        season=req.season, week=req.week, model_version=version, n_games=len(games), rows=out,
        skipped=skipped, odds_stale=stale, odds_age_hours=fresh.odds_age_hours, result_source=source_of(games))


def _team_form(conn, team: str, before, n: int = 4) -> TeamForm:
    """Record and points over the team's last `n` finals before `before` (rest days are filled in by the caller)."""
    found = conn.execute(
        "SELECT home_team, home_score, away_score FROM games WHERE status = 'final' AND kickoff < ?"
        " AND (home_team = ? OR away_team = ?) AND home_score IS NOT NULL ORDER BY kickoff DESC LIMIT ?",
        [before, team, team, n]).fetchall()
    form = TeamForm(team=team, last_n=len(found))
    for home_team, home_score, away_score in found:
        mine, theirs = (home_score, away_score) if home_team == team else (away_score, home_score)
        form.points_for += mine
        form.points_against += theirs
        form.wins += mine > theirs
        form.losses += mine < theirs
    return form


def _line_moves(conn, game_ids: list[str]) -> dict[str, tuple[float, float]]:
    """game_id -> (first, latest) books' no-vig HOME probability: each live book's first and latest two-sided
    snapshot, averaged over the books that have at least two. Absent when no book has moved through time."""
    if not game_ids:
        return {}
    marks = ", ".join("?" * len(game_ids))
    quotes = conn.execute(
        f"SELECT game_id, book, captured_at, side, price_american FROM odds WHERE market = 'moneyline'"
        f" AND source <> 'nflverse' AND NOT is_synthetic AND game_id IN ({marks}) ORDER BY captured_at",
        game_ids).fetchall()
    snaps: dict[tuple[str, str], dict] = {}
    for gid, book, at, side, price in quotes:
        snaps.setdefault((gid, book), {}).setdefault(at, {})[side] = price
    per_game: dict[str, list[tuple[float, float]]] = {}
    for (gid, _book), by_time in snaps.items():
        two_sided = [s for _, s in sorted(by_time.items()) if "home" in s and "away" in s]
        if len(two_sided) >= 2:
            first, last = (devig_two_way(s["home"], s["away"])[0] for s in (two_sided[0], two_sided[-1]))
            per_game.setdefault(gid, []).append((first, last))
    return {gid: (sum(a for a, _ in v) / len(v), sum(b for _, b in v) / len(v)) for gid, v in per_game.items()}


def get_game_evidence(db: Database, req: GetGameEvidenceRequest) -> GetGameEvidenceResponse:
    """One compact row per game: the market baseline, every source, form, rest, line movement and whether the
    game is worth a skeptic's time (decided in code). It replaces the per-game lookups the specialists did."""
    slate = predict_slate(db, PredictSlateRequest(season=req.season, week=req.week, model_version=req.model_version))
    wanted = set(req.game_ids) if req.game_ids else None
    rows = [r for r in slate.rows if wanted is None or r.game_id in wanted]
    if wanted and (missing := sorted(wanted - {r.game_id for r in slate.rows})):
        raise ValueError(f"Not in season {req.season} week {req.week}: {', '.join(missing)}")
    out = []
    with db.session() as conn:
        moves = _line_moves(conn, [r.game_id for r in rows])
        for r in rows:
            rest = {is_home: days for is_home, days in conn.execute(
                "SELECT is_home, rest_days FROM team_stats WHERE game_id = ?", [r.game_id]).fetchall()}
            kickoff = r.kickoff or datetime.max
            home, away = _team_form(conn, r.home_team, kickoff), _team_form(conn, r.away_team, kickoff)
            home.rest_days, away.rest_days = rest.get(True), rest.get(False)
            rest_gap = None if home.rest_days is None or away.rest_days is None else abs(home.rest_days - away.rest_days)
            open_p = now_p = None
            if r.game_id in moves:
                oriented = (lambda p: p) if r.market_side == "home" else (lambda p: 1 - p)
                open_p, now_p = (round(oriented(p), 4) for p in moves[r.game_id])
            move = None if open_p is None else round(now_p - open_p, 4)
            gap = None if r.exchange_p is None or r.book_p is None else round(r.exchange_p - r.book_p, 4)
            reasons = triage.candidate_reasons(r.flags, r.base_confidence, move)
            out.append(GameEvidenceRow(
                **r.model_dump(), exchange_gap=gap, open_book_p=open_p, line_move=move, home_form=home,
                away_form=away, rest_gap=rest_gap, skeptic_candidate=bool(reasons), candidate_reasons=reasons))
    return GetGameEvidenceResponse(
        season=req.season, week=req.week, n_games=len(out), odds_stale=slate.odds_stale,
        odds_age_hours=slate.odds_age_hours, rows=out, skipped=slate.skipped, result_source=slate.result_source)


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

    @server.tool(
        name="predict_slate",
        description=(
            "The market baseline for EVERY game of a week (none dropped): the favourite (market_side), "
            "market_p (sportsbook consensus, else exchanges, else model), each source's own probability "
            "(book_p, exchange_p, kalshi_p, polymarket_p, model_p, all for market_side), flags, a "
            "base_confidence (1-10) and the confidence_cap the evidence allows. Copy numbers from its rows."
        ),
    )
    @tool_errors
    def _predict_slate(request: PredictSlateRequest) -> PredictSlateResponse:
        return predict_slate(db, request)

    @server.tool(
        name="get_data_freshness",
        description=(
            "How old each input for a week is: sportsbook prices, exchange quotes, injury reports, news and game "
            "results, each ok / stale / missing, plus odds_stale (set in code). Call it before trusting a slate: "
            "stale sportsbook prices cap confidence in predict_slate, and a stale database explains a thin market."
        ),
    )
    @tool_errors
    def _freshness(request: GetDataFreshnessRequest) -> GetDataFreshnessResponse:
        return get_data_freshness(db, request)

    @server.tool(
        name="get_game_evidence",
        description=(
            "One compact row per game of a week: the market baseline (favourite, probability, base_confidence, "
            "confidence_cap, flags), every source (books, Kalshi, Polymarket, model), the exchange gap, line movement "
            "since the first snapshot, both teams' rest days and last-4 record, and skeptic_candidate (set in code: "
            "something is off). Use it instead of calling odds, exchange and stats tools game by game."
        ),
    )
    @tool_errors
    def _evidence(request: GetGameEvidenceRequest) -> GetGameEvidenceResponse:
        return get_game_evidence(db, request)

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
