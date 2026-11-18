"""Edge searches against the closing line, written up in docs/INCIDENTS.md. Reproducible: one command each.

Each is a genuine attempt to find something the market gets wrong, run before we trust any agent behaviour that
depends on it. They are meant to fail more often than not (the market is efficient); what matters is that the
answer, with its uncertainty, is on the record.

  calibration  Do heavy favourites win as often as their price says? (tests trimming confident picks)
  qb           When the favourite's starting QB is listed Out or Doubtful, does the underdog beat the price?
               (tests whether a flip has any empirical basis)
  injury       Is the small injury-load signal beyond the price real, or noise? (bootstrap interval)
  exchange     Do Kalshi / Polymarket lead the sportsbooks on the graded 2026 games?

Run:  python -m model.edge_hunts [all|calibration|qb|injury|exchange] --db var/nfl.duckdb
"""
from __future__ import annotations

import argparse
import itertools
import math

import duckdb
import numpy as np
from sklearn.linear_model import LogisticRegression

from contracts.odds import devig_two_way
from data.db import connect
from model.features import build_features, load_games

SEED = 7
N_BOOT = 2000
CAL_EDGES = [0.5, 0.6, 0.7, 0.8, 0.9, 1.01]  # favourite's market probability buckets
INJURY_FEATURES = ["d_inj_skill", "d_inj_ol", "d_inj_def"]


# ---------------------------------------------------------------- shared maths


def wilson(k: int, n: int, z: float = 1.96) -> tuple[float, float]:
    """95% Wilson interval for a proportion."""
    if n == 0:
        return (0.0, 1.0)
    p = k / n
    d = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (centre - half, centre + half)


def _logit(p: np.ndarray) -> np.ndarray:
    p = np.clip(p, 1e-4, 1 - 1e-4)
    return np.log(p / (1 - p))


def sign_test(wins: int, losses: int) -> float:
    """Two-sided exact sign-test p-value for `wins` vs `losses` (ties dropped before calling)."""
    n = wins + losses
    if n == 0:
        return 1.0
    k = min(wins, losses)
    return min(1.0, 2 * sum(math.comb(n, i) for i in range(k + 1)) / 2**n)


def paired_bootstrap(diff: np.ndarray, n_boot: int = N_BOOT, seed: int = SEED) -> tuple[float, float, float]:
    """(mean, low, high): the mean of paired per-game differences with a 95% bootstrap interval."""
    rng = np.random.default_rng(seed)
    idx = rng.integers(0, len(diff), size=(n_boot, len(diff)))
    means = diff[idx].mean(axis=1)
    return float(diff.mean()), float(np.percentile(means, 2.5)), float(np.percentile(means, 97.5))


# ---------------------------------------------------------------- data


def market_games(conn: duckdb.DuckDBPyConnection, first: int, last: int) -> list[dict]:
    """Finished games with a two-sided nflverse closing moneyline. No ties. p_home is the no-vig home probability."""
    rows = conn.execute(
        """SELECT g.game_id, g.season, g.week, g.home_team, g.away_team, g.home_score > g.away_score,
                  h.price_american, a.price_american
           FROM games g
           JOIN odds h ON h.game_id = g.game_id AND h.market = 'moneyline' AND h.side = 'home' AND h.source = 'nflverse'
           JOIN odds a ON a.game_id = g.game_id AND a.market = 'moneyline' AND a.side = 'away' AND a.source = 'nflverse'
           WHERE g.status = 'final' AND g.season BETWEEN ? AND ? AND g.home_score <> g.away_score
           ORDER BY g.kickoff, g.game_id""", [first, last]).fetchall()
    out = []
    for gid, season, week, home, away, home_won, ph, pa in rows:
        p_home = devig_two_way(ph, pa)[0]
        fav_home = p_home >= 0.5
        out.append({"game_id": gid, "season": season, "week": week, "home": home, "away": away,
                    "home_won": bool(home_won), "p_home": p_home, "fav_home": fav_home,
                    "p_fav": p_home if fav_home else 1 - p_home,
                    "fav_won": bool(home_won) == fav_home})
    return out


