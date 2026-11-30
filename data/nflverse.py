"""Real NFL data from nflverse (via nfl_data_py) into the contract tables.

Builds games, team_stats (box score + EPA from play-by-play), QB player_logs, closing odds and the
team name_map. All rows are `is_synthetic = FALSE`. A rerun replaces nflverse rows for the seasons
it loads, in one transaction, and never touches synthetic rows, odds from other sources, or the
decision log.

Odds caveat: nflverse carries one consensus line per game (closing for finished games), so there is
no line history and no per-book prices. Rows get book 'nflverse' and `is_closing` only once the game
is final; for upcoming games the line is a current snapshot.

Run:  python -m data.nflverse --db var/nfl.duckdb --start 2018 --end 2025
"""
from __future__ import annotations

import argparse
import json
from datetime import UTC, datetime

import pandas as pd

from data.db import connect, init_schema

SOURCE = "nflverse"
BOOK = "nflverse"
# Franchises that moved: canonical id is the current abbreviation (game_ids keep the old one).
TEAM_ALIASES = {"OAK": "LV", "SD": "LAC", "STL": "LA", "LAR": "LA"}
PBP_COLUMNS = ["game_id", "posteam", "defteam", "epa", "play_type", "yards_gained",
               "interception", "fumble_lost"]
QB_STATS = ["completions", "attempts", "passing_yards", "passing_tds", "interceptions", "sacks",
            "passing_epa", "carries", "rushing_yards", "rushing_tds"]


def kickoff_utc(gameday, gametime):
    """nflverse lists kickoff in US Eastern; the database stores naive UTC. Accepts Series or scalars."""
    if isinstance(gameday, pd.Series):
        local = pd.to_datetime(gameday + " " + gametime.fillna("13:00"), errors="coerce")
        return (local.dt.tz_localize("America/New_York", ambiguous=True, nonexistent="shift_forward")
                .dt.tz_convert("UTC").dt.tz_localize(None))
    local = pd.to_datetime(f"{gameday} {gametime if isinstance(gametime, str) else '13:00'}")
    return (local.tz_localize("America/New_York", ambiguous=True, nonexistent="shift_forward")
            .tz_convert("UTC").tz_localize(None))


def canon(team: str) -> str:
    return TEAM_ALIASES.get(team, team)


def _int(x) -> int | None:
    return None if pd.isna(x) else int(x)


def _price(x) -> int | None:
    """A valid American price or None (nflverse has blanks and the odd zero)."""
    if pd.isna(x):
        return None
    p = int(x)
    return p if p <= -100 or p >= 100 else None


def build_games(sched: pd.DataFrame) -> pd.DataFrame:
    s = sched.copy()
    final = s["home_score"].notna() & s["away_score"].notna()
    kick = kickoff_utc(s["gameday"], s["gametime"])
    return pd.DataFrame({
        "game_id": s["game_id"], "season": s["season"], "week": s["week"],
        "game_type": s["game_type"], "kickoff": kick,
        "home_team": s["home_team"].map(canon), "away_team": s["away_team"].map(canon),
        "home_score": s["home_score"].astype("Int64"), "away_score": s["away_score"].astype("Int64"),
        "status": final.map({True: "final", False: "scheduled"}),
    })


def build_odds(sched: pd.DataFrame, now: datetime) -> list[tuple]:
    """Rows for the `odds` table. Home spread handicap = -spread_line (positive = home favored)."""
    out = []
    for r in sched.itertuples():
        final = pd.notna(r.home_score) and pd.notna(r.away_score)
        captured = kickoff_utc(r.gameday, r.gametime).to_pydatetime() if final else now
        spread = None if pd.isna(r.spread_line) else float(r.spread_line)
        total = None if pd.isna(r.total_line) else float(r.total_line)
        quotes = [
            ("moneyline", "home", None, _price(r.home_moneyline)),
            ("moneyline", "away", None, _price(r.away_moneyline)),
            ("spread", "home", None if spread is None else -spread, _price(r.home_spread_odds)),
            ("spread", "away", spread, _price(r.away_spread_odds)),
            ("total", "over", total, _price(r.over_odds)),
            ("total", "under", total, _price(r.under_odds)),
        ]
        for market, side, line, price in quotes:
            if price is None or (market != "moneyline" and line is None):
                continue
            out.append((f"{r.game_id}:{BOOK}:{market}:{side}", r.game_id, BOOK, market, side, line,
                        price, captured, bool(final), SOURCE, False))
    return out


