"""How much of a team's lineup is missing: injury reports weighted by how much each player plays.

For every injured player on a team's report (Out / Doubtful / Questionable) the weight is the
chance he misses the game times his importance, where importance is his average snap share over his
previous SNAP_WINDOW games (strictly earlier, so nothing from the game itself or later). Backups
barely count; a starting tackle counts almost 1. The weights are summed per position group into
`game_injuries`, one row per team per game:

  skill_load  WR / TE / RB / FB     ol_load  T / G / C     def_load  front seven and secondary

QBs are excluded: the starting quarterback is already modelled by `d_qb`.
Players whose snap history cannot be found (rookies, name mismatches) get importance 0, which
under-counts rather than invents.

Run:  python -m data.injury_load --db var/nfl.duckdb --start 2018 --end 2026
"""
from __future__ import annotations

import argparse
import re
from datetime import datetime

import pandas as pd

from data.db import connect, init_schema
from data.injuries import STATUS_ORDER
from data.nflverse import RELEASES, canon

SNAP_WINDOW = 6
P_MISS = {"Out": 1.0, "Doubtful": 0.75, "Questionable": 0.25}
GROUPS = {
    "skill": {"WR", "TE", "RB", "FB"},
    "ol": {"T", "G", "C", "OL", "OT", "OG"},
    "defense": {"DE", "DT", "NT", "DL", "LB", "OLB", "ILB", "MLB", "CB", "S", "SS", "FS", "DB"},
}
POSITION_GROUP = {pos: grp for grp, poss in GROUPS.items() for pos in poss}


def _norm(name) -> str:
    return re.sub(r"[^a-z]", "", re.sub(r"\b(jr|sr|ii|iii|iv)\b", "", str(name).lower()))


def _rolling_after(snaps: pd.DataFrame) -> pd.DataFrame:
    """Average share over the last SNAP_WINDOW games *including* each row, keyed by that row's t."""
    s = snaps.copy()
    s["t"] = s["season"].astype(int) * 100 + s["week"].astype(int)
    s["share"] = s[["offense_pct", "defense_pct"]].max(axis=1).fillna(0.0)
    s = s.sort_values(["pfr_player_id", "t"])
    s["recent"] = (
        s.groupby("pfr_player_id")["share"].transform(lambda x: x.rolling(SNAP_WINDOW, min_periods=1).mean())
    )
    return s[["pfr_player_id", "team", "player", "t", "recent"]]


def build_load(inj: pd.DataFrame, snaps: pd.DataFrame, ids: pd.DataFrame, games: pd.DataFrame) -> pd.DataFrame:
    rep = inj[inj["report_status"].isin(STATUS_ORDER)].copy()
    rep["season"] = rep["season"].astype(int)
    rep["week"] = rep["week"].astype(int)
    rep["t"] = rep["season"] * 100 + rep["week"]
    rep["group"] = rep["position"].map(POSITION_GROUP)
    rep = rep[rep["group"].notna()].copy()
    rep["team"] = rep["team"].map(canon)

    # 1. injury player -> pfr id: by gsis id, then by normalised name + team
    gmap = ids.dropna(subset=["gsis_id", "pfr_id"]).drop_duplicates("gsis_id").set_index("gsis_id")["pfr_id"]
    rep["pfr_id"] = rep["gsis_id"].map(gmap)
    sn = snaps.copy()
    sn["team"] = sn["team"].map(canon)
    sn["nm"] = sn["player"].map(_norm)
    by_name = sn.drop_duplicates(["nm", "team"]).set_index(["nm", "team"])["pfr_player_id"]
    missing = rep["pfr_id"].isna()
    keys = list(zip(rep.loc[missing, "full_name"].map(_norm), rep.loc[missing, "team"], strict=True))
    rep.loc[missing, "pfr_id"] = [by_name.get(k) for k in keys]

    # 2. importance = average share over his games strictly before the report's week
    recent = _rolling_after(snaps).rename(columns={"t": "t_snap"})
    rep = rep.dropna(subset=["pfr_id"]).sort_values("t")
    recent = recent.sort_values("t_snap")
    rep = pd.merge_asof(rep, recent[["pfr_player_id", "t_snap", "recent"]], left_on="t", right_on="t_snap",
                        left_by="pfr_id", right_by="pfr_player_id", allow_exact_matches=False)
    rep["importance"] = rep["recent"].fillna(0.0)
    rep["load"] = rep["report_status"].map(P_MISS) * rep["importance"]

    agg = rep.pivot_table(index=["season", "week", "team"], columns="group", values="load",
                          aggfunc="sum", fill_value=0.0).reset_index()
    for g in GROUPS:
        if g not in agg:
            agg[g] = 0.0
    agg["n_out"] = rep[rep["report_status"] == "Out"].groupby(["season", "week", "team"]).size() \
        .reindex(pd.MultiIndex.from_frame(agg[["season", "week", "team"]])).fillna(0).astype(int).to_numpy()

    sides = pd.concat([
        games.assign(team=games["home_team"]), games.assign(team=games["away_team"]),
    ])[["game_id", "season", "week", "team"]]
    out = sides.merge(agg, on=["season", "week", "team"], how="left")
    return pd.DataFrame({
        "game_id": out["game_id"], "team": out["team"],
        "skill_load": out["skill"].fillna(0.0), "ol_load": out["ol"].fillna(0.0),
        "def_load": out["defense"].fillna(0.0), "n_out": out["n_out"].fillna(0).astype(int),
    })


def fetch_snaps(start: int, end: int) -> pd.DataFrame:
    import nfl_data_py as nfl

    frames = []
    for y in range(start, end + 1):
        try:
            frames.append(nfl.import_snap_counts([y]))
        except Exception:  # noqa: BLE001
            try:
                frames.append(pd.read_parquet(f"{RELEASES}/snap_counts/snap_counts_{y}.parquet"))
            except Exception as exc:  # noqa: BLE001
                print(f"  {y}: snap counts unavailable ({exc.__class__.__name__})")
    return pd.concat(frames, ignore_index=True)


def load(conn, load_df: pd.DataFrame) -> int:
    conn.execute("BEGIN")
    try:
        # Replace only the games being loaded, so a one-season refresh keeps earlier seasons.
        conn.register("_inj", load_df)
        conn.execute("DELETE FROM game_injuries WHERE NOT is_synthetic AND game_id IN"
                     " (SELECT game_id FROM _inj)")
        conn.execute("INSERT INTO game_injuries (game_id, team, skill_load, ol_load, def_load, n_out)"
                     " SELECT game_id, team, skill_load, ol_load, def_load, n_out FROM _inj")
        conn.unregister("_inj")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(load_df)


def main() -> None:
    import nfl_data_py as nfl

    from data.injuries import fetch as fetch_injuries

    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--start", type=int, default=2018)
    ap.add_argument("--end", type=int, default=datetime.now().year)
    args = ap.parse_args()
    inj = fetch_injuries(args.start, args.end)
    # one extra season of snaps so week-1 importance has history
    snaps = fetch_snaps(args.start - 1, args.end)
    ids = nfl.import_ids()
    conn = connect(args.db)
    try:
        init_schema(conn)
        games = conn.execute(
            "SELECT game_id, season, week, home_team, away_team FROM games WHERE NOT is_synthetic").df()
        print(f"game_injuries {load(conn, build_load(inj, snaps, ids, games)):>8,} rows")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
