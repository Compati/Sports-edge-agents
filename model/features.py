"""Point-in-time features for the home-win model.

Games are processed in kickoff order. A game's features are computed from state built only from
games that kicked off earlier; the game's own result (and its box score) is added to the state
afterwards. `tests/test_features.py` checks this by rewriting a game and its future.

Per team the state is an exponentially weighted average (ALPHA per game) of offensive EPA per play,
EPA per play allowed, and point margin, plus an Elo rating. Between seasons the averages shrink
toward zero. Everything is a home-minus-away difference, so the target is home-team win.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field

import duckdb
import pandas as pd

from model.elo import Elo

ALPHA = 0.15  # weight of the newest game in the moving averages
SEASON_SHRINK = 0.5  # fraction of each average kept across the off-season
REST_CAP = 14
FEATURES = ["elo_logit", "d_off_epa", "d_def_epa", "d_margin", "d_rest", "playoff"]


@dataclass
class TeamState:
    off_epa: float = 0.0
    def_epa: float = 0.0  # EPA per play allowed (higher = worse defence)
    margin: float = 0.0
    games: int = 0

    def update(self, off_epa, def_epa, margin) -> None:
        w = 1.0 if self.games == 0 else ALPHA  # first game seeds the average
        if off_epa is not None and not math.isnan(off_epa):
            self.off_epa += w * (off_epa - self.off_epa)
        if def_epa is not None and not math.isnan(def_epa):
            self.def_epa += w * (def_epa - self.def_epa)
        self.margin += w * (margin - self.margin)
        self.games += 1

    def shrink(self) -> None:
        self.off_epa *= SEASON_SHRINK
        self.def_epa *= SEASON_SHRINK
        self.margin *= SEASON_SHRINK


@dataclass
class State:
    teams: dict[str, TeamState] = field(default_factory=dict)
    elo: Elo = field(default_factory=Elo)
    season: int | None = None

    def team(self, t: str) -> TeamState:
        return self.teams.setdefault(t, TeamState())

    def new_season(self, season: int) -> None:
        if self.season is not None and season != self.season:
            for ts in self.teams.values():
                ts.shrink()
        self.season = season
        self.elo.new_season(season)


def _rest(x) -> float:
    return 7.0 if x is None or pd.isna(x) else float(min(x, REST_CAP))


def load_games(conn: duckdb.DuckDBPyConnection) -> pd.DataFrame:
    """All games (finished and upcoming) with each side's box score, in kickoff order."""
    return conn.execute(
        """
        SELECT g.game_id, g.season, g.week, g.game_type, g.kickoff, g.status,
               g.home_team, g.away_team, g.home_score, g.away_score,
               h.off_epa_per_play AS h_off, h.def_epa_per_play AS h_def, h.rest_days AS h_rest,
               a.off_epa_per_play AS a_off, a.def_epa_per_play AS a_def, a.rest_days AS a_rest
        FROM games g
        LEFT JOIN team_stats h ON h.game_id = g.game_id AND h.is_home
        LEFT JOIN team_stats a ON a.game_id = g.game_id AND NOT a.is_home
        ORDER BY g.kickoff, g.game_id
        """
    ).df()


def build_features(games: pd.DataFrame) -> pd.DataFrame:
    """One row per game: FEATURES + game_id, season, status, and `y` (1 home win, 0 loss, NaN tie/unplayed)."""
    state, rows = State(), []
    for g in games.itertuples():
        state.new_season(g.season)
        home, away = state.team(g.home_team), state.team(g.away_team)
        p = state.elo.home_win_prob(g.home_team, g.away_team)
        rows.append({
            "game_id": g.game_id, "season": g.season, "status": g.status,
            "elo_logit": math.log(p / (1 - p)),
            "d_off_epa": home.off_epa - away.off_epa,
            "d_def_epa": home.def_epa - away.def_epa,
            "d_margin": home.margin - away.margin,
            "d_rest": _rest(g.h_rest) - _rest(g.a_rest),
            "playoff": float(g.game_type != "REG"),
            "y": (float(g.home_score > g.away_score) if g.status == "final"
                  and g.home_score != g.away_score else float("nan")),
        })
        if g.status == "final":  # state is updated only after the row above is frozen
            margin = g.home_score - g.away_score
            home.update(_nan(g.h_off), _nan(g.h_def), margin)
            away.update(_nan(g.a_off), _nan(g.a_def), -margin)
            state.elo.update(g.home_team, g.away_team, g.home_score, g.away_score)
    return pd.DataFrame(rows)


def _nan(x):
    return None if pd.isna(x) else float(x)
