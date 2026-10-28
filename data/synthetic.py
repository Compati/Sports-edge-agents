"""Synthetic NFL-like data that fills the whole schema, so everyone can build before real data lands.

Every row carries is_synthetic=True and must never train a real model.

The world: each team has a latent strength that drifts between seasons. Home margin is
`STRENGTH_PTS * (home - away) + HOME_ADV` plus noise, so a rating model can learn something real.
Books price from the true probability plus noise and a 4.5% margin, so a good model can find
small +EV spots and a bad one cannot: the same shape as the real problem, minus real signal.

Usage:  python -m data.synthetic --db var/sea.duckdb --seed 42
"""
from __future__ import annotations

import argparse
import json
import math
from datetime import date, datetime, time, timedelta

import numpy as np
import pandas as pd

from contracts.types import make_game_id

TEAMS = [
    "ARI", "ATL", "BAL", "BUF", "CAR", "CHI", "CIN", "CLE", "DAL", "DEN", "DET", "GB", "HOU", "IND",
    "JAX", "KC", "LAC", "LAR", "LV", "MIA", "MIN", "NE", "NO", "NYG", "NYJ", "PHI", "PIT", "SEA",
    "SF", "TB", "TEN", "WAS",
]  # fmt: skip
BOOKS = ["synth_book_a", "synth_book_b"]
STRENGTH_PTS = 5.0  # points of margin per unit of latent strength
HOME_ADV = 2.0
MARGIN_SD = 13.5
OVERROUND = 0.045
TABLE_ORDER = [
    "games", "team_stats", "player_logs", "name_map", "odds", "rag_docs",
]  # fmt: skip


def _phi(x: float) -> float:
    return 0.5 * (1 + math.erf(x / math.sqrt(2)))


def prob_to_american(p: float) -> int:
    """Implied probability (vig included) -> American price, never inside (-100, +100)."""
    p = min(max(p, 0.02), 0.98)
    price = -100 * p / (1 - p) if p >= 0.5 else 100 * (1 - p) / p
    price = round(price)
    if -100 < price < 100:
        price = -100 if price < 0 or p >= 0.5 else 100
    return price


def _first_thursday(season: int) -> date:
    d = date(season, 9, 5)
    while d.weekday() != 3:
        d += timedelta(days=1)
    return d


def _kickoff(season: int, week: int, slot: int, n: int) -> datetime:
    """Slot 0 = Thursday night, slot n-1 = Monday night, the rest Sunday (alternating windows)."""
    thursday = _first_thursday(season) + timedelta(days=7 * (week - 1))
    if slot == 0:
        return datetime.combine(thursday, time(20, 15))
    if slot == n - 1:
        return datetime.combine(thursday + timedelta(days=4), time(20, 15))
    return datetime.combine(thursday + timedelta(days=3), time(13, 0) if slot % 2 else time(16, 25))