def build_team_stats(sched: pd.DataFrame, pbp: pd.DataFrame | None) -> pd.DataFrame:
    rows = []
    for r in sched.itertuples():
        for team, is_home, pf, pa, rest in (
            (r.home_team, True, r.home_score, r.away_score, r.home_rest),
            (r.away_team, False, r.away_score, r.home_score, r.away_rest),
        ):
            rows.append({"game_id": r.game_id, "team": canon(team), "raw_team": team,
                         "is_home": is_home, "points_for": pf, "points_against": pa,
                         "rest_days": rest})
    ts = pd.DataFrame(rows)
    ts["total_yards"] = pd.NA
    ts["turnovers"] = pd.NA
    ts["off_epa_per_play"] = pd.NA
    ts["def_epa_per_play"] = pd.NA
    if pbp is not None and len(pbp):
        p = pbp[pbp["play_type"].isin(["pass", "run"]) & pbp["epa"].notna()]
        off = p.groupby(["game_id", "posteam"]).agg(
            epa=("epa", "mean"), yards=("yards_gained", "sum"),
            tov=("interception", "sum"), fum=("fumble_lost", "sum"),
        ).reset_index()
        off["tov"] = off["tov"].fillna(0) + off["fum"].fillna(0)
        merged = ts.merge(off, how="left", left_on=["game_id", "raw_team"],
                          right_on=["game_id", "posteam"])
        opp = off.rename(columns={"posteam": "opp", "epa": "opp_epa"})[["game_id", "opp", "opp_epa"]]
        # The opponent's offensive EPA is this team's defensive EPA allowed.
        both = merged.merge(ts[["game_id", "raw_team"]], on="game_id", suffixes=("", "_o"))
        both = both[both["raw_team"] != both["raw_team_o"]]
        both = both.merge(opp, how="left", left_on=["game_id", "raw_team_o"],
                          right_on=["game_id", "opp"])
        ts = both.assign(total_yards=both["yards"], turnovers=both["tov"],
                         off_epa_per_play=both["epa"], def_epa_per_play=both["opp_epa"])
    ts = ts[ts["points_for"].notna() | ts["rest_days"].notna()]
    cols = ["game_id", "team", "is_home", "points_for", "points_against", "total_yards",
            "turnovers", "off_epa_per_play", "def_epa_per_play", "rest_days"]
    return ts[cols].reset_index(drop=True)


def build_qb_logs(weekly: pd.DataFrame, sched: pd.DataFrame) -> pd.DataFrame:
    """One row per QB per game that has box-score data, mapped onto our game_id."""
    team_games = pd.concat([
        sched[["game_id", "season", "week", "home_team"]].rename(columns={"home_team": "team"}),
        sched[["game_id", "season", "week", "away_team"]].rename(columns={"away_team": "team"}),
    ])
    w = weekly[(weekly["position"] == "QB") & (weekly["attempts"].fillna(0) > 0)]
    w = w.drop(columns=["game_id"], errors="ignore")  # newer files carry their own id
    w = w.merge(team_games, how="inner", left_on=["season", "week", "recent_team"],
                right_on=["season", "week", "team"])
    stats = [c for c in QB_STATS if c in w.columns]
    return pd.DataFrame({
        "game_id": w["game_id"], "player_id": w["player_id"],
        "player_name": w["player_display_name"], "team": w["team"].map(canon), "position": "QB",
        "stats": w[stats].apply(
            lambda row: json.dumps({k: (None if pd.isna(v) else float(v)) for k, v in row.items()}),
            axis=1),
    }).drop_duplicates(["game_id", "player_id"])


def build_game_qbs(sched: pd.DataFrame) -> pd.DataFrame:
    """Starting QB per team per game, where nflverse lists one."""
    parts = []
    for side, is_home in (("home", True), ("away", False)):
        d = sched[["game_id", f"{side}_team", f"{side}_qb_id", f"{side}_qb_name"]].copy()
        d.columns = ["game_id", "raw_team", "player_id", "player_name"]
        d["team"] = d["raw_team"].map(canon)
        d["is_home"] = is_home
        parts.append(d[d["player_id"].notna()])
    return pd.concat(parts, ignore_index=True)[
        ["game_id", "team", "is_home", "player_id", "player_name"]]


def _insert(conn, table: str, df: pd.DataFrame, extra: dict | None = None) -> None:
    df = df.copy()
    for k, v in (extra or {}).items():
        df[k] = v
    conn.register("_df", df)
    cols = ", ".join(df.columns)
    conn.execute(f"INSERT INTO {table} ({cols}) SELECT {cols} FROM _df")
    conn.unregister("_df")


