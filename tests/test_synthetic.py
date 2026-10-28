import pandas as pd
import pytest

from contracts.odds import american_to_implied, devig_two_way
from contracts.tools import Game, OddsQuote
from contracts.types import make_game_id
from data.db import connect, init_schema
from data.synthetic import TEAMS, generate, load, prob_to_american

SEASONS = (2022, 2023)


@pytest.fixture(scope="module")
def tables():
    return generate(seed=7, seasons=SEASONS)


def test_deterministic():
    a = generate(seed=1, seasons=(2023,), weeks=3)
    b = generate(seed=1, seasons=(2023,), weeks=3)
    c = generate(seed=2, seasons=(2023,), weeks=3)
    pd.testing.assert_frame_equal(a["odds"], b["odds"])
    assert not a["games"].equals(c["games"])


def test_everything_is_flagged_synthetic(tables):
    for name, df in tables.items():
        if "is_synthetic" in df:
            assert df["is_synthetic"].all(), name


def test_game_counts_and_ids(tables):
    g = tables["games"]
    assert len(g) == len(SEASONS) * 18 * 16
    assert g["game_id"].is_unique
    for row in g.itertuples():
        assert row.game_id == make_game_id(row.season, row.week, row.away_team, row.home_team)
        assert row.home_team != row.away_team


def test_every_team_plays_once_per_week(tables):
    g = tables["games"]
    for _, wk in g.groupby(["season", "week"]):
        assert sorted(pd.concat([wk.home_team, wk.away_team])) == sorted(TEAMS)


def test_rows_validate_against_contracts(tables):
    for row in tables["games"].replace({float("nan"): None}).to_dict("records"):
        Game(**{k: v for k, v in row.items() if k in Game.model_fields})
    for row in tables["odds"].to_dict("records"):
        OddsQuote(**{k: v for k, v in row.items() if k in OddsQuote.model_fields})


def test_upcoming_slate_has_no_scores_or_closing_odds(tables):
    g, o = tables["games"], tables["odds"]
    up = g[g.status == "scheduled"]
    assert len(up) == 16 and (up.week == 18).all() and up.season.eq(SEASONS[-1]).all()
    assert up.home_score.isna().all()
    assert not o[o.game_id.isin(up.game_id)].is_closing.any()
    done = g[g.status == "final"]
    assert done.home_score.notna().all() and done.away_score.notna().all()


def test_each_final_game_has_closing_odds_for_every_market(tables):
    o = tables["odds"]
    closing = o[o.is_closing]
    n_final = (tables["games"].status == "final").sum()
    assert closing.groupby("game_id").size().eq(len(["a", "b"]) * 6).all()
    assert closing.game_id.nunique() == n_final


def test_odds_are_well_formed(tables):
    o = tables["odds"]
    assert (o.price_american.abs() >= 100).all()
    ml = o[o.market == "moneyline"]
    assert ml.line.isna().all()
    assert o[o.market != "moneyline"].line.notna().all()
    assert set(o[o.market == "total"].side) == {"over", "under"}


def test_vig_is_realistic(tables):
    ml = tables["odds"].query("market == 'moneyline' and is_closing and book == 'synth_book_a'")
    pairs = ml.pivot(index="game_id", columns="side", values="price_american")
    over = [devig_two_way(int(h), int(a))[2] for h, a in zip(pairs.home, pairs.away, strict=True)]
    assert 0.03 < sum(over) / len(over) < 0.06


def test_market_is_informative_but_not_perfect(tables):
    """Favorites should win more than coin-flips, and home teams slightly more than half."""
    g = tables["games"].query("status == 'final'").set_index("game_id")
    ml = tables["odds"].query("market == 'moneyline' and is_closing and book == 'synth_book_a'")
    fav = ml.assign(p=ml.price_american.map(american_to_implied)).sort_values("p").groupby("game_id").last()
    fav_won = [
        (g.loc[gid, "home_score"] > g.loc[gid, "away_score"]) == (r.side == "home")
        for gid, r in fav.iterrows()
    ]
    assert 0.58 < sum(fav_won) / len(fav_won) < 0.80
    home_rate = (g.home_score > g.away_score).mean()
    assert 0.50 < home_rate < 0.65


def test_stats_and_rest_days(tables):
    ts = tables["team_stats"]
    assert len(ts) == 2 * len(tables["games"])
    assert ts.rest_days.dropna().between(3, 20).all()
    assert (ts.is_home.groupby(ts.game_id).sum() == 1).all()


def test_prob_to_american_never_in_dead_zone():
    for p in [0.01, 0.2, 0.4999, 0.5, 0.5001, 0.8, 0.99]:
        assert abs(prob_to_american(p)) >= 100


def test_loads_into_schema_and_reload_replaces():
    conn = connect(":memory:")
    init_schema(conn)
    t = generate(seed=3, seasons=(2023,), weeks=2)
    counts = load(conn, t)
    assert conn.execute("SELECT count(*) FROM games").fetchone()[0] == counts["games"] == 32
    assert conn.execute("SELECT count(*) FROM odds").fetchone()[0] == counts["odds"]
    load(conn, t)  # second load replaces, no duplicates
    assert conn.execute("SELECT count(*) FROM games").fetchone()[0] == 32
    assert conn.execute("SELECT count(*) FROM line_history").fetchone()[0] == counts["odds"]
    conn.close()


def test_real_rows_survive_clear():
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute(
        "INSERT INTO games (game_id, season, week, home_team, away_team, is_synthetic) "
        "VALUES ('real1', 2024, 1, 'KC', 'BAL', false)"
    )
    load(conn, generate(seed=3, seasons=(2023,), weeks=1))
    load(conn, generate(seed=4, seasons=(2023,), weeks=1))
    assert conn.execute("SELECT count(*) FROM games WHERE game_id = 'real1'").fetchone()[0] == 1
    conn.close()
