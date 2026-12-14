"""Decide whether the weekly picker should run right now (the "auto" slate of the Weekly picks workflow).

An outside scheduler starts the workflow every hour. This gate, standard library only so it runs before any
install, looks at the week's kickoffs, groups games that kick off within SLATE_WINDOW_MIN of each other into
a kickoff slate (Sunday 1 p.m., 4 p.m., Sunday night, Monday night, ...), and says "run" only when a slate
is due:

  * a slate before the Sunday cutoff (Wednesday to Saturday, an early international Sunday game) is due
    EARLY_LEAD_HOURS before its first kickoff;
  * a slate from the cutoff on is due SLATE_LEAD_MIN before its first kickoff (inactives are out about 90
    minutes ahead), so with ticks on the :50 each slate is picked 60 to 90 minutes before kickoff.

It tells the picker how far to go (`until` = the last kickoff of the due slates) so only that slate is picked.
It never runs for a game that has kicked off or already has a pre-kickoff pick, and it stands down for
COOLDOWN_HOURS after any agent run so a failing run cannot repeat every hour. If the schedule cannot be
fetched it says "run" for everything (the picker skips picked games itself), so a gate fault never loses a
slate.

    python agents/slate_gate.py   # prints run=true|false, slate=early|all, until=..., reason=...
"""
from __future__ import annotations

import csv
import io
import os
import sys
import urllib.request
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

SCHEDULE_URL = "https://raw.githubusercontent.com/nflverse/nfldata/master/data/games.csv"
EARLY_LEAD_HOURS = 5      # Wednesday to Saturday games and an early international Sunday game
SLATE_LEAD_MIN = 90       # Sunday 1 p.m. onwards: when inactives are out
SLATE_WINDOW_MIN = 30     # games this close to a slate's first kickoff belong to it
COOLDOWN_HOURS = 2
# Must equal agents.predictor.EARLY_CUTOFF_HOUR_UTC (a test checks it; importing that module needs the SDK).
EARLY_CUTOFF_HOUR_UTC = 16
COLLECTED = Path("collected")
ET = ZoneInfo("America/New_York")


@dataclass(frozen=True)
class Game:
    game_id: str
    season: int
    week: int
    kickoff: datetime  # naive UTC, as everywhere in the database


@dataclass(frozen=True)
class Decision:
    run: bool
    slate: str
    reason: str
    until: datetime | None = None  # pick only games kicking off at or before this (naive UTC)


def parse_schedule(text: str, now: datetime) -> list[Game]:
    """Games from the nflverse schedule file; gameday and gametime are US Eastern."""
    games = []
    for row in csv.DictReader(io.StringIO(text)):
        if row.get("game_type") not in (None, "", "REG") or not row.get("gametime") or not row.get("gameday"):
            continue
        local = datetime.fromisoformat(f"{row['gameday']}T{row['gametime']}").replace(tzinfo=ET)
        kickoff = local.astimezone(UTC).replace(tzinfo=None)
        if abs((kickoff - now).days) > 40:
            continue
        games.append(Game(row["game_id"], int(row["season"]), int(row["week"]), kickoff))
    return games


def early_cutoff(kickoffs: list[datetime]) -> datetime:
    """Same rule as agents.predictor.early_cutoff: the Sunday on or after the first kickoff."""
    first = min(kickoffs)
    sunday = first.date() + timedelta(days=(6 - first.weekday()) % 7)
    return datetime(sunday.year, sunday.month, sunday.day, EARLY_CUTOFF_HOUR_UTC)


def picked_before_kickoff(predictions_csv: Path) -> set[str]:
    if not predictions_csv.exists():
        return set()
    with predictions_csv.open(newline="", encoding="utf-8") as f:
        return {r["game_id"] for r in csv.DictReader(f)
                if r.get("is_synthetic") != "true" and r["created_at"] < r["kickoff"]}


