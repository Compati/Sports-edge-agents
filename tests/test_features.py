import pandas as pd

from data.db import connect, init_schema
from model.backtest import run_backtest
from model.features import FEATURES, build_features
from model.logreg import walk_forward


def _games(n=40):
    rows = []
    for i in range(n):
        h, a = ("A", "B") if i % 2 == 0 else ("C", "A")
        rows.append(dict(
            game_id=f"g{i}", season=2020 + i // 20, week=i % 20 + 1, game_type="REG",
            kickoff=pd.Timestamp("2020-09-01") + pd.Timedelta(days=7 * i), status="final",
            home_team=h, away_team=a, home_score=20 + (i % 7), away_score=17 + (i % 5),
            h_off=0.1 * (i % 3), h_def=0.05, h_rest=7, a_off=-0.05 * (i % 4), a_def=0.0, a_rest=6,
        ))
    return pd.DataFrame(rows)


def test_features_ignore_own_result_and_future():
    base = _games()
    f0 = build_features(base)
    changed = base.copy()
    k = 25  # rewrite game 25's result and box score and everything after it
    for col, val in (("home_score", 99), ("away_score", 0), ("h_off", 5.0), ("a_def", -5.0)):
        changed.loc[k:, col] = val
    f1 = build_features(changed)
    cols = FEATURES
    pd.testing.assert_frame_equal(f0.loc[:k, cols], f1.loc[:k, cols])  # up to and including game k
    assert not f0.loc[k + 1 :, cols].equals(f1.loc[k + 1 :, cols])  # later games do see the change


def test_features_use_only_finished_games_for_state():
    g = _games(10)
    g.loc[9, ["status", "home_score", "away_score"]] = ["scheduled", None, None]
    f = build_features(g)
    assert f.loc[9, "y"] != f.loc[9, "y"]  # NaN: unplayed game has no label but still gets features


def test_walk_forward_trains_only_on_earlier_seasons():
    conn = connect(":memory:")
    init_schema(conn)
    for s in range(2018, 2022):
        for i in range(60):
            h, a = ("A", "B") if i % 2 else ("B", "A")
            conn.execute(
                "INSERT INTO games (game_id, season, week, kickoff, home_team, away_team,"
                " home_score, away_score, status) VALUES (?,?,?,?,?,?,?,?, 'final')",
                [f"{s}_{i}", s, i % 18 + 1, f"{s}-09-01 13:00:00", h, a, 24 + i % 5, 22 + i % 4],
            )
    probs = walk_forward(conn, first_test=2020)
    assert {k.split("_")[0] for k in probs} == {"2020", "2021"}
    assert all(0 < p < 1 for p in probs.values())
    r = run_backtest(conn, 2020, 2021, probs=probs, model_version="logreg_v1")
    assert r.model_version == "logreg_v1" and r.n_games == len(probs)


def test_qb_feature_uses_only_prior_games_and_shrinks_new_qbs():
    g = _games(12)
    g["h_qb"], g["a_qb"] = "QH", "QA"
    g["h_qb_epa"], g["a_qb_epa"] = 20.0, -20.0
    g["h_qb_db"], g["a_qb_db"] = 40.0, 40.0
    f = build_features(g)
    assert f.loc[0, "d_qb"] == 0  # nobody has history before the first game
    assert f.loc[1, "d_qb"] != 0 and f.loc[11, "d_qb"] > f.loc[1, "d_qb"] > 0
    assert f.loc[11, "d_qb"] < 1.0  # shrunk: 0.5 EPA/dropback raw, prior pulls it down
    # Rewriting game 6's own QB stats must not change game 6's feature, only later ones.
    g2 = g.copy()
    g2.loc[6, "h_qb_epa"] = -50.0
    f2 = build_features(g2)
    assert f2.loc[6, "d_qb"] == f.loc[6, "d_qb"] and f2.loc[7, "d_qb"] != f.loc[7, "d_qb"]


def test_injury_features_are_home_minus_away_and_zero_without_a_report():
    g = _games(6)
    g["h_inj_skill"], g["a_inj_skill"] = 1.5, 0.5
    g["h_inj_ol"], g["a_inj_ol"] = 0.0, 0.25
    g["h_inj_def"], g["a_inj_def"] = None, 1.0  # no report row for the home side
    f = build_features(g)
    assert (f["d_inj_skill"] == 1.0).all() and (f["d_inj_ol"] == -0.25).all()
    assert (f["d_inj_def"] == -1.0).all()
    plain = build_features(_games(6))  # frames without injury columns (older databases)
    assert (plain[["d_inj_skill", "d_inj_ol", "d_inj_def"]] == 0).all().all()
