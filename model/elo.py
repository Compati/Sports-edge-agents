"""Baseline Elo ratings (538-style). The Evaluation owner will extend this and add logistic regression.

Point-in-time by construction: a game's prediction uses only games that kicked off earlier.
"""
from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

import duckdb

MODEL_VERSION = "elo_v1"
START = 1500.0
K = 20.0
HOME_ADV = 48.0  # Elo points
SEASON_REVERT = 1 / 3  # fraction pulled back to the mean between seasons
ELO_PER_POINT = 25.0  # ~25 Elo points per point of margin
PROB_FLOOR = 0.01


@dataclass
class Elo:
    ratings: dict[str, float] = field(default_factory=dict)
    season: int | None = None

    def rating(self, team: str) -> float:
        return self.ratings.get(team, START)

    def new_season(self, season: int) -> None:
        if self.season is not None and season != self.season:
            for t, r in self.ratings.items():
                self.ratings[t] = r + SEASON_REVERT * (START - r)
        self.season = season

    def home_win_prob(self, home: str, away: str) -> float:
        diff = self.rating(home) + HOME_ADV - self.rating(away)
        p = 1 / (1 + 10 ** (-diff / 400))
        return min(max(p, PROB_FLOOR), 1 - PROB_FLOOR)

    def pred_margin(self, home: str, away: str) -> float:
        return (self.rating(home) + HOME_ADV - self.rating(away)) / ELO_PER_POINT

    def update(self, home: str, away: str, home_score: int, away_score: int) -> None:
        exp_home = self.home_win_prob(home, away)
        result = 1.0 if home_score > away_score else 0.0 if home_score < away_score else 0.5
        margin = abs(home_score - away_score)
        diff = self.rating(home) + HOME_ADV - self.rating(away)
        winner_diff = diff if result >= 0.5 else -diff
        # Margin-of-victory multiplier, dampened for favorites so rating gaps don't snowball.
        mult = math.log(margin + 1) * 2.2 / (winner_diff * 0.001 + 2.2) if margin else 1.0
        delta = K * mult * (result - exp_home)
        self.ratings[home] = self.rating(home) + delta
        self.ratings[away] = self.rating(away) - delta


def final_games(conn: duckdb.DuckDBPyConnection) -> list[tuple]:
    """(game_id, season, kickoff, home, away, home_score, away_score) for finished games, in order."""
    return conn.execute(
        "SELECT game_id, season, kickoff, home_team, away_team, home_score, away_score "
        "FROM games WHERE status = 'final' AND home_score IS NOT NULL ORDER BY kickoff, game_id"
    ).fetchall()


def walk_forward(conn: duckdb.DuckDBPyConnection) -> dict[str, float]:
    """Pre-game home-win probability for every finished game, using only earlier games."""
    elo, out = Elo(), {}
    for gid, season, _ko, home, away, hs, as_ in final_games(conn):
        elo.new_season(season)
        out[gid] = elo.home_win_prob(home, away)
        elo.update(home, away, hs, as_)
    return out


def ratings_before(conn: duckdb.DuckDBPyConnection, cutoff: datetime, season: int) -> Elo:
    """Ratings built from finished games that kicked off strictly before `cutoff`."""
    elo = Elo()
    for _gid, g_season, ko, home, away, hs, as_ in final_games(conn):
        if ko >= cutoff:
            break
        elo.new_season(g_season)
        elo.update(home, away, hs, as_)
    elo.new_season(season)  # apply the between-season pull if the target game is in a new season
    return elo
