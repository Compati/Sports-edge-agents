import pandas as pd
import pytest

from data.db import connect, init_schema
from data.injury_load import build_load
from data.injury_load import load as load_table


def _games():
    return pd.DataFrame([
        dict(game_id="2024_03_DEN_LV", season=2024, week=3, home_team="LV", away_team="DEN"),
        dict(game_id="2024_04_LV_KC", season=2024, week=4, home_team="KC", away_team="LV"),
    ])


def _snaps():
    rows = []
    for week, pct in ((1, 1.0), (2, 0.8), (3, 0.0)):  # week 3: he did not play (hurt)
        rows.append(dict(season=2024, week=week, pfr_player_id="StarWr00", player="Star Receiver",
                         team="LV", offense_pct=pct, defense_pct=0.0))
        rows.append(dict(season=2024, week=week, pfr_player_id="BackWr00", player="Back Up", team="LV",
                         offense_pct=0.1, defense_pct=0.0))
        rows.append(dict(season=2024, week=week, pfr_player_id="LtOl00", player="Left Tackle", team="DEN",
                         offense_pct=1.0, defense_pct=0.0))
    return pd.DataFrame(rows)


def _ids():
    return pd.DataFrame([dict(gsis_id="00-STAR", pfr_id="StarWr00"), dict(gsis_id="00-BACK", pfr_id="BackWr00")])


def _inj():
    def row(week, team, name, gsis, pos, status):
        return dict(season=2024, week=week, team=team, full_name=name, gsis_id=gsis, position=pos,
                    report_status=status)

    return pd.DataFrame([
        row(3, "LV", "Star Receiver", "00-STAR", "WR", "Out"),
        row(3, "LV", "Back Up", "00-BACK", "WR", "Out"),
        row(3, "LV", "Their QB", "00-QB", "QB", "Out"),  # QBs are left to d_qb
        row(3, "DEN", "Left Tackle", None, "T", "Questionable"),  # found by name + team, not id
        row(3, "DEN", "Rookie Nobody", None, "CB", "Out"),  # no snap history: counts 0
        row(4, "LV", "Star Receiver", "00-STAR", "WR", "Doubtful"),
    ])


def test_load_weights_players_by_recent_snap_share_and_status():
    out = build_load(_inj(), _snaps(), _ids(), _games()).set_index(["game_id", "team"])
    lv = out.loc[("2024_03_DEN_LV", "LV")]
    assert lv.skill_load == pytest.approx(1.0 * 0.9 + 1.0 * 0.1)  # star (mean of 1.0, 0.8) + backup
    assert lv.def_load == 0 and lv.ol_load == 0 and lv.n_out == 2  # the Out QB is excluded from loads and counts
    den = out.loc[("2024_03_DEN_LV", "DEN")]
    assert den.ol_load == pytest.approx(0.25 * 1.0)  # Questionable, matched by name
    assert den.def_load == 0  # unseen rookie: nothing invented


def test_importance_only_uses_games_before_the_report_week():
    out = build_load(_inj(), _snaps(), _ids(), _games()).set_index(["game_id", "team"])
    # Week 4 report: the star's week-3 snap share was 0 (he was hurt), so his recent average drops.
    wk4 = out.loc[("2024_04_LV_KC", "LV")]
    assert wk4.skill_load == pytest.approx(0.75 * (1.0 + 0.8 + 0.0) / 3)
    # Changing the snaps of the report week itself must change nothing for that week.
    later = _snaps()
    later.loc[later.week == 3, "offense_pct"] = 0.5
    again = build_load(_inj(), later, _ids(), _games()).set_index(["game_id", "team"])
    assert again.loc[("2024_03_DEN_LV", "LV")].skill_load == out.loc[("2024_03_DEN_LV", "LV")].skill_load


def test_every_game_side_gets_a_row_and_load_is_idempotent():
    table = build_load(_inj(), _snaps(), _ids(), _games())
    assert len(table) == 4 and table.loc[table.team == "KC", "skill_load"].iloc[0] == 0
    conn = connect(":memory:")
    init_schema(conn)
    for g in _games().itertuples():
        conn.execute("INSERT INTO games (game_id, season, week, home_team, away_team) VALUES (?,?,?,?,?)",
                     [g.game_id, g.season, g.week, g.home_team, g.away_team])
    assert load_table(conn, table) == 4 and load_table(conn, table) == 4
    assert conn.execute("SELECT count(*) FROM game_injuries").fetchone()[0] == 4
