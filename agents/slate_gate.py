"""Decide whether the weekly picker should run right now (the "auto" slate of the Weekly picks workflow).

An outside scheduler starts the workflow every hour. This gate, standard library only so it runs before any
install, looks at the week's kickoffs and says "run" only when a game is due:

  * a game before the Sunday inactives cutoff (Wednesday, Thursday, Friday, Saturday, an early Sunday game)
    is due LEAD_HOURS before its kickoff;
  * every game from the cutoff on (the 1 p.m., late and Sunday/Monday night games) is due once the Sunday
    inactives are out (the cutoff plus INACTIVES_WAIT_MIN), as the Sunday run always did.

It never runs for a game that has kicked off or already has a pre-kickoff pick, and it stands down for
COOLDOWN_HOURS after any agent run so a failing run cannot repeat every hour. If the schedule cannot be
fetched it says "run" (the picker skips picked games itself), so a gate fault never loses a slate.

    python agents/slate_gate.py            # prints run=true|false, slate=early|all, reason=...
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
LEAD_HOURS = 5
INACTIVES_WAIT_MIN = 45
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


def decide(
    games: list[Game], picked: set[str], now: datetime, last_run: datetime | None = None,
    lead_hours: float = LEAD_HOURS,
) -> Decision:
    if last_run and now - last_run < timedelta(hours=COOLDOWN_HOURS):
        return Decision(False, "early", f"an agent run started {last_run:%Y-%m-%d %H:%M} UTC, inside the "
                                        f"{COOLDOWN_HOURS} h cooldown")
    open_games = [g for g in games if g.kickoff > now]
    if not open_games:
        return Decision(False, "early", "no game left to kick off")
    # The picker works on the earliest (season, week) that still has a game ahead of it; so does the gate.
    season, week = min((g.season, g.week) for g in open_games)
    week_games = [g for g in games if (g.season, g.week) == (season, week)]
    cutoff = early_cutoff([g.kickoff for g in week_games])
    late_due = cutoff + timedelta(minutes=INACTIVES_WAIT_MIN)
    waiting = [g for g in open_games if (g.season, g.week) == (season, week) and g.game_id not in picked]
    if not waiting:
        return Decision(False, "early", f"week {week}: every game ahead already has its pick")

    def is_late(g: Game) -> bool:
        return g.kickoff >= cutoff

    def due_at(g: Game) -> datetime:
        return late_due if is_late(g) else g.kickoff - timedelta(hours=lead_hours)

    due = [g for g in waiting if now >= due_at(g)]
    if not due:
        nxt = min(waiting, key=due_at)
        return Decision(False, "early", f"week {week}: nothing due yet, next is {nxt.game_id} "
                                        f"at {due_at(nxt):%a %H:%M} UTC")
    slate = "all" if any(is_late(g) for g in due) else "early"
    names = ", ".join(g.game_id for g in due[:4]) + (" ..." if len(due) > 4 else "")
    return Decision(True, slate, f"week {week}: {len(due)} game(s) due ({names}); slate {slate}")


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
    lines = [f"run={'true' if d.run else 'false'}", f"slate={d.slate}", f"reason={d.reason}"]
    print("\n".join(lines))
    if out := os.environ.get("GITHUB_OUTPUT"):
        with open(out, "a", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")


if __name__ == "__main__":
    main()
