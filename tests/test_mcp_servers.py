import asyncio
from datetime import datetime

import pytest
from mcp.client import Client

from contracts.odds import american_to_decimal, american_to_implied
from contracts.tools import (
    TOOLS,
    BacktestRequest,
    GetCurrentOddsRequest,
    GetLineHistoryRequest,
    GetPlayerLogsRequest,
    GetRestDaysRequest,
    GetTeamGamesRequest,
    ImpliedProbRequest,
    ModelInfoRequest,
    PredictRequest,
    ScanSlateRequest,
)
from contracts.types import Market, ResultSource, Side
from data.db import connect, init_schema
from data.synthetic import generate, load
from mcp_servers import context as context_srv
from mcp_servers import exchanges as exchanges_srv
from mcp_servers import memory as memory_srv
from mcp_servers import model as model_srv
from mcp_servers import odds as odds_srv
from mcp_servers import stats as stats_srv
from mcp_servers.common import Database
from model.elo import HOME_ADV


@pytest.fixture(scope="module")
def db():
    conn = connect(":memory:")
    init_schema(conn)
    load(conn, generate(seed=11, seasons=(2022, 2023)))
    yield Database(conn=conn)
    conn.close()


def a_game(db, **where):
    sql = "SELECT game_id FROM games WHERE " + " AND ".join(f"{k} = ?" for k in where) + " LIMIT 1"
    with db.session() as conn:
        return conn.execute(sql, list(where.values())).fetchone()[0]


# ---------------------------------------------------------------- stats


def test_team_games_newest_first_and_limited(db):
    r = stats_srv.get_team_games(db, GetTeamGamesRequest(team="kc", limit=5))
    assert len(r.games) == 5
    assert all("KC" in (g.home_team, g.away_team) for g in r.games)
    kicks = [g.kickoff for g in r.games]
    assert kicks == sorted(kicks, reverse=True)
    assert r.result_source == ResultSource.FIXTURE


def test_team_games_point_in_time_and_season(db):
    r = stats_srv.get_team_games(db, GetTeamGamesRequest(team="KC", season=2023, before=datetime(2023, 10, 1).date()))
    assert r.games and all(g.season == 2023 and g.kickoff < datetime(2023, 10, 1) for g in r.games)


def test_player_logs(db):
    with pytest.raises(ValueError):
        stats_srv.get_player_logs(db, GetPlayerLogsRequest())
    r = stats_srv.get_player_logs(db, GetPlayerLogsRequest(team="den", last_n=3))
    assert len(r.logs) == 3 and r.logs[0].stats["pass_yds"] > 0
    by_name = stats_srv.get_player_logs(db, GetPlayerLogsRequest(player_name="den quarter"))
    assert by_name.logs and by_name.logs[0].team == "DEN"


def test_rest_days(db):
    gid = a_game(db, season=2023, week=5)
    r = stats_srv.get_rest_days(db, GetRestDaysRequest(game_id=gid))
    assert r.home_rest_days is not None and r.away_rest_days is not None
    with pytest.raises(ValueError):
        stats_srv.get_rest_days(db, GetRestDaysRequest(game_id="nope"))


# ---------------------------------------------------------------- odds


def test_current_odds_latest_snapshot_per_key(db):
    final = a_game(db, season=2023, week=3)
    r = odds_srv.get_current_odds(db, GetCurrentOddsRequest(game_id=final))
    assert len(r.quotes) == 12  # 2 books x 3 markets x 2 sides
    assert all(q.is_closing for q in r.quotes)
    upcoming = a_game(db, season=2023, week=18)
    u = odds_srv.get_current_odds(db, GetCurrentOddsRequest(game_id=upcoming))
    assert len(u.quotes) == 12 and not any(q.is_closing for q in u.quotes)


def test_current_odds_filters(db):
    r = odds_srv.get_current_odds(db, GetCurrentOddsRequest(season=2023, week=18, markets=[Market.TOTAL], books=["synth_book_a"]))
    assert len(r.quotes) == 16 * 2 and {q.market for q in r.quotes} == {Market.TOTAL}
    with pytest.raises(ValueError):
        odds_srv.get_current_odds(db, GetCurrentOddsRequest())
    with pytest.raises(ValueError):
        odds_srv.get_current_odds(db, GetCurrentOddsRequest(season=2023))


def test_line_history_ordered(db):
    gid = a_game(db, season=2022, week=2)
    r = odds_srv.get_line_history(
        db, GetLineHistoryRequest(game_id=gid, market=Market.SPREAD, side=Side.HOME, book="synth_book_a")
    )
    assert len(r.history) == 2
    assert r.history[0].captured_at < r.history[1].captured_at and r.history[1].is_closing


