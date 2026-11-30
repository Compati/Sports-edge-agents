from datetime import datetime

import pandas as pd

from contracts.tools import OddsQuote
from data.db import connect, init_schema
from data.nflverse import build_game_qbs, build_odds, build_qb_logs, build_team_stats, canon, load

NOW = datetime(2024, 1, 1)


def _sched():
    base = dict(season=2023, game_type="REG", week=1, gameday="2023-09-07", gametime="20:20",
                away_rest=7, home_rest=7, away_moneyline=164.0, home_moneyline=-198.0,
                spread_line=4.0, away_spread_odds=-110.0, home_spread_odds=-110.0,
                total_line=53.0, under_odds=-110.0, over_odds=-110.0,
                away_qb_id="q_det", home_qb_id="q_kc", away_qb_name="Jared Goff",
                home_qb_name="Patrick Mahomes")
    final = dict(base, game_id="2023_01_DET_KC", away_team="DET", home_team="KC",
                 away_score=21.0, home_score=20.0)
    future = dict(base, game_id="2023_02_OAK_KC", away_team="OAK", home_team="KC",
                  away_score=None, home_score=None, gameday="2023-09-14")
    return pd.DataFrame([final, future])


def _pbp():
    rows = []
    for team, opp, epa in (("KC", "DET", 0.1), ("DET", "KC", -0.3)):
        rows += [dict(game_id="2023_01_DET_KC", posteam=team, defteam=opp, epa=epa, play_type=t,
                      yards_gained=10.0, interception=0.0, fumble_lost=1.0 if team == "KC" else 0.0)
                 for t in ("pass", "run")]
    return pd.DataFrame(rows)


def test_odds_signs_and_closing_flag():
    odds = {(r[3], r[4]): r for r in build_odds(_sched(), NOW) if r[1] == "2023_01_DET_KC"}
    assert odds[("spread", "home")][5] == -4.0 and odds[("spread", "away")][5] == 4.0  # KC favored
    assert odds[("total", "over")][5] == 53.0 and odds[("moneyline", "home")][6] == -198
    assert odds[("moneyline", "home")][8] is True
    future = [r for r in build_odds(_sched(), NOW) if r[1] == "2023_02_OAK_KC"]
    assert future and not any(r[8] for r in future) and future[0][7] == NOW


def test_odds_rows_fit_contract():
    for r in build_odds(_sched(), NOW):
        OddsQuote(game_id=r[1], book=r[2], market=r[3], side=r[4], line=r[5], price_american=r[6],
                  captured_at=r[7], is_closing=r[8], source=r[9], is_synthetic=r[10])


def test_team_stats_epa_defense_is_opponents_offense():
    ts = build_team_stats(_sched(), _pbp()).set_index(["game_id", "team"])
    kc = ts.loc[("2023_01_DET_KC", "KC")]
    assert kc.off_epa_per_play == 0.1 and kc.def_epa_per_play == -0.3
    assert kc.total_yards == 20 and kc.turnovers == 2
    assert ("2023_02_OAK_KC", "LV") in ts.index  # OAK canonicalised to LV


def test_qb_logs_map_to_game_id_even_when_source_has_its_own():
    weekly = pd.DataFrame([dict(player_id="p1", player_display_name="Pat", position="QB",
                                season=2023, week=1, recent_team="KC", attempts=39, game_id="x")])
    logs = build_qb_logs(weekly, _sched())
    assert logs.iloc[0].game_id == "2023_01_DET_KC" and logs.iloc[0].team == "KC"


def test_load_is_idempotent_and_spares_synthetic_rows():
    conn = connect(":memory:")
    init_schema(conn)
    conn.execute("INSERT INTO games (game_id, season, week, home_team, away_team, is_synthetic)"
                 " VALUES ('SYN', 2023, 1, 'A', 'B', TRUE)")
    for _ in range(2):
        counts = load(conn, _sched(), _pbp(), None, NOW)
    assert counts["games"] == 2
    assert conn.execute("SELECT count(*) FROM games").fetchone()[0] == 3
    assert conn.execute("SELECT count(*) FROM odds").fetchone()[0] == counts["odds"]
    assert conn.execute("SELECT canonical_id FROM name_map WHERE source_name = 'OAK'"
                        ).fetchone()[0] == "LV"
    assert canon("KC") == "KC"


def test_game_qbs_one_row_per_team_with_canonical_team():
    q = build_game_qbs(_sched()).set_index(["game_id", "team"])
    assert q.loc[("2023_01_DET_KC", "KC")].player_id == "q_kc" and q.loc[("2023_01_DET_KC", "KC")].is_home
    assert ("2023_02_OAK_KC", "LV") in q.index and len(q) == 4


def test_kickoff_is_converted_from_eastern_to_utc():
    from data.nflverse import kickoff_utc

    assert kickoff_utc("2023-09-07", "20:20") == pd.Timestamp("2023-09-08 00:20")  # EDT, UTC-4
    assert kickoff_utc("2023-12-10", "13:00") == pd.Timestamp("2023-12-10 18:00")  # EST, UTC-5
    assert kickoff_utc("2023-12-10", float("nan")) == pd.Timestamp("2023-12-10 18:00")


def test_schedules_come_from_the_nflverse_release_and_fall_back_to_the_library(monkeypatch):
    """28 Nov 2026: habitatring.com (nfl_data_py's source) began answering 404, so every refresh had no games."""
    import pandas as pd

    from data import nflverse

    frame = pd.DataFrame({"season": [2025, 2026, 2026], "week": [1, 1, 2], "game_id": ["a", "b", "c"]})
    seen = {}

    def fake_read(url):
        seen["url"] = url
        return frame

    monkeypatch.setattr(nflverse.pd, "read_csv", fake_read)
    assert nflverse._schedules([2026])["game_id"].tolist() == ["b", "c"]
    assert seen["url"].endswith("/schedules/games.csv")

    import nfl_data_py

    def broken(url):
        raise OSError("404")

    monkeypatch.setattr(nflverse.pd, "read_csv", broken)
    monkeypatch.setattr(nfl_data_py, "import_schedules", lambda years: frame[frame["season"].isin(years)])
    assert nflverse._schedules([2025])["game_id"].tolist() == ["a"]
