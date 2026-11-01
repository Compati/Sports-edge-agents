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
QB_DECAY = 0.92  # per game that QB plays: older games count a little less
QB_PRIOR_DROPBACKS = 100.0  # shrinkage toward the prior; a new QB starts as an average one
QB_PRIOR_EPA = 0.0  # prior EPA per dropback
FEATURES_V2 = ["elo_logit", "d_off_epa", "d_def_epa", "d_margin", "d_rest", "d_qb", "playoff"]
# Home minus away injury burden (see data/injury_load.py); higher = more of that team is missing.
INJURY_FEATURES = ["d_inj_skill", "d_inj_ol", "d_inj_def"]
FEATURES_V3 = FEATURES_V2 + INJURY_FEATURES
FEATURES = FEATURES_V3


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
class QbState:
    epa: float = 0.0  # decayed sum of passing EPA
    dropbacks: float = 0.0  # decayed sum of attempts + sacks

    def value(self) -> float:
        """EPA per dropback, shrunk toward the prior while the sample is small."""
        return (self.epa + QB_PRIOR_EPA * QB_PRIOR_DROPBACKS) / (self.dropbacks + QB_PRIOR_DROPBACKS)

    def update(self, epa, dropbacks) -> None:
        if epa is None or dropbacks is None or dropbacks <= 0:
            return
        self.epa = QB_DECAY * self.epa + epa
        self.dropbacks = QB_DECAY * self.dropbacks + dropbacks


@dataclass
class State:
    teams: dict[str, TeamState] = field(default_factory=dict)
    qbs: dict[str, QbState] = field(default_factory=dict)
    elo: Elo = field(default_factory=Elo)
    season: int | None = None

    def team(self, t: str) -> TeamState:
        return self.teams.setdefault(t, TeamState())

    def qb(self, player_id) -> QbState:
        """A missing starter (unknown id) is treated as an unseen, average QB."""
        if player_id is None or pd.isna(player_id):
            return QbState()
        return self.qbs.setdefault(player_id, QbState())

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
               a.off_epa_per_play AS a_off, a.def_epa_per_play AS a_def, a.rest_days AS a_rest,
               hq.player_id AS h_qb, aq.player_id AS a_qb,
               hi.skill_load AS h_inj_skill, hi.ol_load AS h_inj_ol, hi.def_load AS h_inj_def,
               ai.skill_load AS a_inj_skill, ai.ol_load AS a_inj_ol, ai.def_load AS a_inj_def,
               try_cast(json_extract_string(hl.stats, '$.passing_epa') AS DOUBLE) AS h_qb_epa,
               try_cast(json_extract_string(hl.stats, '$.attempts') AS DOUBLE)
                 + coalesce(try_cast(json_extract_string(hl.stats, '$.sacks') AS DOUBLE), 0) AS h_qb_db,
               try_cast(json_extract_string(al.stats, '$.passing_epa') AS DOUBLE) AS a_qb_epa,
               try_cast(json_extract_string(al.stats, '$.attempts') AS DOUBLE)
                 + coalesce(try_cast(json_extract_string(al.stats, '$.sacks') AS DOUBLE), 0) AS a_qb_db
        FROM games g
        LEFT JOIN team_stats h ON h.game_id = g.game_id AND h.is_home
        LEFT JOIN team_stats a ON a.game_id = g.game_id AND NOT a.is_home
        LEFT JOIN game_injuries hi ON hi.game_id = g.game_id AND hi.team = g.home_team
        LEFT JOIN game_injuries ai ON ai.game_id = g.game_id AND ai.team = g.away_team
        LEFT JOIN game_qbs hq ON hq.game_id = g.game_id AND hq.is_home
        LEFT JOIN game_qbs aq ON aq.game_id = g.game_id AND NOT aq.is_home
        LEFT JOIN player_logs hl ON hl.game_id = g.game_id AND hl.player_id = hq.player_id
        LEFT JOIN player_logs al ON al.game_id = g.game_id AND al.player_id = aq.player_id
        ORDER BY g.kickoff, g.game_id
        """
    ).df()


def build_features(games: pd.DataFrame) -> pd.DataFrame:
    """One row per game: FEATURES + game_id, season, status, and `y` (1 home win, 0 loss, NaN tie/unplayed)."""
    state, rows = State(), []
    for g in games.itertuples():
        state.new_season(g.season)
        home, away = state.team(g.home_team), state.team(g.away_team)
        h_qb, a_qb = state.qb(_get(g, "h_qb")), state.qb(_get(g, "a_qb"))
        p = state.elo.home_win_prob(g.home_team, g.away_team)
        rows.append({
            "game_id": g.game_id, "season": g.season, "status": g.status,
            "elo_logit": math.log(p / (1 - p)),
            "d_off_epa": home.off_epa - away.off_epa,
            "d_def_epa": home.def_epa - away.def_epa,
            "d_margin": home.margin - away.margin,
            "d_rest": _rest(g.h_rest) - _rest(g.a_rest),
            "d_qb": h_qb.value() - a_qb.value(),
            "d_inj_skill": _z(_get(g, "h_inj_skill")) - _z(_get(g, "a_inj_skill")),
            "d_inj_ol": _z(_get(g, "h_inj_ol")) - _z(_get(g, "a_inj_ol")),
            "d_inj_def": _z(_get(g, "h_inj_def")) - _z(_get(g, "a_inj_def")),
            "playoff": float(g.game_type != "REG"),
            "y": (float(g.home_score > g.away_score) if g.status == "final"
                  and g.home_score != g.away_score else float("nan")),
        })
        if g.status == "final":  # state is updated only after the row above is frozen
            margin = g.home_score - g.away_score
            home.update(_nan(g.h_off), _nan(g.h_def), margin)
            away.update(_nan(g.a_off), _nan(g.a_def), -margin)
            for qb_id, qb, tag in ((_get(g, "h_qb"), h_qb, "h"), (_get(g, "a_qb"), a_qb, "a")):
                if qb_id is not None and not pd.isna(qb_id):
                    qb.update(_nan(_get(g, f"{tag}_qb_epa")), _nan(_get(g, f"{tag}_qb_db")))
            state.elo.update(g.home_team, g.away_team, g.home_score, g.away_score)
    return pd.DataFrame(rows)


def _nan(x):
    return None if x is None or pd.isna(x) else float(x)


def _z(x) -> float:
    """Injury load, 0 when there is no report row (older databases, synthetic data)."""
    return 0.0 if x is None or pd.isna(x) else float(x)


def _get(row, name):
    """Column value, or None when the frame has no such column (older tests / databases)."""
    return getattr(row, name, None)