def test_implied_prob():
    r = odds_srv.implied_prob(ImpliedProbRequest(prices_american=[-110, -110]))
    assert r.fair_probs == pytest.approx([0.5, 0.5])
    assert r.raw_probs[0] == pytest.approx(american_to_implied(-110))
    assert r.overround == pytest.approx(0.0476, abs=1e-3)
    assert r.result_source == "computed"


# ---------------------------------------------------------------- model


def test_predict_is_a_probability(db):
    gid = a_game(db, season=2023, week=10)
    r = model_srv.predict(db, PredictRequest(game_id=gid, model_version="elo_v1"))
    assert 0 < r.home_win_prob < 1 and r.pred_margin is not None and r.model_version == "elo_v1"
    up = model_srv.predict(db, PredictRequest(game_id=a_game(db, season=2023, week=18), model_version="elo_v1"))
    assert 0 < up.home_win_prob < 1  # upcoming slate works


def test_predict_with_no_history_is_home_advantage_only(db):
    gid = a_game(db, season=2023, week=10)
    r = model_srv.predict(db, PredictRequest(game_id=gid, as_of=datetime(2000, 1, 1), model_version="elo_v1"))
    assert r.home_win_prob == pytest.approx(1 / (1 + 10 ** (-HOME_ADV / 400)))
    assert r.pred_margin == pytest.approx(HOME_ADV / 25)


def test_predict_ignores_the_future():
    conn = connect(":memory:")
    init_schema(conn)
    load(conn, generate(seed=3, seasons=(2023,), weeks=8, upcoming_last_week=False))
    d = Database(conn=conn)
    gid = a_game(d, season=2023, week=5)
    req = PredictRequest(game_id=gid, model_version="elo_v1")
    before = model_srv.predict(d, req).home_win_prob
    ko = conn.execute("SELECT kickoff FROM games WHERE game_id = ?", [gid]).fetchone()[0]
    conn.execute("UPDATE games SET home_score = 0, away_score = 60 WHERE kickoff >= ?", [ko])
    assert model_srv.predict(d, req).home_win_prob == before
    conn.close()


def test_unknown_game_and_version(db):
    with pytest.raises(ValueError):
        model_srv.predict(db, PredictRequest(game_id="nope"))
    with pytest.raises(ValueError):
        model_srv.predict(db, PredictRequest(game_id=a_game(db, week=3), model_version="gbm_v9"))


def test_model_info(db):
    r = model_srv.model_info(db, ModelInfoRequest(model_version="elo_v1"))
    assert r.kind == "elo" and r.is_synthetic and r.trained_through is not None


def test_backtest_beats_coin_flip_on_synthetic(db):
    r = model_srv.backtest(db, BacktestRequest(start_season=2023, end_season=2023, model_version="elo_v1"))
    assert r.n_games == 17 * 16  # final week is the upcoming slate
    assert r.log_loss < 0.693 and r.brier < 0.25
    assert r.n_bets > 0 and r.roi_ci_low <= r.roi <= r.roi_ci_high
    assert r.avg_clv is not None
    assert r == model_srv.backtest(
        db, BacktestRequest(start_season=2023, end_season=2023, model_version="elo_v1")
    )  # deterministic


def test_backtest_rejects_bad_requests(db):
    with pytest.raises(ValueError):
        model_srv.backtest(db, BacktestRequest(start_season=2023, end_season=2023, markets=[Market.SPREAD]))
    with pytest.raises(ValueError):
        model_srv.backtest(db, BacktestRequest(start_season=2023, end_season=2022))
    with pytest.raises(ValueError):
        model_srv.backtest(db, BacktestRequest(start_season=1990, end_season=1990))


def test_logreg_is_the_default_model(db):
    gid = a_game(db, season=2023, week=10)
    r = model_srv.predict(db, PredictRequest(game_id=gid))
    assert r.model_version == "logreg_v3" and 0 < r.home_win_prob < 1
    info = model_srv.model_info(db, ModelInfoRequest())
    assert info.kind == "logreg" and info.feature_version == "feat_v3"
    assert 0 < info.metrics["log_loss"] < 0.8 and info.metrics["n_games"] > 0


def test_logreg_needs_history(db):
    with pytest.raises(ValueError, match="elo_v1"):  # first synthetic season has no earlier data
        model_srv.predict(db, PredictRequest(game_id=a_game(db, season=2022, week=3)))


def test_logreg_ignores_the_future():
    conn = connect(":memory:")
    init_schema(conn)
    load(conn, generate(seed=5, seasons=(2022, 2023), weeks=14, upcoming_last_week=False))
    d = Database(conn=conn)
    gid = a_game(d, season=2023, week=9)
    before = model_srv.predict(d, PredictRequest(game_id=gid)).home_win_prob
    ko = conn.execute("SELECT kickoff FROM games WHERE game_id = ?", [gid]).fetchone()[0]
    conn.execute("UPDATE games SET home_score = 0, away_score = 60 WHERE kickoff >= ?", [ko])
    assert model_srv.predict(d, PredictRequest(game_id=gid)).home_win_prob == before
    conn.close()