def last_agent_run(runs_csv: Path) -> datetime | None:
    if not runs_csv.exists():
        return None
    with runs_csv.open(newline="", encoding="utf-8") as f:
        starts = [r["started_at"] for r in csv.DictReader(f) if r.get("is_synthetic") != "true" and r.get("started_at")]
    return datetime.fromisoformat(max(starts)) if starts else None


def kickoff_slates(games: list[Game]) -> list[list[Game]]:
    """Games grouped by kickoff: a game within SLATE_WINDOW_MIN of the first kickoff of the current group
    joins it, otherwise it starts the next one."""
    slates: list[list[Game]] = []
    for g in sorted(games, key=lambda g: (g.kickoff, g.game_id)):
        if slates and g.kickoff - slates[-1][0].kickoff <= timedelta(minutes=SLATE_WINDOW_MIN):
            slates[-1].append(g)
        else:
            slates.append([g])
    return slates


def decide(
    games: list[Game], picked: set[str], now: datetime, last_run: datetime | None = None,
    early_lead_hours: float = EARLY_LEAD_HOURS, slate_lead_min: float = SLATE_LEAD_MIN,
) -> Decision:
    if last_run and now - last_run < timedelta(hours=COOLDOWN_HOURS):
        return Decision(False, "all", f"an agent run started {last_run:%Y-%m-%d %H:%M} UTC, inside the "
                                      f"{COOLDOWN_HOURS} h cooldown")
    open_games = [g for g in games if g.kickoff > now]
    if not open_games:
        return Decision(False, "all", "no game left to kick off")
    # The picker works on the earliest (season, week) that still has a game ahead of it; so does the gate.
    season, week = min((g.season, g.week) for g in open_games)
    week_games = [g for g in games if (g.season, g.week) == (season, week)]
    cutoff = early_cutoff([g.kickoff for g in week_games])

    def due_at(slate: list[Game]) -> datetime:
        first = slate[0].kickoff
        return first - (timedelta(hours=early_lead_hours) if first < cutoff else timedelta(minutes=slate_lead_min))

    waiting = []  # slates with at least one game still to pick, reduced to those games
    for slate in kickoff_slates(week_games):
        todo = [g for g in slate if g.kickoff > now and g.game_id not in picked]
        if todo:
            waiting.append((slate, todo))
    if not waiting:
        return Decision(False, "all", f"week {week}: every game ahead already has its pick")
    due = [(slate, todo) for slate, todo in waiting if now >= due_at(slate)]
    if not due:
        slate, todo = min(waiting, key=lambda w: due_at(w[0]))
        return Decision(False, "all", f"week {week}: nothing due yet, next is the {slate[0].kickoff:%a %H:%M} UTC "
                                      f"slate ({len(todo)} game(s)) at {due_at(slate):%a %H:%M} UTC")
    until = max(g.kickoff for slate, _ in due for g in slate)
    count = sum(len(todo) for _, todo in due)
    names = ", ".join(g.game_id for _, todo in due for g in todo[:2])[:120]
    return Decision(True, "all", f"week {week}: {count} game(s) due, kickoffs up to {until:%a %H:%M} UTC ({names})",
                    until)


def main() -> None:
    now = datetime.now(UTC).replace(tzinfo=None)
    try:
        with urllib.request.urlopen(SCHEDULE_URL, timeout=30) as resp:
            games = parse_schedule(resp.read().decode("utf-8"), now)
        if not games:
            raise ValueError("no games near today in the schedule file")
        d = decide(games, picked_before_kickoff(COLLECTED / "game_predictions.csv"), now,
                   last_agent_run(COLLECTED / "agent_runs.csv"))
    except Exception as exc:  # noqa: BLE001 - fail open: run, and let the picker's own rules decide
        d = Decision(True, "all", f"gate error ({type(exc).__name__}: {exc}); running anyway")
    print(f"gate: {d.reason}", file=sys.stderr)
    lines = [f"run={'true' if d.run else 'false'}", f"slate={d.slate}",
             f"until={d.until.isoformat(timespec='minutes') if d.until else ''}", f"reason={d.reason}"]
    print("\n".join(lines))
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