def load(conn, sched, pbp, weekly, now: datetime | None = None) -> dict[str, int]:
    """Replace nflverse rows for the seasons present in `sched`. One transaction."""
    now = now or datetime.now(UTC).replace(tzinfo=None)
    seasons = sorted(int(s) for s in sched["season"].unique())
    games = build_games(sched)
    stats = build_team_stats(sched, pbp)
    logs = build_qb_logs(weekly, sched) if weekly is not None else pd.DataFrame()
    qbs = build_game_qbs(sched)
    odds = build_odds(sched, now)
    teams = sorted({t for col in ("home_team", "away_team") for t in sched[col].unique()})
    name_map = pd.DataFrame({
        "source": SOURCE, "entity_type": "team", "source_name": teams,
        "canonical_id": [canon(t) for t in teams]})
    ids = ", ".join("?" * len(seasons))
    conn.execute("BEGIN")
    try:
        in_season = f"(SELECT game_id FROM games WHERE season IN ({ids}) AND NOT is_synthetic)"
        for table in ("team_stats", "player_logs", "game_qbs"):
            conn.execute(f"DELETE FROM {table} WHERE game_id IN {in_season} AND NOT is_synthetic",
                         seasons)
        conn.execute(f"DELETE FROM odds WHERE source = ? AND game_id IN {in_season}",
                     [SOURCE, *seasons])
        conn.execute(f"DELETE FROM games WHERE season IN ({ids}) AND NOT is_synthetic", seasons)
        conn.execute("DELETE FROM name_map WHERE source = ?", [SOURCE])
        _insert(conn, "games", games, {"is_synthetic": False})
        _insert(conn, "team_stats", stats, {"is_synthetic": False})
        _insert(conn, "game_qbs", qbs, {"is_synthetic": False})
        if len(logs):
            _insert(conn, "player_logs", logs, {"is_synthetic": False})
        _insert(conn, "name_map", name_map)
        conn.executemany("INSERT INTO odds (odds_id, game_id, book, market, side, line,"
                         " price_american, captured_at, is_closing, source, is_synthetic)"
                         " VALUES (?,?,?,?,?,?,?,?,?,?,?)", odds)
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return {"games": len(games), "team_stats": len(stats), "player_logs": len(logs),
            "odds": len(odds), "name_map": len(name_map), "game_qbs": len(qbs)}


RELEASES = "https://github.com/nflverse/nflverse-data/releases/download"


def _pbp(year: int) -> pd.DataFrame:
    """nfl_data_py first; its data lags new seasons, so fall back to the nflverse release file."""
    import nfl_data_py as nfl

    try:
        return nfl.import_pbp_data([year], columns=PBP_COLUMNS, downcast=True)
    except Exception:  # noqa: BLE001 - HTTP 404 / library quirks for unpublished seasons
        return pd.read_parquet(f"{RELEASES}/pbp/play_by_play_{year}.parquet", columns=PBP_COLUMNS)


def _weekly(year: int) -> pd.DataFrame:
    import nfl_data_py as nfl

    try:
        return nfl.import_weekly_data([year])
    except Exception:  # noqa: BLE001
        w = pd.read_parquet(f"{RELEASES}/stats_player/stats_player_week_{year}.parquet")
        return w.rename(columns={"team": "recent_team"})


def _schedules(seasons: list[int]) -> pd.DataFrame:
    """The season schedules with scores. nfl_data_py reads habitatring.com, which began answering 404 on 28 Nov 2026 and
    took every refresh down (no games, so nothing to pick). The same file is a release asset of nflverse-data, so
    read that first and keep the library as the fallback."""
    try:
        sched = pd.read_csv(f"{RELEASES}/schedules/games.csv")
    except Exception:  # noqa: BLE001 - network or URL change: let the library try its own source
        import nfl_data_py as nfl

        return nfl.import_schedules(seasons)
    return sched[sched["season"].isin(seasons)]


def fetch(start: int, end: int):
    """Download from nflverse. A season with no published play-by-play / weekly data is skipped."""

    seasons = list(range(start, end + 1))
    sched = _schedules(seasons)
    pbps, weeklies = [], []
    for y in seasons:
        for getter, sink, what in ((_pbp, pbps, "play-by-play"), (_weekly, weeklies, "weekly")):
            try:
                sink.append(getter(y))
            except Exception as exc:  # noqa: BLE001
                print(f"  {y}: {what} data unavailable ({exc.__class__.__name__})")
    pbp = pd.concat(pbps, ignore_index=True) if pbps else None
    weekly = pd.concat(weeklies, ignore_index=True) if weeklies else None
    return sched, pbp, weekly


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--start", type=int, default=2018)
    ap.add_argument("--end", type=int, default=datetime.now(UTC).year)
    args = ap.parse_args()
    sched, pbp, weekly = fetch(args.start, args.end)
    conn = connect(args.db)
    try:
        init_schema(conn)
        for table, n in load(conn, sched, pbp, weekly).items():
            print(f"{table:12} {n:>8,} rows")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
