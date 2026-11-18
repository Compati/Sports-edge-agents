"""How current is the data behind a week's picks? Plain code, no model.

An agent that cannot tell "the market is thin" from "my database is two weeks old" will explain a data gap as if
it were a market fact (this happened: the app's local database had no sportsbook prices after 8 Nov, so every
Week 11 game showed one book and no value). This module measures the age of each input for one week and decides,
in code, whether the sportsbook prices are stale. `predict_slate` uses that to lower the confidence cap;
`get_data_freshness` shows it to the agents so they can say so and choose to abstain.

Only games that have not kicked off count (a week that is over has nothing to be stale for). Timestamps in the
database are naive UTC. Synthetic rows are ignored.
"""
from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime

import duckdb

STALE_ODDS_HOURS = 6.0  # newest sportsbook (Odds API) quote for the week's upcoming games
STALE_EXCHANGE_HOURS = 24.0  # advisory: a quote is stored only when its price changes, so old can mean quiet
STALE_TEXT_HOURS = 48.0  # advisory: newest injury report / news item for the week's teams
RESULTS_LAG_HOURS = 6.0  # a game this long past kickoff with no final score means results are behind

OK, STALE, MISSING, NOT_APPLICABLE = "ok", "stale", "missing", "not_applicable"


@dataclass(frozen=True)
class SourceAge:
    source: str  # sportsbooks | exchanges | injuries | news | results
    status: str  # ok | stale | missing | not_applicable
    newest_at: datetime | None
    age_hours: float | None
    detail: str


@dataclass(frozen=True)
class Freshness:
    sources: list[SourceAge]
    odds_stale: bool  # sportsbook prices exist for the week but are older than STALE_ODDS_HOURS
    odds_age_hours: float | None
    summary: str

    def source(self, name: str) -> SourceAge:
        return next(s for s in self.sources if s.source == name)


def _age(newest: datetime | None, now: datetime) -> float | None:
    return None if newest is None else round((now - newest).total_seconds() / 3600, 1)


def _in(ids: list) -> str:
    return ", ".join("?" * len(ids))


def compute(conn: duckdb.DuckDBPyConnection, season: int, week: int, now: datetime) -> Freshness:
    """Ages of every input for one week. `now` is naive UTC."""
    games = conn.execute(
        "SELECT game_id, home_team, away_team, kickoff, status FROM games WHERE season = ? AND week = ?"
        " AND NOT is_synthetic", [season, week]).fetchall()
    upcoming = [g for g in games if g[4] != "final" and g[3] is not None and g[3] > now]
    ids = [g[0] for g in upcoming]
    teams = sorted({t for g in upcoming for t in (g[1], g[2])})
    sources: list[SourceAge] = []

    def newest(sql: str, params: list) -> datetime | None:
        return conn.execute(sql, params).fetchone()[0]

    def add(name: str, newest_at: datetime | None, limit: float, what: str, advisory: bool = False) -> None:
        if not upcoming:
            sources.append(SourceAge(name, NOT_APPLICABLE, newest_at, _age(newest_at, now),
                                     "no upcoming game this week"))
        elif newest_at is None:
            sources.append(SourceAge(name, MISSING, None, None, f"no {what} for this week's upcoming games"))
        else:
            age = _age(newest_at, now)
            late = age > limit
            note = f"newest {what} is {age} h old" + (f" (limit {limit:g} h)" if late else "")
            if late and advisory:
                note += "; advisory only"
            sources.append(SourceAge(name, STALE if late else OK, newest_at, age, note))

    add("sportsbooks", newest(
        f"SELECT max(captured_at) FROM odds WHERE source = 'odds_api' AND NOT is_synthetic AND game_id IN ({_in(ids)})",
        ids) if ids else None, STALE_ODDS_HOURS, "sportsbook quote")
    add("exchanges", newest(
        f"SELECT max(captured_at) FROM exchange_quotes WHERE NOT is_synthetic AND game_id IN ({_in(ids)})",
        ids) if ids else None, STALE_EXCHANGE_HOURS, "Kalshi/Polymarket quote (stored only when a price changes)",
        advisory=True)
    for kind in ("injury", "news"):
        add("injuries" if kind == "injury" else "news", newest(
            f"SELECT max(published_at) FROM rag_docs WHERE kind = ? AND NOT is_synthetic AND team IN ({_in(teams)})",
            [kind, *teams]) if teams else None, STALE_TEXT_HOURS, f"{kind} document", advisory=True)

    behind = conn.execute(
        "SELECT count(*) FROM games WHERE season = ? AND NOT is_synthetic AND status <> 'final' AND status <> 'postponed'"
        " AND kickoff IS NOT NULL AND kickoff < ? - to_hours(?)", [season, now, int(RESULTS_LAG_HOURS)]).fetchone()[0]
    newest_final = newest("SELECT max(kickoff) FROM games WHERE season = ? AND status = 'final' AND NOT is_synthetic",
                          [season])
    sources.append(SourceAge(
        "results", STALE if behind else OK, newest_final, _age(newest_final, now),
        f"{behind} played game(s) have no final score yet: results are behind, last week is not graded"
        if behind else "every game past kickoff has a final score"))

    book = next(s for s in sources if s.source == "sportsbooks")
    odds_stale = book.status == STALE
    problems = [f"{s.source}: {s.detail}" for s in sources if s.status in (STALE, MISSING)]
    if odds_stale:
        head = ("Sportsbook prices are stale: confidence is capped until the data is refreshed "
                "(python -m data.collect import, then python -m data.refresh).")
    elif book.status == MISSING:
        head = ("No live sportsbook prices for this week's upcoming games: the baseline falls back to the nflverse line "
                "or the model, and the thin-market confidence caps apply.")
    elif problems:
        head = "Data gaps (see below); sportsbook prices are not stale."
    else:
        head = "All inputs are current."
    return Freshness(sources, odds_stale, book.age_hours, " ".join([head, *problems]))
