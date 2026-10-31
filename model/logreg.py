"""Logistic regression home-win model (`logreg_v1`), evaluated walk-forward by season.

For each test season S the model is fit on the features of every finished game in earlier seasons
and predicts season S. The features themselves are point-in-time (see model/features.py).
"""
from __future__ import annotations

import duckdb
import numpy as np
from sklearn.linear_model import LogisticRegression
from sklearn.pipeline import make_pipeline
from sklearn.preprocessing import StandardScaler

from model.features import FEATURES, build_features, load_games

MODEL_VERSION = "logreg_v1"
C = 0.3  # inverse regularisation; small samples, so keep the model tame
FIRST_TEST_SEASON = 2020  # needs at least two seasons of training data
PROB_FLOOR = 0.02


def _fit(train):
    model = make_pipeline(StandardScaler(), LogisticRegression(C=C, max_iter=1000))
    return model.fit(train[FEATURES], train["y"])


def walk_forward(conn: duckdb.DuckDBPyConnection, first_test: int = FIRST_TEST_SEASON) -> dict[str, float]:
    """Pre-game home-win probability for every finished game from `first_test` on."""
    feats = build_features(load_games(conn))
    out: dict[str, float] = {}
    for season in sorted(feats.loc[feats.season >= first_test, "season"].unique()):
        train = feats[(feats.season < season) & feats.y.notna()]
        test = feats[(feats.season == season) & (feats.status == "final")]
        if test.empty or train.empty:
            continue
        p = _fit(train).predict_proba(test[FEATURES])[:, 1]
        out.update(zip(test.game_id, np.clip(p, PROB_FLOOR, 1 - PROB_FLOOR), strict=True))
    return out


def coefficients(conn: duckdb.DuckDBPyConnection, through_season: int) -> dict[str, float]:
    """Standardised coefficients of a model fit on seasons <= through_season (for inspection)."""
    feats = build_features(load_games(conn))
    train = feats[(feats.season <= through_season) & feats.y.notna()]
    clf = _fit(train)[-1]
    return dict(zip(FEATURES, clf.coef_[0].round(3), strict=True))
