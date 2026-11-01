"""nflverse injury reports into the `rag_docs` table (kind 'injury').

One document per team per week: who is Out / Doubtful / Questionable and why, with a title that
calls out a quarterback on the report. `game_id` links the document to that team's game that week.

`published_at` is when the report could have been known, used for point-in-time retrieval:
  - seasons with a `date_modified` column: the newest modification time, capped at kickoff;
  - newer seasons (2025+) have no timestamp: kickoff minus 26 hours, roughly the final Friday
    report for a Sunday game. This is an approximation; the document says so.

Run:  python -m data.injuries --db var/nfl.duckdb --start 2018 --end 2026
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta

import pandas as pd

from data.db import connect, init_schema
from data.nflverse import RELEASES, canon

STATUS_ORDER = ["Out", "Doubtful", "Questionable"]
FALLBACK_LEAD = timedelta(hours=26)
DOC_PREFIX = "inj"


def _clean(x) -> str:
    return "" if pd.isna(x) else str(x).strip()


def _player(r) -> str:
    injury = ", ".join(s for s in (_clean(r.report_primary_injury), _clean(r.report_secondary_injury)) if s)
    detail = ", ".join(s for s in (_clean(r.position), injury) if s)
    return f"{_clean(r.full_name)} ({detail})" if detail else _clean(r.full_name)


def build_docs(inj: pd.DataFrame, games: pd.DataFrame) -> pd.DataFrame:
    """Rows for rag_docs. `games` needs game_id, season, week, kickoff, home_team, away_team."""
    rep = inj[inj["report_status"].isin(STATUS_ORDER)].copy()
    rep["season"] = rep["season"].astype(int)
    rep["week"] = rep["week"].astype(int)
    rep["team"] = rep["team"].map(canon)
    sides = pd.concat([
        games.assign(team=games["home_team"], opp=games["away_team"], home=True),
        games.assign(team=games["away_team"], opp=games["home_team"], home=False),
    ])[["game_id", "season", "week", "kickoff", "team", "opp", "home"]]
    docs = []
    for (season, week, team), grp in rep.groupby(["season", "week", "team"]):
        match = sides[(sides.season == season) & (sides.week == week) & (sides.team == team)]
        if match.empty:  # bye week or an unknown team code: nothing to attach it to
            continue
        g = match.iloc[0]
        kickoff = pd.Timestamp(g.kickoff) if pd.notna(g.kickoff) else None
        stamped = grp["date_modified"].dropna() if "date_modified" in grp else pd.Series(dtype=object)
        if len(stamped):
            published = pd.to_datetime(stamped, utc=True).max().tz_convert(None)
            approx = False
        else:
            published = (kickoff - FALLBACK_LEAD) if kickoff is not None else None
            approx = True
        if published is not None and kickoff is not None:
            published = min(published, kickoff)
        lines, counts, qb_flags = [], [], []
        for status in STATUS_ORDER:
            part = grp[grp["report_status"] == status].sort_values("position")
            if part.empty:
                continue
            counts.append(f"{len(part)} {status.lower()}")
            lines.append(f"{status.upper()}: " + "; ".join(_player(r) for r in part.itertuples()))
            qb_flags += [f"QB {status.upper()}: {_clean(r.full_name)}"
                         for r in part.itertuples() if _clean(r.position) == "QB"]
        where = f"{'vs' if g.home else 'at'} {g.opp}"
        title = f"{team} injuries, {season} week {week}: {', '.join(counts)}"
        if qb_flags:
            title += " | " + "; ".join(qb_flags)
        body = f"{team} injury report, {season} week {week} ({where}). " + " ".join(lines)
        if approx:
            body += " (Report time approximate: no timestamp in source.)"
        docs.append({
            "doc_id": f"{DOC_PREFIX}:{season}:{int(week):02d}:{team}", "kind": "injury", "team": team,
            "game_id": g.game_id, "published_at": published, "title": title, "body": body,
            "source_url": "https://github.com/nflverse/nflverse-data/releases/tag/injuries",
            "is_synthetic": False,
        })
    return pd.DataFrame(docs, columns=[
        "doc_id", "kind", "team", "game_id", "published_at", "title", "body", "source_url",
        "is_synthetic"])


def fetch(start: int, end: int) -> pd.DataFrame:
    """nfl_data_py first; newer seasons come straight from the nflverse release file."""
    import nfl_data_py as nfl

    frames = []
    for y in range(start, end + 1):
        try:
            frames.append(nfl.import_injuries([y]))
        except Exception:  # noqa: BLE001 - not in the library yet (HTTP 404 / old release names)
            try:
                frames.append(pd.read_parquet(f"{RELEASES}/injuries/injuries_{y}.parquet"))
            except Exception as exc:  # noqa: BLE001
                print(f"  {y}: injuries unavailable ({exc.__class__.__name__})")
    return pd.concat(frames, ignore_index=True) if frames else pd.DataFrame()


def load(conn, inj: pd.DataFrame) -> int:
    """Replace the injury documents of the seasons present in `inj`. Synthetic docs are untouched."""
    games = conn.execute(
        "SELECT game_id, season, week, kickoff, home_team, away_team FROM games WHERE NOT is_synthetic"
    ).df()
    docs = build_docs(inj, games)
    seasons = sorted(int(s) for s in inj["season"].unique())
    conn.execute("BEGIN")
    try:
        for s in seasons:
            conn.execute("DELETE FROM rag_docs WHERE kind = 'injury' AND doc_id LIKE ? AND NOT is_synthetic",
                         [f"{DOC_PREFIX}:{s}:%"])
        if len(docs):
            conn.register("_docs", docs)
            cols = ", ".join(docs.columns)
            conn.execute(f"INSERT INTO rag_docs ({cols}) SELECT {cols} FROM _docs")
            conn.unregister("_docs")
        conn.execute("COMMIT")
    except Exception:
        conn.execute("ROLLBACK")
        raise
    return len(docs)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    ap.add_argument("--start", type=int, default=2018)
    ap.add_argument("--end", type=int, default=datetime.now().year)
    args = ap.parse_args()
    inj = fetch(args.start, args.end)
    conn = connect(args.db)
    try:
        init_schema(conn)
        print(f"rag_docs (injury) {load(conn, inj):>8,} rows")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