def test_logreg_backtest_uses_walk_forward_probs(db):
    r = model_srv.backtest(db, BacktestRequest(start_season=2023, end_season=2023))
    assert r.model_version == "logreg_v3" and r.n_games == 17 * 16 and r.log_loss < 0.75


# ---------------------------------------------------------------- server wiring

SERVERS = {"stats": stats_srv, "odds": odds_srv, "model": model_srv, "context": context_srv,
           "exchanges": exchanges_srv, "memory": memory_srv}


@pytest.mark.parametrize("name", SERVERS)
def test_server_exposes_exactly_the_contract_tools(db, name):
    async def go():
        async with Client(SERVERS[name].build_server(db)) as c:
            return {t.name for t in (await c.list_tools()).tools}

    expected = {t for t, spec in TOOLS.items() if spec.server == name}
    assert asyncio.run(go()) == expected


def test_end_to_end_over_mcp_client(db):
    gid = a_game(db, season=2023, week=5)

    async def call(module, tool, args):
        async with Client(module.build_server(db)) as c:
            res = await c.call_tool(tool, {"request": args})
            assert not res.is_error
            return TOOLS[tool].response.model_validate(res.structured_content)

    rest = asyncio.run(call(stats_srv, "get_rest_days", {"game_id": gid}))
    quotes = asyncio.run(call(odds_srv, "get_current_odds", {"game_id": gid, "markets": ["moneyline"]}))
    pred = asyncio.run(call(model_srv, "predict", {"game_id": gid}))
    assert rest.game_id == gid and len(quotes.quotes) == 4 and 0 < pred.home_win_prob < 1


def test_tool_errors_surface_to_the_client(db):
    async def go():
        async with Client(stats_srv.build_server(db)) as c:
            return await c.call_tool("get_rest_days", {"request": {"game_id": "nope"}})

    res = asyncio.run(go())
    assert res.is_error and "Unknown game_id" in res.content[0].text


def test_missing_database_gives_actionable_error(tmp_path):
    async def go():
        server = stats_srv.build_server(Database(path=str(tmp_path / "missing.duckdb")))
        async with Client(server) as c:
            return await c.call_tool("get_rest_days", {"request": {"game_id": "x"}})

    res = asyncio.run(go())
    text = res.content[0].text
    assert res.is_error and "not found" in text and "python -m data.bootstrap build" in text
    assert "locked" not in text  # a missing file is not a lock


def test_a_locked_database_is_called_locked_and_never_told_to_rebuild(tmp_path, monkeypatch):
    import duckdb

    from mcp_servers import common

    path = tmp_path / "held.duckdb"
    path.write_bytes(b"x")  # the file exists: it is open elsewhere, not missing

    def locked(*_a, **_k):
        raise duckdb.IOException("Could not set lock on file")

    monkeypatch.setattr(common, "connect", locked)
    monkeypatch.setattr(common.time, "sleep", lambda _s: None)  # do not wait through the retries in a test
    with pytest.raises(ValueError, match="locked by another process") as err, Database(path=str(path)).session():
        pass
    assert "do not rebuild" in str(err.value) and "synthetic" not in str(err.value)


def test_a_brief_lock_is_waited_out_and_a_missing_file_is_not_retried(tmp_path, monkeypatch):
    import duckdb

    from mcp_servers import common

    path = tmp_path / "busy.duckdb"
    duckdb.connect(str(path)).close()
    real_connect, attempts, sleeps = common.connect, [], []

    def flaky(*a, **k):
        attempts.append(1)
        if len(attempts) < 3:  # the logger is mid-write for the first two tries
            raise duckdb.IOException("Could not set lock on file")
        return real_connect(*a, **k)

    monkeypatch.setattr(common, "connect", flaky)
    monkeypatch.setattr(common.time, "sleep", sleeps.append)
    with Database(path=str(path)).session() as conn:
        assert conn.execute("SELECT 42").fetchone() == (42,)
    assert len(attempts) == 3 and sleeps == [0.25, 0.5]  # two waits, growing, then it worked
    attempts.clear()
    sleeps.clear()
    with pytest.raises(ValueError, match="not found"), Database(path=str(tmp_path / "nope.duckdb")).session():
        pass
    assert len(attempts) == 1 and sleeps == []  # a file that does not exist is reported at once