# ---------------------------------------------------------------- 1. calibration of favourites


def calibration_table(p_fav: np.ndarray, fav_won: np.ndarray, edges: list[float] = CAL_EDGES) -> list[dict]:
    """Per bucket of the favourite's market probability: n, mean price, actual win rate, 95% interval, z."""
    rows = []
    for lo, hi in itertools.pairwise(edges):
        sel = (p_fav >= lo) & (p_fav < hi)
        n = int(sel.sum())
        if n == 0:
            continue
        k, price = int(fav_won[sel].sum()), float(p_fav[sel].mean())
        se = math.sqrt(price * (1 - price) / n)
        low, high = wilson(k, n)
        rows.append({"lo": lo, "hi": min(hi, 1.0), "n": n, "price": price, "actual": k / n, "low": low,
                     "high": high, "z": (k / n - price) / se if se else 0.0})
    return rows


def calibration_slope(p_fav: np.ndarray, fav_won: np.ndarray, n_boot: int = N_BOOT, seed: int = SEED) -> dict:
    """Logistic recalibration: logit(P(win)) = a + b * logit(price). b = 1 and a = 0 means the price is calibrated;
    b < 1 means favourites are over-priced (extreme prices win less often than they say)."""
    x, y = _logit(p_fav)[:, None], fav_won.astype(int)

    def fit(ix: np.ndarray) -> tuple[float, float]:
        m = LogisticRegression(C=1e6, max_iter=1000).fit(x[ix], y[ix])
        return float(m.coef_[0][0]), float(m.intercept_[0])

    b, a = fit(np.arange(len(y)))
    rng = np.random.default_rng(seed)
    boots = [fit(rng.integers(0, len(y), len(y))) for _ in range(n_boot // 4)]  # 500 refits is plenty for an interval
    slopes = np.array([s for s, _ in boots])
    return {"slope": b, "intercept": a, "slope_low": float(np.percentile(slopes, 2.5)),
            "slope_high": float(np.percentile(slopes, 97.5)), "n": len(y)}


def run_calibration(conn: duckdb.DuckDBPyConnection, first: int = 2018, last: int = 2025) -> dict:
    games = market_games(conn, first, last)
    p = np.array([g["p_fav"] for g in games])
    won = np.array([g["fav_won"] for g in games])
    return {"n": len(games), "table": calibration_table(p, won), "slope": calibration_slope(p, won),
            "first": first, "last": last}


# ---------------------------------------------------------------- 2. the favourite's QB is out


def qb_status_by_team_game(conn: duckdb.DuckDBPyConnection) -> dict[tuple[str, str], str]:
    """(game_id, team) -> 'OUT' or 'DOUBTFUL' when that team's injury report that week lists a QB so (title carries
    'QB OUT: name'; OUT wins over DOUBTFUL). Reports are published before kickoff; see data/injuries.py."""
    found: dict[tuple[str, str], str] = {}
    for gid, team, title in conn.execute(
            "SELECT game_id, team, title FROM rag_docs WHERE kind = 'injury' AND game_id IS NOT NULL"
            " AND (title LIKE '%QB OUT:%' OR title LIKE '%QB DOUBTFUL:%')").fetchall():
        status = "OUT" if "QB OUT:" in title else "DOUBTFUL"
        if found.get((gid, team)) != "OUT":
            found[(gid, team)] = status
    return found


def previous_starters(conn: duckdb.DuckDBPyConnection) -> dict[tuple[str, str], str]:
    """(game_id, team) -> the starting QB's name in that team's PREVIOUS game (any season), from game_qbs.
    A report listing a QB as Out only means 'the starter is out' when it names this player."""
    rows = conn.execute(
        """SELECT q.game_id, q.team, q.player_name, g.kickoff FROM game_qbs q JOIN games g USING (game_id)
           WHERE q.player_name IS NOT NULL ORDER BY g.kickoff, q.game_id""").fetchall()
    last_seen: dict[str, str] = {}
    out: dict[tuple[str, str], str] = {}
    for gid, team, name, _kickoff in rows:
        if team in last_seen:
            out[(gid, team)] = last_seen[team]
        last_seen[team] = name
    return out


def qb_names_listed(conn: duckdb.DuckDBPyConnection) -> dict[tuple[str, str], set[str]]:
    """(game_id, team) -> names of the QBs listed OUT or DOUBTFUL (parsed from the report title)."""
    found: dict[tuple[str, str], set[str]] = {}
    for gid, team, title in conn.execute(
            "SELECT game_id, team, title FROM rag_docs WHERE kind = 'injury' AND game_id IS NOT NULL"
            " AND (title LIKE '%QB OUT:%' OR title LIKE '%QB DOUBTFUL:%')").fetchall():
        for part in title.split("|")[1:]:
            for item in part.split(";"):
                if "QB OUT:" in item or "QB DOUBTFUL:" in item:
                    found.setdefault((gid, team), set()).add(item.split(":", 1)[1].strip())
    return found


def run_qb(conn: duckdb.DuckDBPyConnection, first: int = 2018, last: int = 2025) -> dict:
    """Does the closing line under-price a favourite whose starting QB is Out or Doubtful?

    Compares, for games where the FAVOURITE's QB is listed, the favourite's actual win rate with its price. If the
    market ignored the news the favourite would win far less often than priced and a flip would pay. We also report
    the same for the underdog's QB being out, as a control (the favourite should then win more than priced)."""
    qb = qb_status_by_team_game(conn)
    starter, listed = previous_starters(conn), qb_names_listed(conn)
    groups: dict[str, list[tuple[float, bool]]] = {
        "fav_qb_out": [], "fav_qb_doubtful": [], "dog_qb_out": [], "dog_qb_doubtful": [], "neither": [],
        "fav_starter_out": [], "dog_starter_out": []}  # the last two: the listed QB is the previous game's starter
    for g in market_games(conn, first, last):
        fav, dog = (g["home"], g["away"]) if g["fav_home"] else (g["away"], g["home"])
        f, d = qb.get((g["game_id"], fav)), qb.get((g["game_id"], dog))
        key = ("fav_qb_out" if f == "OUT" else "fav_qb_doubtful" if f == "DOUBTFUL" else
               "dog_qb_out" if d == "OUT" else "dog_qb_doubtful" if d == "DOUBTFUL" else "neither")
        groups[key].append((g["p_fav"], g["fav_won"]))
        for team, side in ((fav, "fav_starter_out"), (dog, "dog_starter_out")):
            prev = starter.get((g["game_id"], team))
            if prev and prev in listed.get((g["game_id"], team), set()):
                groups[side].append((g["p_fav"], g["fav_won"]))
    out = {}
    for key, rows in groups.items():
        n = len(rows)
        if n == 0:
            out[key] = {"n": 0}
            continue
        price = float(np.mean([p for p, _ in rows]))
        k = sum(w for _, w in rows)
        low, high = wilson(k, n)
        se = math.sqrt(price * (1 - price) / n)
        out[key] = {"n": n, "price": price, "actual": k / n, "low": low, "high": high,
                    "z": (k / n - price) / se if se else 0.0, "underdog_wins": n - k}
    return {"groups": out, "first": first, "last": last}


# ---------------------------------------------------------------- 3. is the injury-load signal real?


def run_injury(conn: duckdb.DuckDBPyConnection, first: int = 2018, last: int = 2025,
               n_boot: int = N_BOOT) -> dict:
    """Walk-forward (each season predicted from earlier seasons only), regular season: per-game log-loss difference
    between 'market + injury loads' and 'market only', with a paired bootstrap interval. Negative = the loads help."""
    games = market_games(conn, first, last)
    feats = build_features(load_games(conn)).set_index("game_id")
    ids = [g["game_id"] for g in games]
    keep = [i for i, g in enumerate(games) if g["week"] < 17 and g["game_id"] in feats.index]
    games = [games[i] for i in keep]
    ids = [ids[i] for i in keep]
    y = np.array([g["home_won"] for g in games], dtype=float)
    season = np.array([g["season"] for g in games])
    base = _logit(np.array([g["p_home"] for g in games]))[:, None]
    X = np.column_stack([base] + [feats.loc[ids, f].to_numpy(dtype=float) for f in INJURY_FEATURES])

    def walk(cols: list[int]) -> np.ndarray:
        loss = np.full(len(y), np.nan)
        for s in sorted(set(season))[1:]:
            tr, te = season < s, season == s
            q = LogisticRegression(C=100, max_iter=2000).fit(X[tr][:, cols], y[tr]).predict_proba(X[te][:, cols])[:, 1]
            q = np.clip(q, 1e-4, 1 - 1e-4)
            loss[te] = -(y[te] * np.log(q) + (1 - y[te]) * np.log(1 - q))
        return loss

    ref = walk([0])
    ok = ~np.isnan(ref)
    out = {"n": int(ok.sum()), "first": first + 1, "last": last, "market_only_log_loss": float(ref[ok].mean())}
    for name, cols in (("skill", [0, 1]), ("ol", [0, 2]), ("def", [0, 3]), ("all_injury", [0, 1, 2, 3])):
        diff = (walk(cols) - ref)[ok]
        mean, low, high = paired_bootstrap(diff, n_boot)
        out[name] = {"mean": mean, "low": low, "high": high}
    return out


# ---------------------------------------------------------------- 4. do exchanges lead the books?


def run_exchange(conn: duckdb.DuckDBPyConnection, n_boot: int = N_BOOT) -> dict:
    """On graded 2026 predictions that have both a sportsbook and an exchange probability: Brier score of each source
    and the paired difference (exchange minus books; negative = exchanges closer), with a bootstrap interval."""
    rows = conn.execute(
        """SELECT p.game_id, p.book_home_p, p.exchange_home_p, p.kalshi_home_p, p.polymarket_home_p, p.model_home_p,
                  o.actual
           FROM game_predictions p JOIN game_prediction_outcomes o USING (prediction_id)
           WHERE NOT p.is_synthetic AND o.actual <> 'tie' AND p.book_home_p IS NOT NULL
             AND p.exchange_home_p IS NOT NULL""").fetchall()
    seen, data = set(), []
    for gid, book, ex, kalshi, poly, model, actual in rows:
        if gid in seen:
            continue  # one row per game: the first graded prediction
        seen.add(gid)
        data.append((book, ex, kalshi, poly, model, 1.0 if actual == "home" else 0.0))
    if len(data) < 5:
        return {"n": len(data)}
    arr = np.array([[np.nan if v is None else v for v in r] for r in data], dtype=float)
    y = arr[:, 5]

    def brier(col: int) -> float:
        ok = ~np.isnan(arr[:, col])
        return float(np.mean((arr[ok, col] - y[ok]) ** 2))

    diff = (arr[:, 1] - y) ** 2 - (arr[:, 0] - y) ** 2
    mean, low, high = paired_bootstrap(diff, n_boot)
    closer = int((np.abs(arr[:, 1] - y) < np.abs(arr[:, 0] - y)).sum())  # games the exchange was nearer the result
    farther = int((np.abs(arr[:, 1] - y) > np.abs(arr[:, 0] - y)).sum())
    split = [(i, r) for i, r in enumerate(data) if (r[0] - 0.5) * (r[1] - 0.5) < 0]  # favour opposite teams
    exch_right = sum((r[1] > 0.5) == (r[5] == 1.0) for _, r in split)
    return {"n": len(data), "brier_books": brier(0), "brier_exchange": brier(1), "brier_kalshi": brier(2),
            "brier_polymarket": brier(3), "brier_model": brier(4), "paired_mean": mean, "paired_low": low,
            "paired_high": high, "exchange_closer": closer, "books_closer": farther,
            "sign_p": sign_test(closer, farther), "opposite_n": len(split),
            "opposite_exchange_right": int(exch_right)}


# ---------------------------------------------------------------- printing


def _print_calibration(r: dict) -> None:
    print(f"\n1. Favourites vs their closing price, {r['first']}-{r['last']} ({r['n']} games)")
    print("   price bucket   n   price  actual  95% interval    z")
    for b in r["table"]:
        print(f"   {b['lo']:.1f}-{b['hi']:.1f}     {b['n']:5d}  {b['price']:.3f}  {b['actual']:.3f}  "
              f"[{b['low']:.3f}, {b['high']:.3f}]  {b['z']:+.2f}")
    s = r["slope"]
    print(f"   recalibration slope {s['slope']:.3f} (95% {s['slope_low']:.3f} to {s['slope_high']:.3f}), "
          f"intercept {s['intercept']:+.3f}; 1.0 / 0.0 means the price is calibrated")


def _print_qb(r: dict) -> None:
    print(f"\n2. The starting QB is listed Out / Doubtful, {r['first']}-{r['last']} (favourite's actual win rate vs price)")
    for key, g in r["groups"].items():
        if g["n"] == 0:
            print(f"   {key:16s} n=0")
            continue
        print(f"   {key:16s} n={g['n']:5d}  price {g['price']:.3f}  actual {g['actual']:.3f}  "
              f"[{g['low']:.3f}, {g['high']:.3f}]  z {g['z']:+.2f}  underdog won {g['underdog_wins']}")


def _print_injury(r: dict) -> None:
    print(f"\n3. Injury loads added to the market logit, regular season {r['first']}-{r['last']} "
          f"({r['n']} games; market-only log loss {r['market_only_log_loss']:.4f})")
    print("   change in per-game log loss, negative = helps (95% paired bootstrap)")
    for k in ("skill", "ol", "def", "all_injury"):
        v = r[k]
        print(f"   {k:11s} {v['mean']:+.5f}  [{v['low']:+.5f}, {v['high']:+.5f}]")


def _print_exchange(r: dict) -> None:
    print(f"\n4. Exchanges vs sportsbooks on graded 2026 games (n={r['n']})")
    if r["n"] < 5:
        print("   too few graded games")
        return
    print(f"   Brier: books {r['brier_books']:.4f}  exchanges {r['brier_exchange']:.4f}  kalshi "
          f"{r['brier_kalshi']:.4f}  polymarket {r['brier_polymarket']:.4f}  model {r['brier_model']:.4f}")
    print(f"   exchange minus books (negative = exchanges closer): {r['paired_mean']:+.5f} "
          f"[{r['paired_low']:+.5f}, {r['paired_high']:+.5f}]")
    print(f"   per game: exchange nearer the result in {r['exchange_closer']}, books nearer in {r['books_closer']} "
          f"(sign test p = {r['sign_p']:.3f})")
    print(f"   games where they favoured opposite teams: {r['opposite_n']}, exchange right in {r['opposite_exchange_right']}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("which", nargs="?", default="all", choices=["all", "calibration", "qb", "injury", "exchange"])
    ap.add_argument("--db", default=None)
    ap.add_argument("--first", type=int, default=2018)
    ap.add_argument("--last", type=int, default=2025)
    args = ap.parse_args()
    conn = connect(args.db, read_only=True)
    if args.which in ("all", "calibration"):
        _print_calibration(run_calibration(conn, args.first, args.last))
    if args.which in ("all", "qb"):
        _print_qb(run_qb(conn, args.first, args.last))
    if args.which in ("all", "injury"):
        _print_injury(run_injury(conn, args.first, args.last))
    if args.which in ("all", "exchange"):
        _print_exchange(run_exchange(conn))


if __name__ == "__main__":
    main()
