"""The hourly gate of the Weekly picks workflow: when is a game due."""
from datetime import datetime

from agents import slate_gate as g
from agents.slate_gate import Game, decide, parse_schedule

# Week 12 of 2026 (kickoffs in UTC): a Wednesday game, a Thursday game, the Sunday slates, Monday night.
WED = Game("2026_12_GB_LA", 2026, 12, datetime(2026, 11, 26, 1, 0))        # Wed 25 Nov 8:00 pm ET
THU = Game("2026_12_KC_BUF", 2026, 12, datetime(2026, 11, 26, 21, 30))
SUN1 = Game("2026_12_CAR_TB", 2026, 12, datetime(2026, 11, 29, 18, 0))     # 1 p.m. ET
SUN1B = Game("2026_12_A_B", 2026, 12, datetime(2026, 11, 29, 18, 0))
SUN4 = Game("2026_12_C_D", 2026, 12, datetime(2026, 11, 29, 21, 5))        # 4:05 p.m. ET
SUN4B = Game("2026_12_E_F", 2026, 12, datetime(2026, 11, 29, 21, 25))      # 4:25 p.m. ET, same slate
SUN_NIGHT = Game("2026_12_X_Y", 2026, 12, datetime(2026, 11, 30, 1, 20))
MON_NIGHT = Game("2026_12_M_N", 2026, 12, datetime(2026, 12, 1, 1, 15))
WEEK = [WED, THU, SUN1, SUN1B, SUN4, SUN4B, SUN_NIGHT, MON_NIGHT]
EARLY = {WED.game_id, THU.game_id}


def test_wednesday_game_is_due_five_hours_before_kickoff():
    assert not decide(WEEK, set(), datetime(2026, 11, 25, 19, 59)).run
    d = decide(WEEK, set(), datetime(2026, 11, 25, 20, 0))
    assert d.run and d.until == WED.kickoff and "GB_LA" in d.reason  # only the Wednesday slate


def test_each_sunday_and_monday_slate_is_due_90_minutes_before_its_first_kickoff():
    picked = set(EARLY)
    assert not decide(WEEK, picked, datetime(2026, 11, 29, 16, 29)).run
    d = decide(WEEK, picked, datetime(2026, 11, 29, 16, 30))  # 1 p.m. slate: inactives are out
    assert d.run and d.until == SUN1.kickoff
    picked |= {SUN1.game_id, SUN1B.game_id}
    assert not decide(WEEK, picked, datetime(2026, 11, 29, 19, 34)).run
    d = decide(WEEK, picked, datetime(2026, 11, 29, 19, 35))  # the 4:05 and 4:25 games are one slate
    assert d.run and d.until == SUN4B.kickoff and "2 game" in d.reason
    picked |= {SUN4.game_id, SUN4B.game_id}
    assert not decide(WEEK, picked, datetime(2026, 11, 29, 23, 49)).run
    d = decide(WEEK, picked, datetime(2026, 11, 29, 23, 50))  # Sunday night
    assert d.run and d.until == SUN_NIGHT.kickoff
    picked.add(SUN_NIGHT.game_id)
    assert not decide(WEEK, picked, datetime(2026, 11, 30, 12, 0)).run
    d = decide(WEEK, picked, datetime(2026, 12, 1, 0, 0))  # Monday night, 75 minutes ahead
    assert d.run and d.until == MON_NIGHT.kickoff


def test_a_late_tick_still_picks_before_kickoff_and_a_started_slate_is_never_picked():
    d = decide(WEEK, EARLY, datetime(2026, 11, 29, 17, 50))  # the 16:50 tick was lost: 10 minutes to go
    assert d.run and d.until == SUN1.kickoff
    d = decide(WEEK, EARLY, datetime(2026, 11, 29, 19, 50))  # the 1 p.m. games are under way: skipped for good
    assert d.run and d.until == SUN4B.kickoff and "2 game" in d.reason and "CAR_TB" not in d.reason


def test_a_missed_wednesday_game_is_not_picked_after_kickoff_and_thursday_is_next():
    d = decide(WEEK, set(), datetime(2026, 11, 26, 16, 30))  # Wed game is over; Thursday is due at 16:30
    assert d.run and "GB_LA" not in d.reason and d.until == THU.kickoff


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
    assert not decide([*WEEK, nxt], {x.game_id for x in WEEK}, datetime(2026, 11, 29, 12, 0)).run


def test_christmas_friday_games_are_early_slates_five_hours_ahead():
    fri = Game("2026_16_GB_CHI", 2026, 16, datetime(2026, 12, 25, 18, 0))
    fri2 = Game("2026_16_BUF_DEN", 2026, 16, datetime(2026, 12, 25, 21, 30))
    sun = Game("2026_16_S_T", 2026, 16, datetime(2026, 12, 27, 18, 0))
    assert not decide([fri, fri2, sun], set(), datetime(2026, 12, 25, 12, 59)).run
    d = decide([fri, fri2, sun], set(), datetime(2026, 12, 25, 13, 0))
    assert d.run and d.until == fri.kickoff  # not the 4:30 game yet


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