def test_a_broken_query_tells_the_agent_what_failed_instead_of_a_generic_error():
    import duckdb
    from mcp.server.mcpserver.exceptions import ToolError

    from mcp_servers.common import tool_errors

    @tool_errors
    def broken():
        duckdb.connect(":memory:").execute("SELECT body FROM rag_docs")

    with pytest.raises(ToolError) as err:
        broken()
    text = str(err.value)
    assert "Data tool failed (CatalogException)" in text and "rag_docs" in text and "do not guess" in text


# ---------------------------------------------------------------- scan_slate


def test_scan_slate_is_market_anchored_and_ranked_by_line_shopping_value(db):
    r = model_srv.scan_slate(db, ScanSlateRequest(season=2023, week=18, limit=50))
    assert r.model_version == "logreg_v3" and r.n_games == r.n_scanned == 16 and not r.skipped
    assert len(r.rows) == 32  # both sides of each game
    evs = [x.ev for x in r.rows]
    assert evs == sorted(evs, reverse=True)
    for x in r.rows:
        dec = american_to_decimal(x.price_american)
        assert x.estimate_p == pytest.approx(x.fair_p)  # MODEL_WEIGHT is 0: the market is the estimate
        assert x.edge == pytest.approx(0) and x.gap == pytest.approx(x.model_p - x.fair_p)
        assert x.ev == pytest.approx(x.fair_p * (dec - 1) - (1 - x.fair_p))  # price vs the consensus
        assert x.ev_if_model_right == pytest.approx(x.model_p * (dec - 1) - (1 - x.model_p))
        assert x.assessment == "late_season_model_unreliable"  # week 18
        assert x.clears_threshold == (x.ev >= r.ev_threshold)
    top = r.rows[0]
    p = model_srv.predict(db, PredictRequest(game_id=top.game_id)).home_win_prob
    assert top.model_p == pytest.approx(p if top.side == "home" else 1 - p)  # same model as predict


def test_scan_slate_flags_disagreements_in_regular_season(db):
    r = model_srv.scan_slate(db, ScanSlateRequest(season=2023, week=5, include_final=True, limit=50))
    kinds = {x.assessment for x in r.rows}
    assert kinds <= {"agrees", "model_disagrees"}
    for x in r.rows:
        assert (x.assessment == "agrees") == (abs(x.gap) < 0.03)


def test_backtest_reports_the_market_bar_to_beat(db):
    r = model_srv.backtest(db, BacktestRequest(start_season=2023, end_season=2023))
    assert r.market_log_loss is not None and 0 < r.market_log_loss < 0.8


def test_scan_slate_best_price_and_limit(db):
    r = model_srv.scan_slate(db, ScanSlateRequest(season=2023, week=18, limit=3))
    assert len(r.rows) == 3
    x = r.rows[0]
    with db.session() as conn:
        prices = [p for (p,) in conn.execute(
            "SELECT price_american FROM odds WHERE game_id = ? AND market = 'moneyline' AND side = ?"
            " QUALIFY row_number() OVER (PARTITION BY book ORDER BY captured_at DESC) = 1",
            [x.game_id, x.side]).fetchall()]  # latest quote per book
    assert x.price_american == max(prices, key=american_to_decimal)


def test_scan_slate_respects_final_games_and_errors(db):
    with pytest.raises(ValueError, match="unplayed"):
        model_srv.scan_slate(db, ScanSlateRequest(season=2023, week=5))  # all played
    replay = model_srv.scan_slate(db, ScanSlateRequest(season=2023, week=5, include_final=True))
    assert replay.n_games == 16
    elo = model_srv.scan_slate(db, ScanSlateRequest(season=2023, week=18, model_version="elo_v1"))
    assert elo.model_version == "elo_v1" and elo.rows
    first_season = model_srv.scan_slate(
        db, ScanSlateRequest(season=2022, week=5, include_final=True))
    assert first_season.n_scanned == 0 and len(first_season.skipped) == 16  # no history: skipped


def test_predict_games_equals_predict_game(db):
    from model import logreg

    with db.session() as conn:
        ids = [r[0] for r in conn.execute(
            "SELECT game_id FROM games WHERE season = 2023 AND week IN (3, 12) LIMIT 8").fetchall()]
        many = logreg.predict_games(conn, ids)
        for gid in ids:
            assert many[gid] == pytest.approx(logreg.predict_game(conn, gid))


def test_logreg_v2_is_still_selectable(db):
    gid = a_game(db, season=2023, week=10)
    v2 = model_srv.predict(db, PredictRequest(game_id=gid, model_version="logreg_v2"))
    assert v2.model_version == "logreg_v2" and 0 < v2.home_win_prob < 1
    info = model_srv.model_info(db, ModelInfoRequest(model_version="logreg_v2"))
    assert info.feature_version == "feat_v2"
