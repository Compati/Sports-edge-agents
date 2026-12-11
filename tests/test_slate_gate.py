"""The hourly gate of the Weekly picks workflow: when is a game due."""
from datetime import datetime

from agents import slate_gate as g
from agents.slate_gate import Game, decide, parse_schedule

# Thanksgiving week 2026 (kickoffs in UTC): a Wednesday game, Thursday games, Sunday games, Monday night.
WED = Game("2026_12_GB_LA", 2026, 12, datetime(2026, 11, 26, 1, 0))        # Wed 25 Nov 8:00 pm ET
THU = Game("2026_12_KC_BUF", 2026, 12, datetime(2026, 11, 26, 21, 30))
SUN1 = Game("2026_12_CAR_TB", 2026, 12, datetime(2026, 11, 29, 18, 0))     # 1 p.m. ET
SUN_NIGHT = Game("2026_12_X_Y", 2026, 12, datetime(2026, 11, 30, 1, 20))
WEEK = [WED, THU, SUN1, SUN_NIGHT]


def test_wednesday_game_is_due_five_hours_before_kickoff():
    assert not decide(WEEK, set(), datetime(2026, 11, 25, 19, 59)).run
    d = decide(WEEK, set(), datetime(2026, 11, 25, 20, 0))
    assert d.run and d.slate == "early" and "GB_LA" in d.reason


def test_after_the_early_pick_nothing_runs_until_sunday_inactives():
    picked = {WED.game_id, THU.game_id}
    assert not decide(WEEK, picked, datetime(2026, 11, 26, 12, 0)).run
    assert not decide(WEEK, picked, datetime(2026, 11, 29, 16, 44)).run
    d = decide(WEEK, picked, datetime(2026, 11, 29, 16, 45))
    assert d.run and d.slate == "all"  # the 1 p.m. and the night game, together


def test_a_missed_wednesday_game_is_not_picked_after_kickoff_and_thursday_is_next():
    d = decide(WEEK, set(), datetime(2026, 11, 26, 16, 30))  # Wed game is over; Thursday is due at 16:30
    assert d.run and "GB_LA" not in d.reason and "KC_BUF" in d.reason


def test_cooldown_after_an_agent_run_stops_an_hourly_retry():
    now = datetime(2026, 11, 25, 21, 0)
    assert not decide(WEEK, set(), now, last_run=datetime(2026, 11, 25, 20, 10)).run
    assert decide(WEEK, set(), now, last_run=datetime(2026, 11, 25, 18, 0)).run


def test_nothing_left_and_everything_picked():
    assert not decide(WEEK, set(), datetime(2026, 12, 2, 0, 0)).run
    assert "already has its pick" in decide(WEEK, {x.game_id for x in WEEK}, datetime(2026, 11, 25, 21, 0)).reason


def test_next_week_waits_for_this_weeks_games_to_kick_off():
    nxt = Game("2026_13_A_B", 2026, 13, datetime(2026, 12, 4, 1, 15))
    # Monday night of week 12 still ahead: the gate works on week 12 only (as the picker does)
    assert not decide([*WEEK, nxt], {WED.game_id, THU.game_id}, datetime(2026, 11, 29, 12, 0)).run


def test_christmas_friday_game_is_due_before_the_early_cutoff_week():
    fri = Game("2026_16_GB_CHI", 2026, 16, datetime(2026, 12, 25, 18, 0))
    sun = Game("2026_16_S_T", 2026, 16, datetime(2026, 12, 27, 18, 0))
    assert not decide([fri, sun], set(), datetime(2026, 12, 25, 12, 59)).run
    d = decide([fri, sun], set(), datetime(2026, 12, 25, 13, 0))
    assert d.run and d.slate == "early"


def test_parse_schedule_converts_eastern_to_utc_and_skips_far_games():
    text = ("game_id,season,week,game_type,gameday,gametime\n"
            "2026_12_GB_LA,2026,12,REG,2026-11-25,20:00\n"
            "2026_01_A_B,2026,1,REG,2026-09-09,20:20\n")
    games = parse_schedule(text, datetime(2026, 11, 25, 0, 0))
    assert games == [Game("2026_12_GB_LA", 2026, 12, datetime(2026, 11, 26, 1, 0))]


def test_cutoff_matches_the_picker():
    from agents import predictor
    assert g.EARLY_CUTOFF_HOUR_UTC == predictor.EARLY_CUTOFF_HOUR_UTC
    ks = [WED.kickoff, SUN1.kickoff]
    assert g.early_cutoff(ks) == predictor.early_cutoff(ks)
