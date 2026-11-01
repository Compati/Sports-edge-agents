"""Logistic regression home-win model (`logreg_v2`), evaluated walk-forward by season.

For each test season S the model is fit on the features of every finished game in earlier seasons
and predicts season S. The features themselves are point-in-time (see model/features.py).
"""
from __future__ import annotations

from datetime import datetime

import duckdb
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from model.features import FEATURES_V2, FEATURES_V3, build_features, load_games

# version -> (feature columns, feature_version). The first entry is the default model.
FEATURE_SETS = {
    "logreg_v3": (FEATURES_V3, "feat_v3"),  # v2 + injury burden by position group
    "logreg_v2": (FEATURES_V2, "feat_v2"),  # Elo, EPA, margin, rest, starting QB
}
MODEL_VERSION = next(iter(FEATURE_SETS))
FEATURES = FEATURE_SETS[MODEL_VERSION][0]
FEATURE_VERSION = FEATURE_SETS[MODEL_VERSION][1]
C = 0.3  # inverse regularisation; small samples, so keep the model tame
FIRST_TEST_SEASON = 2020  # needs at least two seasons of training data
PROB_FLOOR = 0.02
MIN_TRAIN_GAMES = 200  # about one season


def _fit(train, features=None):
    features = features or FEATURES
    model = make_pipeline(StandardScaler(), LogisticRegression(C=C, max_iter=1000))
    return model.fit(train[features], train["y"])


def walk_forward(
    conn: duckdb.DuckDBPyConnection, first_test: int = FIRST_TEST_SEASON, features: list[str] | None = None
) -> dict[str, float]:
    """Pre-game home-win probability for every finished game from `first_test` on."""
    feats = build_features(load_games(conn))
    out: dict[str, float] = {}
    for season in sorted(feats.loc[feats.season >= first_test, "season"].unique()):
        train = feats[(feats.season < season) & feats.y.notna()]
        test = feats[(feats.season == season) & (feats.status == "final")]
        if test.empty or train.empty:
            continue
        cols = features or FEATURES
        p = _fit(train, cols).predict_proba(test[cols])[:, 1]
        out.update(zip(test.game_id, np.clip(p, PROB_FLOOR, 1 - PROB_FLOOR), strict=True))
    return out


def coefficients(conn: duckdb.DuckDBPyConnection, through_season: int) -> dict[str, float]:
    """Standardised coefficients of a model fit on seasons <= through_season (for inspection)."""
    feats = build_features(load_games(conn))
    train = feats[(feats.season <= through_season) & feats.y.notna()]
    clf = _fit(train)[-1]
    return dict(zip(FEATURES, clf.coef_[0].round(3), strict=True))


def predict_game(
    conn: duckdb.DuckDBPyConnection, game_id: str, as_of: datetime | None = None,
    features: list[str] | None = None,
) -> float:
    """Home-win probability for one game, point-in-time.

    Uses only games that kicked off before the game (and before `as_of`) for the features, and a
    model fit on finished games from earlier seasons only, i.e. the same setup as `walk_forward`.
    The game's own result is never read.
    """
    games = load_games(conn)
    row = games[games.game_id == game_id]
    if row.empty:
        raise ValueError(f"Unknown game_id '{game_id}'")
    cutoff = min([t for t in (as_of, row.iloc[0].kickoff) if t is not None])
    seen = games[(games.kickoff < cutoff) | (games.game_id == game_id)]
    feats = build_features(seen)
    season = int(row.iloc[0].season)
    train = feats[(feats.season < season) & feats.y.notna()]
    if len(train) < MIN_TRAIN_GAMES or train.y.nunique() < 2:
        raise ValueError(
            f"Not enough earlier-season history to fit {MODEL_VERSION} for season {season} "
            f"({len(train)} games); use elo_v1"
        )
    cols = features or FEATURES
    x = feats[feats.game_id == game_id][cols]
    return float(np.clip(_fit(train, cols).predict_proba(x)[0, 1], PROB_FLOOR, 1 - PROB_FLOOR))


def predict_games(
    conn: duckdb.DuckDBPyConnection, game_ids: list[str], features: list[str] | None = None
) -> dict[str, float]:
    """`predict_game` for many games in one feature pass. Games without enough history are omitted."""
    feats = build_features(load_games(conn))
    wanted = feats[feats.game_id.isin(game_ids)]
    out: dict[str, float] = {}
    for season, rows in wanted.groupby("season"):
        train = feats[(feats.season < season) & feats.y.notna()]
        if len(train) < MIN_TRAIN_GAMES or train.y.nunique() < 2:
            continue
        cols = features or FEATURES
        probs = np.clip(_fit(train, cols).predict_proba(rows[cols])[:, 1], PROB_FLOOR, 1 - PROB_FLOOR)
        out.update(zip(rows.game_id, probs, strict=True))
    return out


def metrics(conn: duckdb.DuckDBPyConnection, features: list[str] | None = None) -> dict[str, float]:
    """Walk-forward log loss and Brier over every finished test-season game (ties excluded)."""
    probs = walk_forward(conn, features=features)
    games = conn.execute(
        "SELECT game_id, home_score > away_score FROM games"
        " WHERE status = 'final' AND home_score <> away_score"
    ).fetchall()
    pairs = [(probs[g], float(w)) for g, w in games if g in probs]
    if not pairs:
        return {}
    p, y = np.array(pairs).T
    return {
        "log_loss": float(-np.mean(y * np.log(p) + (1 - y) * np.log(1 - p))),
        "brier": float(np.mean((p - y) ** 2)),
        "n_games": float(len(p)),
    }