def generate(
    seed: int = 42,
    seasons: tuple[int, ...] = (2021, 2022, 2023),
    weeks: int = 18,
    upcoming_last_week: bool = True,
) -> dict[str, pd.DataFrame]:
    """Build all synthetic tables. With upcoming_last_week the final week of the final season is a
    future slate: no scores, no closing odds. Same seed -> identical output."""
    rng = np.random.default_rng(seed)
    n_teams = len(TEAMS)
    strength = rng.normal(0, 1, n_teams)

    games, team_stats, player_logs, odds, docs = [], [], [], [], []
    odds_n = 0

    for season in seasons:
        strength = 0.7 * strength + rng.normal(0, 0.7, n_teams)
        last_played: dict[str, datetime] = {}
        for week in range(1, weeks + 1):
            upcoming = upcoming_last_week and season == seasons[-1] and week == weeks
            order = rng.permutation(n_teams)
            pairs = [(order[i], order[i + 1]) for i in range(0, n_teams, 2)]  # (home, away)
            for slot, (hi, ai) in enumerate(pairs):
                home, away = TEAMS[hi], TEAMS[ai]
                gid = make_game_id(season, week, away, home)
                kickoff = _kickoff(season, week, slot, len(pairs))
                mu = STRENGTH_PTS * (strength[hi] - strength[ai]) + HOME_ADV
                total_exp = 45 + rng.normal(0, 3)

                hs = as_ = None
                if not upcoming:
                    margin = mu + rng.normal(0, MARGIN_SD)
                    total = max(total_exp + rng.normal(0, 10), 10)
                    hs = max(round((total + margin) / 2), 0)
                    as_ = max(round((total - margin) / 2), 0)

                games.append(dict(
                    game_id=gid, season=season, week=week, game_type="REG", kickoff=kickoff,
                    home_team=home, away_team=away, home_score=hs, away_score=as_,
                    status="scheduled" if upcoming else "final", is_synthetic=True,
                ))  # fmt: skip

                for team, is_home, pf, pa in (
                    (home, True, hs, as_), (away, False, as_, hs),
                ):  # fmt: skip
                    prev = last_played.get(team)
                    rest = (kickoff.date() - prev.date()).days if prev else None
                    last_played[team] = kickoff
                    if upcoming:
                        team_stats.append(dict(
                            game_id=gid, team=team, is_home=is_home, points_for=None,
                            points_against=None, total_yards=None, turnovers=None,
                            off_epa_per_play=None, def_epa_per_play=None, rest_days=rest,
                            is_synthetic=True,
                        ))  # fmt: skip
                        continue
                    team_stats.append(dict(
                        game_id=gid, team=team, is_home=is_home, points_for=pf, points_against=pa,
                        total_yards=int(max(320 + 6 * (pf - 23) + rng.normal(0, 40), 100)),
                        turnovers=int(rng.poisson(1.2)),
                        off_epa_per_play=round(0.01 * (pf - 22) + rng.normal(0, 0.05), 4),
                        def_epa_per_play=round(0.01 * (pa - 22) + rng.normal(0, 0.05), 4),
                        rest_days=rest, is_synthetic=True,
                    ))  # fmt: skip
                    player_logs.append(dict(
                        game_id=gid, player_id=f"SYN_QB_{team}", player_name=f"{team} Quarterback",
                        team=team, position="QB", is_synthetic=True,
                        stats=json.dumps({
                            "pass_yds": float(max(int(250 + 4 * (pf - 22) + rng.normal(0, 45)), 40)),
                            "pass_td": float(max(round(pf / 8 + rng.normal(0, 0.8)), 0)),
                        }),
                    ))  # fmt: skip

                # Odds: open (5 days out) and close (1h out). Upcoming slate has no closing line.
                for snap, offset, noise_sd in (("open", timedelta(days=5), 0.02),
                                               ("close", timedelta(hours=1), 0.01)):  # fmt: skip
                    is_closing = snap == "close" and not upcoming
                    captured = kickoff - (offset if not (upcoming and snap == "close")
                                          else timedelta(days=1))  # fmt: skip
                    p_mkt = _phi(mu / MARGIN_SD) + rng.normal(0, noise_sd)
                    spread_home = -round(2 * (mu + rng.normal(0, 0.5 if snap == "close" else 1.2))) / 2
                    total_line = round(2 * (total_exp + rng.normal(0, 0.8))) / 2
                    for book in BOOKS:
                        pb = float(np.clip(p_mkt + rng.normal(0, 0.005), 0.03, 0.97))
                        quotes = [
                            ("moneyline", "home", None, prob_to_american(pb * (1 + OVERROUND))),
                            ("moneyline", "away", None, prob_to_american((1 - pb) * (1 + OVERROUND))),
                            ("spread", "home", spread_home, int(rng.choice([-112, -110, -108]))),
                            ("spread", "away", -spread_home, int(rng.choice([-112, -110, -108]))),
                            ("total", "over", total_line, int(rng.choice([-112, -110, -108]))),
                            ("total", "under", total_line, int(rng.choice([-112, -110, -108]))),
                        ]  # fmt: skip
                        for market, side, line, price in quotes:
                            odds_n += 1
                            odds.append(dict(
                                odds_id=f"syn_{odds_n:07d}", game_id=gid, book=book, market=market,
                                side=side, line=line, price_american=price, captured_at=captured,
                                is_closing=is_closing, source="synthetic", is_synthetic=True,
                            ))  # fmt: skip

                # Text for RAG: every upcoming game, ~20% of past games.
                if upcoming or rng.random() < 0.2:
                    team = home if rng.random() < 0.5 else away
                    kind, body = rng.choice([
                        ("injury", f"[SYNTHETIC] {team} starting QB listed questionable with an ankle sprain."),
                        ("injury", f"[SYNTHETIC] {team} will be without their top pass rusher (hamstring)."),
                        ("news", f"[SYNTHETIC] {team} expected to lean on the run game in cold weather."),
                    ])  # fmt: skip
                    docs.append(dict(
                        doc_id=f"syn_doc_{len(docs) + 1:06d}", kind=str(kind), team=team,
                        game_id=gid, published_at=kickoff - timedelta(days=2),
                        title=f"{team} update", body=str(body), source_url=None, is_synthetic=True,
                    ))  # fmt: skip

    name_map = [
        dict(source="synthetic_odds", entity_type="team", source_name=f"Synthetic {t}", canonical_id=t)
        for t in TEAMS
    ]  # fmt: skip
    return {
        "games": pd.DataFrame(games),
        "team_stats": pd.DataFrame(team_stats),
        "player_logs": pd.DataFrame(player_logs),
        "name_map": pd.DataFrame(name_map),
        "odds": pd.DataFrame(odds),
        "rag_docs": pd.DataFrame(docs),
    }


def clear_synthetic(conn) -> None:
    """Delete previously loaded synthetic rows (name_map has no flag; only our source is removed)."""
    for table in reversed(TABLE_ORDER):
        if table == "name_map":
            conn.execute("DELETE FROM name_map WHERE source = 'synthetic_odds'")
        else:
            conn.execute(f"DELETE FROM {table} WHERE is_synthetic")


def load(conn, tables: dict[str, pd.DataFrame], replace: bool = True) -> dict[str, int]:
    """Insert generated tables. Returns row counts. Schema must already exist (data.db.init_schema)."""
    if replace:
        clear_synthetic(conn)
    counts = {}
    for name in TABLE_ORDER:
        df = tables[name]
        if df.empty:  # e.g. no player logs when only an upcoming slate exists
            counts[name] = 0
            continue
        cols = ", ".join(df.columns)
        conn.register("_df", df)
        conn.execute(f"INSERT INTO {name} ({cols}) SELECT {cols} FROM _df")
        conn.unregister("_df")
        counts[name] = len(df)
    return counts


def main() -> None:
    from data.db import connect, init_schema

    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--db", default=None, help="DuckDB path (default $DB_PATH or var/sea.duckdb)")
    ap.add_argument("--seed", type=int, default=42)
    args = ap.parse_args()
    conn = connect(args.db)
    init_schema(conn)
    for name, n in load(conn, generate(seed=args.seed)).items():
        print(f"{name:12s} {n:>7,d} rows")
    conn.close()


if __name__ == "__main__":
    main()
