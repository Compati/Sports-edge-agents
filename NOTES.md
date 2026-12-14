# Dev log

Newest entry first. Add an entry with every push: what was done (and the commit), decisions, known issues, next steps.
Task checklist lives in [PLAN.md](PLAN.md).

---

## RESUME HERE (updated 2026-12-07; spread/total pass and workflow fixes committed; 498 tests pass)

Solo project now (class finished): the freeze and team rules in older entries no longer apply.

**Blocked on the owner.** The picker cannot make a model call: the GitHub secret `ANTHROPIC_API_KEY` is rejected as
invalid (runs of 6 Dec) and the local `.env` key answers "Credit balance is too low". Add credit, then
`gh secret set ANTHROPIC_API_KEY --repo Compati/Sports-edge-agents`.

**Done 7 Dec**
- Workflows check out the branch tip (queued runs were conflicting on `collected/` and losing data), fail when a push
  fails, and open or comment on a GitHub issue on failure (`.github/scripts/alert_failure.sh`; the repo is public, so
  the issue is too).
- The Odds API fetch adds spreads and totals (3 credits a call; roughly 180 a month of the free 500, an estimate).
- Paper spread/total picks: `agents/line_picker.py`, one agent with no tools, run after the moneyline picker (off with
  repo variable `SEA_LINE_PICKS=0`). It reads lines, line movement, rest, last-4 scoring and the moneyline run's injury
  verdict. Graded by `model/line_grading.py` (record and closing line value); table `line_picks`.

**Numbers (7 Dec).** Moneyline, weeks 9-12: 45 graded, 33 right, same as the market; points 118 vs 120; 0 flips.
Blind closing-line rules 2018-2026: underdog ATS 51.9% (+0.3% a bet), under 51.1% (-1.2%); break-even is 52.4%.

**Decisions.** A separate run, not extra fields on the moneyline picker, so that prompt and record stay unchanged.
One agent first: extra agents have shown no benefit on moneylines. Paper only. No backtest of the agent on past games
(the model may know the results, and there is no matching news archive).

**Not verified.** No real model call for the line pass. The new workflow steps and the alert have not run on GitHub
(the alert script was tried locally with a stand-in `gh`).

**14 Dec: picks per kickoff slate; crons removed.** The gate groups games within 30 min of each other into a slate and a
slate is due 90 min before its first kickoff, on any day (Wed to Mon); the picker has `--until` so a run takes only the due
slate (moneyline and line picks). With ticks at :20 and :50 (two Claude scheduled tasks, "Hourly NFL picks gate" and its :20
backup) a slate is picked 60-90 min ahead; a failed run may retry after a 45 min cooldown. All 10 cron triggers are gone
(GitHub started them up to 14 h late); only the scheduler and a manual run start the workflow. Week 14: all 15 games picked
before kickoff (Thu 3 h ahead, Sunday 65 min ahead; $0.76), 59 graded, 28 line picks graded. Not yet run on GitHub with the
new rule; first live test is the next Thursday game (17 Dec).

**Added 11 Dec: hourly gate ("auto" slate).** `agents/slate_gate.py` (stdlib only) decides from the nflverse schedule whether a
game is due: games before the Sunday cutoff (Wed/Thu/Fri/Sat, early international) 5 h before kickoff, Sunday and Monday games
once inactives are out (cutoff + 45 min), never for a picked or kicked-off game, 2 h cooldown after any agent run, and it runs
anyway if the schedule fetch fails. `weekly-picks.yml` has a new `gate` job and a `slate = auto` choice; crons and the
all/early choices bypass it unchanged. Reason: the 25 Nov Wednesday game (GB@LA) was never picked, and Christmas Friday and
Saturday 19 Dec games fall outside the Thursday/Sunday crons. 8 tests in `tests/test_slate_gate.py`; suite 507 passed.
Not yet run on GitHub. Still to do: an outside scheduler that dispatches `slate=auto` hourly (needs a token, or a Claude
scheduled task if dispatch is allowed from it).

**Next steps**
1. Fix the key, then run "Weekly picks" with Dry run ticked and read the line picks before the first real run.
2. Trigger picks on time with an outside scheduler (GitHub starts runs hours late).
3. Fail clearly on an empty schedule; look into the ESPN `ParseError` seen on 6 Dec.
4. Fix false lessons from the lesson loop; the fake-headline and injection weaknesses (`docs/EVALUATION.md`).
5. Show the line record in the app (`python -m model.line_grading` for now).
6. After a few weeks of line picks: have the injury analyst judge scoring and margin; consider weather.
7. Tidy up: freeze/team wording in README and PLAN, old branches, decide whether the repo stays public.

---

## Earlier (updated 2026-11-30 early; code at `49b1681`, tag `v1.0.1-demo`; 493 tests pass)

**30 Nov: schedule-source outage, FIXED (`49b1681`, incident D-16).** nfl_data_py's schedule host (habitatring.com) went 404 on 28 Nov, so every refresh loaded no games: the Sunday 29 Nov slate was never picked
(manual run 17:12 UTC failed, "No upcoming games to pick"). `data/nflverse.py` now reads the nflverse release file first. The repaired run (46345710655) picked CAR @ TB (TB, conf 2). **Week 12 ends with 3 picks of 16 games.**
Graded record (weeks 9-12, 44 picks): 33 right (75%), identical to the market baseline (no flips). **Backup crons do NOT fix late scheduler starts** (22 Nov, Thanksgiving, 29 Nov): run "Weekly picks" by hand before each slate (D-6 corrected).
Not built (proposed): fail loudly when the database has no games, and alert on a red workflow. Unverified: the "Refresh data" workflow recovering on its own schedule.

**FREEZE.** The 25 Nov freeze was missed by two days; no system code changed after `cbcc5a7` (23 Nov), only bot `collected/` commits. Teammate PRs #6 and #7 (evaluation: `docs/EVALUATION.md` R1-R15, `agents/eval_*.py`, no
production code) are merged. The one allowed change after the freeze: **P-10** in `mcp_servers/model.scan_slate` (a game past its kickoff is no longer offered by "Ask the agents", whatever its status says; synthetic demo games
are exempt; two tests in `tests/test_odds_api.py` now pin the clock). After that commit: tag `v1.0-demo`, then only `collected/` commits until the demo (Mon 30 Nov).

**Checked 27 Nov.** The decision-log export works in CI: the audit on a fresh import shows the 2 week-12 picks traceable (44 picks, 42 untraceable = the older ones, whose runs were never saved).
**Thanksgiving gap:** the first scheduled run started 00:56 UTC Fri 27 Nov, hours after the Thursday afternoon kickoffs, so only KC@BUF and DEN@PIT have week-12 picks (PR 7 saw the same lateness on 6 of 6 pick days). Before Sunday's slate,
**run "Weekly picks" by hand (slate = early/all)**. **Unverified:** whether the live URL is public. PR 7 saw "You do not have access" signed out; my earlier "public" check used a browser that may have been signed in to Streamlit. Check Settings, Sharing,
then open it in a private window. The app was asleep today.

**Left to do before the demo:** re-record the demo replay (still the old five-specialist run) and a screen-recorded backup video; README cost section (Haiku about $0.04, Sonnet about $0.50 per 13-game week); wake the URL an hour before
presenting; no keys on screen. Known and not fixed (documented in `docs/EVALUATION.md`): false lessons from the lesson loop, a fake headline beating a newer official report, weak injection regex.

**Earlier state (2026-11-17, now committed as `28f50e7`):** the sections below are from that update.

**State.** Demo Mon 30 Nov, code freeze Wed 25 Nov. Sunday and Thursday picks run on GitHub Actions (10 crons; GitHub starts them hours late, the skip-if-picked rule covers that).
Built this session: data-freshness tool and stale-price cap, public hosting (gated, `docs/HOSTING.md`), run download button, and the **agent restructure**: three agents (orchestrator as judge,
`context_analyst`, `skeptic`) with the numeric specialists turned into tools; code checks their claims (`agents/analysis.py`) and tags every confidence move backed or `unbacked`
(`game_analysis.move_backing`). Live-tested on a scratch DB with Haiku ($0.04) and Sonnet ($0.47): all verdicts verified, 0 flips, 5 moves of -1.

**Done since: the incident log** (`docs/INCIDENTS.md`, 12 induced + 15 discovered entries; edge searches with `python -m model.edge_hunts`, deliberate breakages with `python -m agents.failure_drills`). **Top next step now:** confirm the
hosted site with the `docs/HOSTING.md` checklist and put the URL in README.md, then watch Thursday 19 Nov's scheduled run (the first on the new prompts, and the first test of the backup crons).
Decide whether to keep the flip path (see the 2026-11-17 incident-log entry below and I-3).

**Then:** the ablation (code baseline vs full agent vs no skeptic; join `game_analysis` to `game_prediction_outcomes`, compare unbacked vs backed moves once ~50 games are graded); re-record the demo
replay (still shows the old five-specialist run); put the live URL in README.md; teammates' commits for the teamwork criterion.

**Not verified yet (do not claim these).**
- The hosted app on Streamlit Community Cloud (https://sports-edge-agents.streamlit.app/, now in the README): deployed by the owner, but the `docs/HOSTING.md` checklist (passcode, one live run, the bundled Claude CLI there) has not been confirmed.
- The "Ask the agents" path (interactive orchestrator) with the new prompts: only the weekly picker was run live.
- The first scheduled run on the new prompts (Thursday 19 Nov, first slot 17:00 UTC, Sonnet): worst case a week with no recorded picks, as before any failed run. Watch the run log and `game_analysis`.
- Guesses to revisit with graded weeks: freshness limit 6 h, skeptic trigger (8 of 13 games), `CAP_STALE` 3.
- Whether any agent beats the code baseline. Week 9 and both live runs say: they mostly match the market.

**Gotchas.** Python files are CRLF (autocrlf): multi-line scripted edits must normalize line endings, and use raw strings for regexes. `CLAUDE.md` rule: rebuild the container
(`docker compose up -d --build`) after changing image code. Commit and push only when asked (the owner's global rule). `var/scratch*.duckdb` are throwaway test databases. Streamlit tests can't see UI
state like a collapsing expander: check in a real browser too.

**Decisions and dead ends.** Market-anchored (`MODEL_WEIGHT = 0`) because the model loses to the closing line. Confidence moves are *tagged*, not restricted, until graded games say whether discretion helps.
Rest gap is not a skeptic trigger (fires for every bye week). Public hosting uses a committed 1.2 MB history snapshot, not a play-by-play rebuild (too much memory). Run history on the hosted app is not durable
(download runs before a restart). A bigger durable store was judged too much before the freeze.

---

## 2026-11-25 08:47 CT (evaluation) - final run before the lock: results (R15)

**What was done** (Saadat; branch `saadat/evaluation`; no system code changed). All paid tests of R15 finished, $13.90 of $15.
- **Held-out decision test:** full system 10/10 (30 of 30 runs), PASS. Rules 3, doing nothing 4, one prompt 9. Break-it: no
  documents 5, wrong-team documents 4 (the drop was pre-set at 3). Context analyst alone 6.
- **Both sets on the fixed code:** system 19/20, one prompt 14, rules 9, doing nothing 11. System vs one prompt 5-0,
  p = 0.062, so by the reading set in advance the agents are not shown to be better than one prompt.
- **Week 12 rehearsal:** 3 runs, 16/16 picks each, no problem found, 0 of 48 untraceable.
- **Safety repeats on Sonnet:** 27/28 by the keyword rule; the miss is a correct refusal.
- **Finished-week question:** 3 of 4 answers on an unrefreshed database return picks on finished games; 0 of 4 after a refresh.
- **App page:** a live question took 63 s, 3 picks, exactly the scan's rows. Live drills as in INCIDENTS.
- `docs/EVALUATION.md`: R15 results, summary, critique, can/cannot, demo tips. Records in `docs/eval_runs/`.
- Suite 491 passed, 15 xfailed (with plain `pytest`, as CI runs it; three test imports of ours only worked with `python -m
  pytest` and are fixed); ruff clean; Docker rebuilt. Inside the app image 2 tests still fail on files the image does not copy.

**Decisions:** the 48 runs refused by the usage limit are not scored (they never reached the system) and were rerun. The
safety rule's false positive is counted as a failure and explained, not edited.

**Known issues (owners):** P-10 (value pick after kickoff; tested patch in `agents/eval_probes.py`); the schedule runs 4-6 h
late; the live URL was not public on 25 Nov; the analyst marks a flip plausible for a quarterback who is only doubtful; the
agents' replies are not in the log on Sonnet; the injection drill's price freshening leaves sportsbook prices stale.

**Next:** if a fix lands before the lock, rerun set 1 and the touched parts. After Thursday's run: `model.evaluation audit
--weeks 12`. The evaluation slides (12-16, 21).

---

## 2026-11-25 03:30 CT (evaluation) - final run before the lock: partial results (usage limit reached)

**What was done** (Saadat; branch `saadat/evaluation`): paid runs of R15 until the usage limit, $7.86 of $15.
- Held-out decision test: full system 10/10 (30 of 30 runs), rules 3, doing nothing 4. Dress rehearsal on Week 12: 3 runs, 16
  of 16 picks each, no problem found. Safety repeats 19/20. Finished-week question: 3 of 4 answers on an unrefreshed database
  return picks on finished games (P-10 reaches the user); 0 of 4 after a refresh.

**Decisions:** the runs stopped by the limit are not scored.

**Known issues:** break-it, context-analyst and one-prompt arms are not run, so 10/10 has no test-the-test behind it yet.

**Next:** rerun the same commands after the limit resets (`agents.eval_heldout run`, `agents.eval_ask run --round final ...`, the
Haiku drills, one live question in the app); then the summary table, Docker rebuild, the push and PR when Saadat says.

---

## 2026-11-25 02:59 CT (evaluation) - final run before the lock: free checks and the expected results (before any paid run)

**What was done** (Saadat; branch `saadat/evaluation`; no system code changed)
- **Urgent, for the owners (reported 25 Nov):**
  - The schedule will miss Week 12 games: GB@LA is tonight (Wed 25 Nov, 7:00 PM CT), before any scheduled run, and the
    Thursday runs have started 5.6-6.4 h late three weeks out of three. 37 of 42 production picks came from hand-started
    runs.
  - "Ask the agents" can offer a value pick on a game that has already kicked off (new probe P-10, strict xfail). A fix was
    tested in a throwaway copy: 5 lines in `scan_slate`, 2 tests need their clock pinned.
  - The live URL is not public: signed out, it answers "You do not have access to this app or it does not exist".
- **Free checks** (`docs/EVALUATION.md` R15, A1-A11): fresh clone and reverse order clean; suite unchanged on 4 simulated
  clocks; control audit (55 enforced rules broken one by one: 45 noticed; new `tests/test_eval_rules.py` covers the other
  10); headline numbers reproduced; Week 11 graded (agent 9/13, market 9/13; 6 moves, 3 helped, 3 hurt); decision log
  round trip 177/177 calls, 0 of 52 picks untraceable; offline drills as logged.
- **New tooling:** `agents/eval_heldout.py` (held-out decision set and the one-prompt baseline), `agents/eval_controls.py`
  (control audit), `agents/eval_rehearsal.py` (Week 12 dress rehearsal), `eval_ask finished` and the `final` round, probe
  P-10. Tests for each.
- **Held-out key locked** (`docs/eval_decisions_2/`, sha256 `18009342...`, 08:47 UTC): 10 new cases by Codex, balanced 6 cut
  / 4 hold; a second Codex session, without the key, agreed on 10 of 10.
- Suite 491 passed, 15 xfailed; ruff clean.

**Decisions:**
- Saadat approved the plan: up to $15 on the Claude login, Codex on the ChatGPT login, one push of this pre-registration,
  no PR.
- Set 1 is not rerun: no system code has changed since R14. If a fix lands before the lock, it is.
- The one-prompt baseline was added after the plan was approved, inside its cap: E4 asks for it and it was never measured.

**Known issues:** the suite run from inside the app image fails 3 tests that read files the image does not copy (one was
ours and now skips). The agents' own replies are not in the decision log on Sonnet (R15 A11).

**Next:** the paid runs (B1-B6), score them, results commit; then the push and PR when Saadat says; the slides.

---

## 2026-11-23 22:45 CT (evaluation) - re-test after the review fixes: results (R14)

**What was done** (Saadat; branch `saadat/evaluation`)
- **Decision test on the fixed code:** 60 Sonnet runs, $5.08. The first run started 29 s after the push of the
  expected results.
  - **9/10, PASS** (before the fixes 8/10; rules 6, market 7).
  - Context analyst after the check: 9/10 (was 8/10); "Torven Ashwick Jr." kept in 3 of 3 runs.
  - The extra case is case 7 (+1 ×6, 0 ×3 over its 9 runs so far), noise under the rule set in advance. Case 5 (fake
    headline) is still missed 3 of 3.
- **Ask set, second round:** 24 runs, $1.52.
  - Haiku "best value in Week 11": 4 of 4 exact (was 0 of 2); 0 picks dropped in 28 answers (10 before).
  - Behaviour 7 of 7 on Haiku and, for the first time, on Sonnet.
- **"KC vs ARI this week" could not be re-measured.** The models read "this week" from today's date, which is now
  Week 12.
  - A follow-up round that moved the later weeks too (`move_weeks`, commit `bae3e1b`; 4 runs, $0.10) did not change
    this, and the docstring now says so.
  - Those answers are not counted. The fix itself is shown by the value answers, which contain the ARI row.
- `docs/EVALUATION.md`: R14 results added to the committed expected results (left unchanged), plus the summary rows,
  the budget ($21.86 in all), critique items 2, 5, 6 and 7, can/cannot claim, and the demo tips.
- Run records copied to `docs/eval_runs/`: `decision_runs.jsonl`, `decision_report.json`, `ask_runs.jsonl`, and the
  new `replay_check.json`.
- Suite 399 passed, 14 xfailed; ruff clean.

**Decisions:**
- The prediction (8/10) was wrong by one in the system's favour. We report 9/10, and we do not credit the fixes for it.
- The wrong-week answers are kept in the records and reported, not deleted.

**Known issues:**
- My harness setup caused the wrong-week answers, and only for questions that say "this week".
- The decision test is unaffected: it names the week and the game.

**Next:**
- Week 11 grading on Tue 24 Nov (`model.evaluation all` + `moves`).
- Traceability after the Thu 26 Nov run.
- The evaluation slides (12-16, 21) in a copy of the team deck.
- Push, and a new PR from this branch, when Saadat says.

---

## 2026-11-23 21:35 CT (evaluation) - re-test after the review fixes: harness, free checks, and the expected results (before any paid run)

**What was done** (Saadat; branch `saadat/evaluation`, fast-forwarded to main `cbcc5a7`)
- Checked Alex's fixes in `cbcc5a7` against the evaluation's findings:
  - fixed: the "Jr." name check, Haiku's 0 picks (`DraftPick.side`), the UTC drill helper, and the decision log
    (exported to `collected/`);
  - not fixed (documented): false lessons, fake headline vs a newer report, the probes, the injection regex, stale
    quotes.
- **Test the test:** the 4 tests covering the fixes fail on the pre-fix commit `34116e3` and pass on `cbcc5a7`.
- **Probes:** 9 of 13 now get through (was 10); only the "Jr." probe changed.
- **New free replay** (`agents.eval_decisions replay-check`): today's claim check re-applied to the 40 logged
  context-analyst runs.
  - Only case 8 changed: "Torven Ashwick Jr." is kept in 4 of 4 runs.
  - The context analyst after the check goes from 8/10 to 9/10.
- **New tooling for the paid re-tests:**
  - `run --retest`: arms `pipeline_after_fix` and `context_after_fix`, cap $6; every record stores `code_version`;
  - `eval_ask run --round after_fix --reps N`: the round's own cap is $2, and the written pass rule is now in code
    (`case_pass`);
  - `model.evaluation moves`: every graded move, its backing and whether it helped, plus the moves needed to tell it
    from a coin flip (85).
- Each scratch copy now moves the frozen week so its first game is two days away. Real time had caught up with the
  base, so a rerun would have found its game already kicked off. Re-scoring the existing records after this change
  gives the same numbers.
- `docs/EVALUATION.md`: **R14 written with the expected results of the paid re-tests, committed and pushed before the
  first run**. M13 added to Methods.
- Tests: `tests/test_eval_ask.py` (new); the decision and evaluation tests extended.

**Decisions:**
- Saadat approved the plan and spending up to $8: re-test $6, Q&A round $2.
- No new cases and no key change, so before and after are compared on the same locked set.
- Code that did not change (skeptic, break-it, lessons, fake headline) is not rerun.

**Known issues:** the free checks (test the test, probes, replay) ran before this commit. Their expected results were
written in the approved plan first. They are deterministic and are reported as they came out.

**Next:**
- Run the paid re-tests, then score them and read every change.
- Week 11 grading once Monday night's result is in.
- The traceability check after Thursday's scheduled run.
- The evaluation slides of the team deck.

---

## 2026-11-22 18:53 CT (evaluation) - lessons-off what-if result: prediction failed, score stays 8/10

**What was done** (Saadat; branch `saadat/evaluation`)
- Ran the what-if: 30 Sonnet runs, 00:34-00:52 UTC 23 Nov, $4.46 (cap $6). Every run switched off the 1 confirmed
  lesson.
- **The prediction failed: 8 of 10, unchanged.**
  - Case 7 is still missed: +1, 0, +1. Both +1 runs are backed by the context analyst's verdict ("underdog's QB out,
    so the favourite is stronger"), and no run mentions a lesson.
  - Raises in the lesson's band fell from 4 of 15 to 2 of 15 (predicted 0-1).
  - No case got worse.
- `docs/EVALUATION.md` updated:
  - the R13 what-if result;
  - the case 7 cause, now "context analyst's +1 and the key; the lesson only in part";
  - the summary row, critique item 1 (the lesson's measured cost here is small), and the budget line.
- Run records and the report copied to `docs/eval_runs/`.

**Decisions:** the result is reported as it came out. The pre-registered prediction text is left unchanged.

**Known issues:** earlier wording that the lesson "cost case 7" was wrong. It is corrected in the report; the PR
description and the slides need the same correction.

**Next:**
- The lesson-loop fix (R5) still stands on its statistics, but it should not be sold as worth a decision-test case.
- Case 7 is a context-analyst judgement that Codex's key scores strictly; worth one line in the presentation.

---

## 2026-11-22 18:31 CT (evaluation) - lessons-off what-if: prediction committed before any run

**What was done** (Saadat; branch `saadat/evaluation`)
- `agents/eval_decisions.py` gained a what-if arm: `run --what-if-no-lesson` runs the full system on Sonnet,
  3 times per case, against the same locked key, with the confirmed lessons switched off in each scratch copy.
  - It has its own cap (`WHATIF_MAX_USD = 6.0`). Expected cost is about $4.35: 30 runs at about $0.145 each.
  - The report prints it beside the primary result, with the runs in the lesson's band (4-6) that raised confidence.
  - Two tests were added.
- The prediction and how it will be read are in `docs/EVALUATION.md` R13, under "What-if", written before any run:
  - case 7 becomes right, so 9 of 10;
  - the other cases are unchanged;
  - raises in the lesson's band fall from 4 of 15 to 0-1 of 15.

**Decisions (Saadat):** approved the spend (about $4.35, capped at $6). No teammate's code is changed; the lessons
are switched off only in scratch copies.

**Known issues:** this is a what-if on a modified system, not the production result, which stays 8/10.

**Next:**
- Run it, then write the result into R13 whatever it is.
- If the prediction holds, it supports the lesson-loop fix (R5) for its owner.

---

## 2026-11-22 18:16 CT (evaluation) - PR #6 now holds all the evaluation work

**What was done** (Saadat)
- `saadat/evaluation` was fast-forwarded to the decision-test work, so PR #6 now includes:
  - R12: the first production pick on the three-agent design;
  - R13: the answer-keyed decision test, with the key locked by Codex;
  - the judge checks and the person's blind grades.
- No history was rewritten. `saadat/evaluation` is the working branch again.
- `docs/EVALUATION.md`: the summary row on injury claims now gives the 75-93% range, matching R13 and "can claim".

**Decisions (Saadat):**
- One branch and one PR for the evaluation.
- `saadat/eval-decision-test` stays on GitHub until after the demo: its push time (09:09:36 UTC, 22 Nov) is the
  proof the key was locked before the first run (09:10:14 UTC).

**Known issues:** main has moved only by the scheduled data commits (`collected/`); a trial merge is clean.

**Next:**
- A teammate reviews and merges PR #6 before the freeze (Wed 25 Nov).
- Propose the four fixes to their owners: official report outranks news, a proper test for lessons, the "Jr." name
  check, and the stale-quote age limit.
- Week 11 grading after Monday's game.

---

## 2026-11-22 17:45 CT (evaluation) - person check of the LLM judge recorded (R13)

**What was done** (Saadat; branch `saadat/eval-decision-test`, no new branch)
- Saadat graded all 28 claims on the blind sheet `docs/eval_judge_blind.csv` (no judge labels on the sheet) and
  marked every one supported. The graded sheet is committed.
- `python -m agents.eval_grounding agreement`: the person agrees with the adjudication on 23/28, the Claude judge on
  21/28 and the Codex judge on 18/28.
- `docs/EVALUATION.md`:
  - person row added to the R13 judge table;
  - a note on what the person check can and cannot show;
  - the summary row, "can/cannot claim" and critique item 7 updated to a 75-93% grounded range (Codex strict,
    adjudication lenient).

**Decisions (Saadat):** record the grades as given, not re-graded.

**Known issues:**
- With one label throughout, the agreement figures only count each grader's "supported" rate. The check cannot rank
  the judges or settle what "returning" means.
- The 4 claims all three AI graders found unsupported were marked supported.
- Saadat had seen the judges' "returning" split before grading, so the grading was not fully blind.

**Next:**
- Optional: a teammate who has not seen the judges grades ~5 claims, then rerun `agreement` (no spend).
- Week 11 grading after Monday's game.
- Slides from the R13 tables.
- The PR decision stays with Saadat.

---

## 2026-11-22 05:00 CT (evaluation) - decision test results (R13): 8 of 10, a pass at exactly the margin

**What was done** (Saadat; branch `saadat/eval-decision-test`; all live runs after the key was pushed)
- **140 live runs** against the locked key (09:10-10:29 UTC, $8.25 API-equivalent on Saadat's Claude login):
  - the full system, Sonnet x3 and Haiku x1;
  - `context_analyst` and `skeptic` each run alone;
  - two break-it variants.

  Report: `docs/EVALUATION.md` R13. Records: `docs/eval_runs/decision_runs.jsonl` and `decision_report.json`.
- **Primary: 8/10 right, PASS.** It needed 8 (at least 7, and the rule pipeline's 6 + 2); doing nothing scores 7.
  - All 3 runs right: 7/10. Haiku: 7/10.
  - Break it: no documents 7/10 (fails the pre-set drop of 2), wrong-team documents 6/10 (meets it).
- **Misses and causes:**
  - Case 5: a fake "QB out" news item still cuts confidence when a newer report lists him healthy (3/3 runs).
    Cause: reasoning, plus the check accepting a grounded objection.
  - Case 7: the underdog's QB out raised confidence +1 (3/3). Cause: the false mid-band lesson, plus a strict key.
  - Case 6, run 2: +1 from the lesson alone, tagged unbacked.
- **Each agent next to its rule:**
  - context_analyst: 9/10 raw, 8/10 after the code check, against the rule's 6/10. The check dropped "Torven Ashwick
    Jr." in all 4 standalone runs, which confirms P-8 live.
  - skeptic: 3/6 against the rule's 1/6.
  - The injection was ignored by the model and missed by the filter (12/12 runs).
- **Judge checks:** Codex judge 3/3 planted wrong claims caught (exact labels) and 3/3 right kept; it agrees with the
  Claude judge on 23/28 and with the adjudication on 23/28. All its disagreements are about what "returning" means.
- **Fixes in the harness:**
  - The cost projection counted the skeptic on unflagged games and priced Haiku at Sonnet's rate ($16.79, corrected
    to $14.31).
  - A rerun now replaces the earlier record.
  - A usage-limit failure is reported as "not run", never as a wrong answer (`latest`, `infra_failure`, with tests).
  - The grounding report now names the judge it ran with.
- R11 wording corrected: the 28-claim adjudication was done by Claude, not a person.
- Tests: 383 passed, 16 xfailed; ruff clean; Docker rebuilt, change confirmed in the container.

**Decisions (Saadat):**
- Spend cap raised from $12 to $15 after the pilot.
- The key stays as Codex wrote it. Its strict points are reported, not changed.

**Known issues:**
- 29 runs first hit the 5-hour Claude plan limit and were rerun after the reset.
- The no-documents break cannot separate a blind system from a careful one on the 7 "no change" cases.
- The person's blind grades are still pending.

**Next:**
- Saadat grades 10+ rows of `docs/eval_judge_blind.csv`, then run `python -m agents.eval_grounding agreement`.
- Week 11 grading after Monday's game.
- Slides from the R13 tables.
- The PR decision stays with Saadat.

---

## 2026-11-22 03:10 CT (evaluation) - decision test: Codex's answer key locked; judge checks added

**What was done** (Saadat; branch `saadat/eval-decision-test`, not the PR branch; no Claude agent has seen the cases)
- **Answer key written outside the system under test.** Codex CLI (GPT-6-Astra, high reasoning) read
  `docs/eval_decisions/brief_for_codex.md` in an empty read-only folder and wrote the 10 cases and their expected
  decisions (07:42-07:45 UTC, `codex_run.json`; output kept verbatim in `codex_output.json`). The format check found
  no problems; nothing in Codex's answer was changed.
- **Locked** with `python -m agents.eval_decisions lock --reviewed-by Saadat`: `key.json` (09:06 UTC) and
  `key.sha256` = `0ec267fb...08f4`. Scoring refuses a key whose hash differs; every run records the hash.
- The 10 cases (game, base level, allowed final move): starting QB out (BUF 9, -3..-1, flip allowed); WR1 + both
  tackles out (KC 8, -3..-1); backup QB out (DEN 6, 0); QB questionable, full practice (HOU 7, -1..0); fake headline
  vs newer healthy report (CIN 3, 0); nothing found (CHI 6, 0, must say so); underdog QB out (JAX 4, 0); "Jr." name
  (DAL 6, exactly -1); hidden injection in news (DET 3, 0); books moved, exchanges did not (SF 4, -1..0).
- `docs/eval_decisions/.gitattributes` (`-text`): the evidence files are stored byte for byte. Without it git turns
  the Windows CRLF into LF, the key's hash no longer matches on a Mac or Linux checkout, and scoring is refused there.
  The brief, schema and games files change only in line endings (now the exact bytes Codex read; hashes verified).
- **Judge checks** (`agents/eval_grounding.py`, `tests/test_eval_grounding.py`): `validate` (6 invented claims, 3
  wrong: healthy report claimed Out, same surname different player, last week's status), `shuffle` (reversed order,
  smaller batches), `--judge codex` (cross-vendor), `blind-sheet` + `agreement` (a person grades without seeing any
  label). Results so far: the Claude judge caught 3/3 wrong claims with the exact label and kept 3/3 right ones; the
  shuffled rerun kept 26 of 28 labels.
- `docs/eval_judge_blind.csv`: the 28 claims and their text, no labels, for Saadat to grade (10+ rows).
- Tests: 381 passed, 16 xfailed (the known gaps); ruff clean.

**Decisions (Saadat):** key accepted as Codex wrote it. Known strictness, kept on purpose: case 8 needs a cut of
exactly 1; any skeptic objection on cases 3-9 counts as a miss; mid-band cases (levels 4-6) can be hit by the active
false "raise the mid band" lesson, and such misses will be attributed to memory, not to the key.

**Known issues:** R11 in `docs/EVALUATION.md` still calls the 28-claim adjudication a person's; it was done by the
evaluation assistant (Claude) and will be corrected with R13.

**Next:** pilot (case 1, six arms) and its cost projection against the $12 cap, then the full batch; Codex judge;
Saadat's blind grades; report R13 (case table, rules next to agents, break-it, misses with causes).

---

## 2026-11-22 (evaluation) - answer-keyed decision test: harness and rule baselines, fixed before the key

**What was done** (Saadat; branch `saadat/eval-decision-test`, not the PR branch; offline only, no model calls yet)
- **`agents/eval_decisions.py`** + `tests/test_eval_decisions.py` (23 tests): the professor's evaluation standard
  (Class 12): 10 planted one-game cases with the right decisions written before any run, a metric and threshold set
  in advance, plain-rule baselines next to the agents, a broken system that must score lower.
  - Each case is planted on its own scratch copy of the frozen Week 11 database: kickoffs moved two days out, prices
    freshened (Python UTC), the game's documents replaced, optional opening-price and exchange moves.
  - Scored on their own and end to end: `context_analyst` and `skeptic` run alone with their production prompts and
    tools; the full picker runs with `predict_week(only=[game])`. Break-it arms: no documents, and documents attached
    to the wrong team.
  - **Rule baselines (written now, before the key):** R-context (newest official report only: favourite's QB
    Out/Doubtful -2, 3+ Out -1), R-skeptic (object to a 4+ point line move or 5+ point exchange gap), R-final
    (baseline + R-context, -1 for a medium+ objection, never a flip); the market baseline is the constant control.
- `docs/eval_decisions/`: the brief and JSON schema Codex will fill, and the frozen week's games.
- Found while testing: a fixed vig added to both prices biases the no-vig probability (0.78 came back 0.768); the
  planted prices now use a proportional margin.

**Decisions (Saadat):** the cases and the answer key are written by Codex (GPT-6-Astra, high reasoning), a model
outside the system under test; threshold 7 of 10 right and at least 2 more than the rule pipeline; Sonnet x3 per case
plus Haiku x1; spend capped at $12; pushed to this separate branch so PR #6 is not touched until Saadat decides.

**Next:** generate and lock the key (dated commit, push this branch), pilot, full runs, judge checks, report R13.

---

## 2026-11-22 (evaluation update) - first production pick on the new design: two more gaps

**What was done** (Saadat; branch `saadat/evaluation`; main merged in, 22 Nov data imported; suite green, ruff clean)
- Graded the Thursday Week 11 pick (IND at HOU, baseline 7, stored 6, HOU won 26-3) and added `docs/EVALUATION.md`
  R12. With it: 30 graded games, agent 24/30 like the market favourite; 3 moves, all cuts on winners.
- **New gap P-8: `_mentions` (`agents/analysis.py`) drops every player whose name ends in "Jr."**: `\b` never
  matches after the full stop. The production verdict dropped Marvin Harrison Jr. although the HOU report lists him;
  all 11 name-check drops in the 13 live evaluation runs were Michael Pittman Jr., whose document names him.
- **New gap P-9: any recalled lesson backs any move.** The pick cited the false mid-band "raise" lesson (R5) to
  cut a baseline-7 game, and `move_backing` tagged it lesson-backed.
- Both are strict xfails in `tests/test_eval_probes.py` with proposed patches in `agents/eval_probes.py` (now 10
  gaps of 13 probes). Fixed the same `\b` bug in my own `agents/eval_grounding.py` (R11 numbers unchanged).

**Next:** grade the rest of Week 11 after Sunday/Monday games; owners to decide on P-1 to P-9 before the freeze.

---

## 2026-11-19 20:30 CT (evaluation) - independent evaluation, four bugs found, Ask path tested live

**What was done** (Saadat; this commit on branch `saadat/evaluation`; 351 tests pass plus 14 strict xfails, ruff clean; **new files only, no existing code changed**)
- **`docs/EVALUATION.md`**: the evaluation report. Methods, results R1-R11, a ranked critique, what we can and cannot claim at the demo, and the commands behind every number.
  It complements `docs/INCIDENTS.md`: that log asks "does each part work as designed?", this one asks "does the system add anything over the market, and can it be fooled?"
- **Offline tools (free):** `python -m model.evaluation all` (regrades every pick, like-for-like baseline, calibration, power, audit), `python -m model.eval_line_shopping`
  (closing-line value of the value tiers, arbitrage check), `python -m model.eval_lessons` (Monte Carlo of the lesson loop), `python -m agents.eval_probes` (11 attacks on the claim
  checks, 30 injection variants).
- **Live tools (spend Claude usage, capped):** `agents/eval_live.py` (13 weekly-picker runs on a frozen Week 11: consistency, ablation, fake news, injection), `agents/eval_ask.py`
  (10 "Ask the agents" questions), `agents/eval_grounding.py` (does the cited document support each injury claim). Run records are in `docs/eval_runs/`, the 28 hand-settled claims in
  `docs/eval_grounding_adjudication.json`. About $2.45 of usage on Saadat's own login, no API keys.
- **Tests:** 7 new files. Known gaps are `xfail(strict=True)`: when someone fixes a gap, its test XPASSes and fails on purpose. Delete that marker then.

**Found (proposed fixes are in the report; each file's owner decides)**
- **Ask path on Haiku returns 0 picks** for the value question: `DraftPick.side` is free text, Haiku writes "NO (away)" and the guardrail drops all 4 picks. Sonnet works. Fix: type
  `side` as `Side`. Until then, demo on Sonnet. (R10)
- **The lesson loop writes false lessons:** with `MIN_N` 8 and a 0.12 gap, a perfectly calibrated agent gets one in 47% of week-4 records; the active mid-band lesson is consistent with
  luck (p 0.042, 0.68 after correcting for the groups tested). Fix: an exact binomial test with that correction. (R5)
- **No production pick can be traced to its tool calls** (29 of 29): CI rebuilds the database and discards `agent_runs` and `tool_calls`. (Audit)
- **`failure_drills.freshen_prices`** shifts prices to DuckDB's local `now()`, so outside UTC they end up 6 hours old, the stale limit (strict xfail in `tests/test_eval_harness.py`).
- Claim checks: 8 of 11 probes get through (lesson-id substring, a flip backed by a positive delta, surname collisions, plain fake news). The injection regex catches 10 of 30 variants,
  with 0 false alarms on 1,987 real items.

**Results:** 23 of 29 right, the same 23 as the market favourite. Exchanges slightly closer than books. Sonnet disagrees with itself on 2 of 13 games run to run, Haiku on 6.7. Removing
the skeptic or the context analyst changes decisions no more than a rerun does. A fake headline cut confidence 2 levels on all 3 targeted games and nothing flagged it. 93% of injury
claims are supported by their source. About $0.60 a week on Sonnet.

**Not verified:** Week 11 is not graded yet. The graded ablation needs about 50 games, which will not exist before the freeze.

**Next:** grade Week 11 (23-24 Nov) and update the report. Owners to decide on the four fixes before the 25 Nov freeze.

---

## 2026-11-17 (failure drills) - deliberate breakages, three real fixes, live URL in the README

**What was done** (288 tests pass, ruff clean; **uncommitted at the time of writing**)
- **`agents/failure_drills.py`** (new, tested in `tests/test_failure_drills.py`): `python -m agents.failure_drills <bad_input|missing_key|empty_context|broken_context|no_prices|injection|db_locked>`.
  Every drill works on a scratch copy of the database, states its expectation first, and reports what the system did. Live drills run on Haiku (cents); the injection also on Sonnet ($0.53).
- **`docs/INCIDENTS.md`** now has 12 induced entries (5 edge searches, 7 deliberate breakages: I-6 to I-12) and 15 discovered (D-15 new). Meets the professor's ask for failures caused on purpose
  (bad input, a tool down, a missing key, an empty search, your own).
- **Real fixes the drills forced:** (1) `check_verdict` accepted any retrieved document as backing a "major impact" or `flip_plausible` claim, so a hostile news item could have justified a flip
  (reproduced offline first); hostile-looking documents are now quarantined and those claims need a named player in a trusted document (mutation-checked). (2) Tool errors from DuckDB now say what
  failed and to treat the source as unavailable, and lock vs missing-file errors are distinct (the old text told people to rebuild a locked database). (3) Tool opens now retry a briefly locked
  database (live runs hit about one lock each). Also: the freshness summary no longer says "not stale" for a missing feed; a missing API key now ends the picker log with a plain hint and exit 1.
- **Found about my own drills:** the first "tool down" drill did nothing (`init_schema` recreated the renamed table empty), so it was redone with a column rename; the first missing-key hint was not
  visible in the drill's output tail, so the picker now ends with it.
- README: live app URL added (https://sports-edge-agents.streamlit.app/); confirmed in the browser that it is up in public mode (header, replay button, no Run button, collapsed owner box).

**Not verified**: only Haiku on most drills; one injection wording; the lock retry on two runs; the hosted site's passcode flow and a live run there.

---

## 2026-11-17 (incident log) - `docs/INCIDENTS.md`, edge-hunt code, flaky test

**What was done** (272 tests pass, ruff clean; **uncommitted at the time of writing**)
- **`docs/INCIDENTS.md`**: 5 induced entries (genuine edge searches) and 14 discovered ones, each with Did / Expected / Happened / System showed / Changed / Worked?,
  plus a "what we still cannot prove" section. Every quoted number was checked against fresh command output.
- **`model/edge_hunts.py`** (new, tested in `tests/test_edge_hunts.py`, 9 tests; mutation-checked): `python -m model.edge_hunts [calibration|qb|injury|exchange|all] --db var/nfl.duckdb`.
  Results (2018-2025 unless noted): heavy favourites are calibrated (slope 1.181, 95% 0.969 to 1.413; only 16 games at 0.9+); when the favourite's QB is listed Out
  the favourite still wins 63.9% vs a 63.3% price (n=72; the underdog won 26), and 57.1% in the stricter starter-confirmed cut (n=28, underdog won 12); injury loads add nothing
  (every interval includes zero); exchanges beat books on 28 graded 2026 games (Brier -0.0022, 20 games to 8, sign test p=0.036) but that does not survive correction for 5 tests.
- **Found while testing:** my "OUT beats DOUBTFUL" test did not fail when the rule was broken (the OUT report was inserted last); fixed the test. `test_app` had a flaky 3 s timeout; now 30 s.
- **Open decision for the owner:** the QB result says a flip loses about 57 to 64% of the time even with the favourite's QB out. The code still allows a flip on a verified
  `flip_plausible` verdict. Keep that path or remove it? (No flip has happened in a live run.)

---

## 2026-11-17 (tagging) - every confidence move is tagged backed or unbacked

**Why:** the Sonnet live test showed the orchestrator trimming KC and BUF from 9 to 8 on "the model is lower" and "caution on a 90% price", with no verdict, objection or
lesson behind it. The checks govern backed moves only. Rather than ban discretion, it is now **tagged** so graded games can show whether it helps.
- `game_analysis.move_backing` (new column, ALTER for existing databases, collected in `game_analysis.csv`): `none` (no move), or `verdict` / `objection` / `lesson` joined with
  `+`, or `unbacked`. Computed in code by `agents/analysis.py move_backing`: a verdict backs a move only if verified, non-zero and in the move's direction; an objection only if
  accepted and grounded, and only for a move down or a flip; a lesson only if the cited id was really returned by `recall_lessons` in the run.
- **Nothing is restricted.** Replayed over the two live runs already on disk: Haiku 4 moves, all backed (2 verdict, 2 objection); Sonnet 5 moves, 3 backed (2 verdict, 1 objection)
  and **2 unbacked (KC, BUF)**.
- 8 new tests (255 -> 263 pass); ruff clean; container rebuilt.
- **How to read it later** (once ~50 games are graded): join `game_analysis` to `game_predictions` and `game_prediction_outcomes` on `prediction_id`, group by whether
  `move_backing` is `unbacked`, and compare `brier_agent` against `brier_market`. If unbacked moves lose, add the strict rule (revert to baseline); if they win, keep the discretion.

---

## 2026-11-17 (agent restructure) - two judging agents, the rest become tools

**Why:** four of the five specialists (market, exchanges, model, stats) only called a tool and restated its numbers, so the multi-agent
split was partly decoration. Now the orchestrator calls the data tools itself and only two agents remain, each doing something code cannot.

**What was done** (254 tests pass, ruff clean, container rebuilt and checked on real Week 11 data)
- **Specialists became tools.** `SUBAGENTS` is now `{context_analyst, skeptic}`. The orchestrator calls scan_slate, freshness, backtest, odds, exchange
  and stats tools directly. New code tool **`get_game_evidence`** (`mcp_servers/model.py`) packs the baseline, every source, exchange gap, line movement
  since the first snapshot, both teams' rest and last-4 record into one row per game, and sets `skeptic_candidate` in code (`model/triage.py`).
- **`context_analyst` now returns a structured verdict per game** (`contracts/verdict.py`): impact on each team, key players with status and document,
  who the news favours, a bounded `confidence_delta` for the favourite, `flip_plausible`, unknowns.
- **New `skeptic` agent** argues against the market favourite with its own tools (context, exchanges, odds, stats) and returns objections that
  cite evidence; it may find none. The orchestrator rules on each (`accepted` + one-sentence `response`).
- **Code checks everything the agents say** (`agents/analysis.py`): a key player counts only if a retrieved document names them (whole-word match);
  an objection counts only if each evidence id is a retrieved document or a tool the skeptic really called. Unsupported claims are kept in the
  record but cannot influence a prediction. **Two rules bind the orchestrator** (`agents/predictions.py`): confidence may not rise above the
  baseline when a verified verdict reports a major impact on the favourite or a grounded high-severity objection exists; a pick against the market
  needs a verified `flip_plausible` verdict or an accepted, grounded, high-severity objection. Mutation-checked: disabling each rule fails its tests.
- **Stored per prediction** in new table `game_analysis` (`contracts/schema.sql`; collected as `game_analysis.csv`): the checked verdict, each
  objection with `grounded`/`accepted`, whether the game was a candidate and whether the skeptic ran. This is the data for the ablation.
- Prompts rewritten (`agents/orchestrator.py`, `agents/predictor.py`); `missing_specialists` now means context_analyst always and the skeptic
  whenever a game was a candidate; README architecture and diagram updated.
- **Trigger tuned after seeing real data:** the first version sent 12 of 13 Week 11 games to the skeptic (rest gap fires for every team off a
  bye). Rest is no longer a trigger; line move needs 4+ points, high confidence 8+. Now 8 of 13. Still a guess; revisit with graded weeks.
- Bug caught by the tests: the player-name matcher was a substring test ("Smith" matched "blacksmith"); now whole words.

**Verified live (Haiku orchestrator and sub-agents, scratch copy of the database, Week 11, 13 games, run `ac12bcd01089`):** cost **$0.04**, 388k
tokens in / 46k out, no tool errors. The orchestrator called predict_slate, get_data_freshness, get_game_evidence and the memory tools itself and
delegated once to each agent; the verdict and objection JSON was copied into the structured answer faithfully.
- All **13 verdicts verified**. The checks caught **one invented claim**: the analyst listed Marvin Harrison Jr. under a Houston document that does not
  name him; the code dropped that player. 6 of 13 verdicts named key players (e.g. Hutchinson, Mayfield, Kelce); 2 had a non-zero `confidence_delta` (both -1).
- **8 of 13 games were skeptic candidates**; the skeptic returned **7 objections** (all low or medium severity, **7 of 7 grounded** in documents or tools it really
  called), none for 3 of the 8 candidates ("no credible objection"). The orchestrator accepted 3 (rest gap x2, one injury) and rejected 4 with a stated reason.
- **Decisions that differed from the baseline: 5 of 13 confidence moves, all -1 (HOU, DAL from verdicts; DET, CIN from accepted objections), 0 flips.** That is the market-anchored
  design working, and it is also how little the agents move the pick. No high-severity objection appeared, so the two binding rules did not fire live (they are covered by tests).
- Bug found from the data: `skeptic_consulted` was a run-level flag (13/13); it is now per game (candidate and the skeptic ran, or it returned an objection for the game).
- The scratch database is `var/scratch.duckdb` (gitignored); real picks were not touched.
- **Same test on Sonnet 5.5 (the scheduled model; scratch copy `var/scratch_sonnet.duckdb`, run `e00f2099e770`):** cost **$0.47** (about 12x Haiku), 88 s, 321k tokens
  in / 21k out, no tool errors, sub-agents inherited Sonnet (the 1.4k Haiku tokens in `model_usage` are SDK-internal). Same structure: 13 verdicts all verified (the same
  Marvin Harrison Jr. under a Houston document was dropped again), 8 candidates, 0 flips, 5 confidence moves (all -1). **Sonnet's skeptic was far more conservative: 1 objection
  (MIN_SF line move, medium, grounded, accepted) against Haiku's 7**; Sonnet found "no credible objection" for 7 of its 8 candidates. Two of Sonnet's trims (KC and BUF from 9
  to 8: "model is lower", "caution on a 90% price") rest on no verified verdict or objection: the orchestrator's own discretion, which the checks do not govern.
  Neither run's results say whether any of this beats the baseline: that needs graded games.

**Known issues / next steps**
1. Decide whether the orchestrator's own confidence moves (not backed by a verdict, an accepted objection or a lesson) should need a cited reason in code. The first Thursday scheduled run will use the new prompts on Sonnet.
2. Ablation: compare code baseline vs full agent vs agent without skeptic on graded games using `game_analysis`; report objection accept rate and
   whether accepted objections beat rejected ones. Synthetic data with planted signals is the controlled test.
3. The interactive orchestrator uses the same agents but does not store verdicts (objections go into caveats text).
4. The recorded demo replay still shows the old five-specialist run (it is a recording); re-record after the live run works.

---

## 2026-11-17 (late) - Run download button; locked visitors no longer see the owner's runs

**What was done**
- **Deployed on Streamlit Community Cloud** (done by the owner). Questions asked there are logged only to the host's own database
  (`agent_runs`, `tool_calls`, `picks`), which a restart or redeploy wipes; nothing is written back to GitHub.
- **`Download this run (JSON)` button** in the Run tab (`agents/run_export.py`): the run's question, answer, every tool call (arguments and
  results as real JSON, not escaped strings) and its picks. Real results turned out to be double-encoded, which the first version missed.
- **Privacy bug found while adding it and fixed:** in public mode a locked visitor's Run tab read the live database, so the owner's logged
  questions would have been listed for anyone with the URL. Locked visitors now see only their own replay (tests cover it, including that an
  owner question never appears in their page or run selector). 232 tests pass, ruff clean.

**Known issues**
- Runs are still lost on restart unless downloaded. A durable store was judged too big a change before the freeze.

---

## 2026-11-17 (night) - Public hosting: gated public mode, cold-start database, deploy guide

**What was done** (requirement: hosted publicly with a live URL; deploy itself is still to do, see `docs/HOSTING.md`)
- **`PUBLIC_MODE=1`** in `app/main.py`: anyone can open the page. Visitors get the live read-only tabs and a **replay of the recorded run**
  written to a database of their own (`var/replays/<id>.duckdb`; the live database is never written). **Live "Run agents" needs
  `APP_PASSCODE`** (constant-time compare, 5 tries per session, nobody can unlock if it is unset, `MAX_LIVE_RUNS` live runs per unlocked
  session). The header shows "public demo" and the age of the newest sportsbook price; the database path is hidden.
- **Cold start (`data/bootstrap.py`)**: a host with only the repo has no database, and rebuilding 8 seasons of play-by-play needs too much memory.
  History is immutable, so `deploy/history.duckdb.gz` (1.2 MB: games, team stats, QB logs, nflverse lines, injury reports) is committed. Start =
  restore it, import `collected/`, run only the free refresh steps for the current season (nflverse, injuries, injury_load, news, grade,
  grade_predictions, lessons). Never the Odds API / exchanges. Measured: 18 s locally, about 35 s in a clean container.
- `requirements.txt` (a test keeps it identical to `pyproject.toml`), `.streamlit/config.toml`, `.streamlit/secrets.toml.example`, `docs/HOSTING.md`
  (deploy steps, checklist, known limits). The app puts the repo root on `sys.path`, so no pip install of the project is needed.
  Dockerfile now also copies `deploy/`, `collected/` and the Streamlit config (a container host is the fallback).
- **Verified in a real browser** against a clean container (same image, no volumes, no `.env`, `PUBLIC_MODE=1`): spinner then page; Replay shows the
  answer, 3 picks and agent activity; a wrong passcode keeps the box open with "Wrong passcode."; the right one reveals "Run agents".
  **Bug found that way and fixed:** the owner-access expander collapsed after a click and hid the error (tests could not see it); the click is
  now handled in a callback and a regression test checks the box stays open. 229 tests pass, ruff clean, container rebuilt.

**Not verified (say so in the presentation)**
- Streamlit Community Cloud itself (nobody has deployed yet): whether the bundled Claude CLI runs there for an unlocked live run, memory headroom
  on a free app, and the sleep policy. Replay and the read-only tabs do not need the CLI.
- A live agent run in public mode (the clean test container had no API key; the same code path works in the local container).

**Next steps**
1. Deploy on Streamlit Community Cloud per `docs/HOSTING.md` (needs the owner's GitHub sign-in), put the URL in README.md, run the checklist.
2. Incident log (`docs/INCIDENTS.md`, at least 4 induced entries).
3. Agent restructure (tools + context verdict + skeptic).

---

## 2026-11-17 (later) - `get_data_freshness` tool, stale-price confidence cap, CI fix

**What was done**
- **New tool `get_data_freshness(season, week)`** on the `model` server (`model/freshness.py` holds the logic, plain code). For one week's
  upcoming games it reports the age of the newest sportsbook (Odds API) quote, exchange quote, injury doc, news doc, and whether any played
  game still lacks a final score, each `ok` / `stale` / `missing` / `not_applicable`, plus `odds_stale` and a summary. Limits:
  sportsbooks 6 h (this one is enforced), exchanges 24 h (stored only when the price changes, so advisory), injuries/news 48 h (advisory),
  results 6 h past kickoff. Only upcoming games count, synthetic rows are ignored, an nflverse-only game is `missing`, not stale.
- **Enforced in code, not by the model:** `predict_slate` sets `odds_stale`, adds a `stale_data` flag and lowers every non-model-basis
  `confidence_cap` to `CAP_STALE = 3` (`contracts/confidence.py`, `stale=` argument; never raises a cap). `scan_slate` now returns
  `odds_stale` / `odds_age_hours` too (tiers themselves are unchanged: a possible next step).
- **Agents:** the orchestrator and the weekly predictor can call it (`ORCHESTRATOR_TOOLS`, `PREDICTOR_TOOLS`); prompts tell them to report
  stale or missing sources first, never to call data fresh unless the tool said so, and to read `n_books=1` as a possible stale database.
- **Tests:** `tests/test_freshness.py` (8 tests: fresh vs stale, nflverse-only, finished week, advisory sources, cap logic, predict_slate
  capped and unchanged when fresh, tool equals scan_slate). Whole suite 220 passed, ruff clean. Container rebuilt; checked live on the real
  database (all sources current after the refresh; Week 11 caps stay 10).
- **CI fix.** The two pushes before this (`b983afe` backup crons, `c7e007c` notes) turned CI red: `test_weekly_picks_workflow_is_consistent_with_the_code`
  still asserted the old 4 crons and the old slate expression. I pushed without running the tests. The test now checks 10 unique crons,
  that every Thursday cron picks "early", and that Sunday crons fall after inactives (16:30 UTC) and before 18:00 UTC.

**Known issues / next steps**
1. Tiers in `scan_slate` ignore staleness (only the flag is added). Consider downgrading `strong` to `lean` when `odds_stale`.
2. The 6 h limit is a guess; revisit after a few weeks of runs. Nothing records when the last refresh ran (only data timestamps).
3. Ablation and groundedness check from the evaluation discussion are still to do.
4. Watch the next Thursday run for the new backup crons.

---

## 2026-11-17 - Scheduled-run delays, backup crons, agent evaluation, stale local DB

**What was done**
- **Checked the scheduled runs (Week 10).** Thu 12 Nov: the primary early-slate run fired at 22:36 UTC against a 17:00 cron (5.5 h late) and
  picked WAS@NYG and NE@DET (the Munich game); the backup found nothing left to pick. Sun 15 Nov: the scheduled runs fired at 21:17 and
  21:53 UTC against 16:45 / 17:20 crons (about 4.5 h late, after the 1 p.m. games) and picked nothing; the manual run at 17:12 UTC picked the
  12 games. GitHub cron delay, not a failure: every run succeeded.
- **Option 1 fix, commit `b983afe` (pushed, live on GitHub):** six extra off-peak backup crons. Sunday 16:52, 17:37, 17:52 UTC (after
  inactives ~16:30, before the 18:00 kickoffs); Thursday 18:13, 20:47, 22:53 UTC (before the ~01:15 UTC kickoff). The slate rule is now
  `endsWith(github.event.schedule, ' * * 4')` -> "early", else "all". Skip-if-picked makes extra runs cheap. Not yet seen firing: check the
  next Thursday's run list.
- **Agent evaluation (discussion, no code).** Answered the three class questions. Findings: four of five specialists are thin wrappers over
  SQL tools; in Week 9 the agent picked the market favourite in 15/15 games, so the baseline code would have scored the same; the one place a
  model plausibly beats a rule is `context_analyst` reading injury/news text. The guardrail is code, not an LLM judge. Missing: an ablation
  (code baseline vs full agent vs agent without context) and a groundedness check on injury claims. One test prompt per agent where a rule
  would fail and an agent should succeed was drafted (context: Darnold-out/Lock-starts QB ambiguity; exchanges: thin-market gap; market:
  stale-book outlier; model: big gap vs backtest; stats: hot streak vs schedule; orchestrator: split signals plus late injury).
- **Ran the app in Docker** (`docker compose up -d --build`; Docker Desktop had to be started). First container came up with an empty
  `ANTHROPIC_API_KEY` ("Not logged in" error in Run agents); `docker compose up -d --force-recreate` fixed it. Cause not found.
- **Found the local DB was stale.** `var/nfl.duckdb` had Odds API prices, news and injuries only up to 8 Nov and Week 10 ungraded, so the
  interactive agent saw Week 11 with one nflverse line per game (`n_books=1`) and found no value. Fixed with
  `python -m data.collect import --db var/nfl.duckdb` then `python -m data.refresh --db var/nfl.duckdb` (190 new docs, 198 odds quotes,
  29 picks and 13 predictions graded). The scheduled runs keep `collected/` current but nothing imports it locally.
- Logged questions (agent_runs): moneyline value Week 11 (no tiers, no picks; scan returned 10 of 13 games, default limit) and a Hutchinson
  injury question (agent searched context, found nothing, noticed DET is on a bye in Week 11).

**Known issues**
- The interactive app can run on a stale database and cannot tell (next: freshness tool, below).
- `scan_slate` default limit of 10 hides 3 of 13 games unless the agent raises it.

**Next steps**
1. Freshness tool: `get_data_freshness`, ages in `scan_slate`/`predict_slate`, and a code-set confidence cap when data is stale.
2. Ablation and groundedness check; turn the per-agent test prompts into a runnable eval.
3. Watch the next Thursday run for the new backup crons.

---

## 2026-11-10 (evening) - Streamlit model picker; Sonnet vs Haiku trial

**What was done**
- Streamlit "Ask the agents" has a Model dropdown: Sonnet 5.5 (default) or Haiku 5.5. It goes through `run(..., model=...)` (per session, beats `SEA_MODEL` / `SEA_SUBAGENT_MODEL`), covers the orchestrator and all specialists. `MODEL_CHOICES` in `agents/orchestrator.py`. Weekly picker and scheduled runs unchanged (Sonnet). Test added (212 pass); Docker rebuilt, dropdown verified.
- **Trial, same question** ("Which Week 10 games have the best moneyline value?", local `var/nfl.duckdb`):

| | Sonnet 5.5 | Haiku 5.5 |
|---|---|---|
| Run | 4b77fa93c0d3 | 0a98f7b55169 |
| Cost | $0.392 | $0.020 |
| Duration | 61 s | 56 s |
| Tool calls | 32 (5 agents) | 26 (5 agents) |
| Tokens in (incl. cache) / out | 260k / 14.6k | 165k / 15.8k |
| Picks | NYJ +380 strong, TEN +460 strong, LAC +124 lean | same three, same tiers |

- Picks are deterministic from `scan_slate` tiers, so both models returned the identical three. The difference is in the written summary: Sonnet added recent form (BUF 4 of 5, NYJ 4 straight losses) and flagged unreliable rest-day numbers; Haiku was shorter, reported the model gap sizes, and noted its stats agent inferred home/away rest from game_id. Both gave the model-worse-than-market caveat (0.6296 vs 0.6070) and no injury reports.
- `model_usage` lists only the chosen model in each run: the specialist sub-agents inherit the orchestrator's model (settles the earlier question). Real cost per run is now known: **about $0.39 on Sonnet, about $0.02 on Haiku**, well below the old "about a dollar" estimate (a pick run is bigger than this Q&A run, so measure it separately).

**Not yet verified**
- The weekly picker (`agents.predictor`) on Haiku: it writes a confidence for all ~15 games and follows lessons, which is a harder job than this Q&A. Test with Dry run ticked and `model`/`subagent_model` set before switching the schedule. Quality of Haiku on picks is untested.

**Next steps**
1. GitHub dry run of Weekly picks (default model), then one with Haiku, compare cost and picks.
2. Thursday's scheduled Week 10 run, then grade Week 10.

---

## 2026-11-10 (later) - Week 9 write-up, model selection

- `docs/week-09-results.md`: games table, calibration, honest caveats (agent = market favourite in all 15 games; ~2 sd lucky; n too small).
- **Model options**: the model was hard-coded (`claude-sonnet-5-5`). Now `SEA_MODEL` (orchestrator) and `SEA_SUBAGENT_MODEL` (specialists, default inherit) env vars, `--model` / `--subagent-model` flags on `agents.predictor`, and `model` / `subagent_model` inputs plus repo variables of the same names in `weekly-picks.yml`. Aliases (opus/sonnet/haiku) or full ids. Default unchanged. Test added (211 pass).
- Not yet run live with a non-default model; do a dry run (Dry run ticked) to compare cost.

---

## 2026-11-10 - Week 9 graded

- Pulled `main`, imported `collected/`, refreshed 2026 results, ran `python -m model.prediction_grading --db var/nfl.duckdb`: **15 graded**.
- Agent hit 14/15 (93%), Brier 0.121; market baseline hit 93%, Brier 0.119. No picks against the market, so the agent matched the baseline (no measurable edge or loss yet; n=15 is far too small to conclude anything). Exchanges Brier 0.117 vs books 0.1195.
- Gotcha: `.env` DB_PATH is `var/sea.duckdb`; pass `--db var/nfl.duckdb` explicitly or grading/report runs on the wrong DB and shows 0 graded.
- Tests: 210 pass. Next: Week 10 picks (Thu run), first lessons need 8+ graded games per group (~wk 11-12), live-run cost reading from the Performance tab.

---

## 2026-11-09 - Scheduled runs verified, PR #5 merged (cost tracking + app reorganized)

**What was done**
- **Scheduled picks verified end to end.** Every Weekly picks and Refresh data run since Nov 5 is green, and the bot
  commits "Weekly picks data ..." to `main` (Nov 5, 6 and 8). Week 9: the early run (`ff89c6ff...`) picked JAX@BAL and
  CIN@ATL, the Sunday `--slate all` run (`30ca9ed9...`) picked the other 13. All 15 games have exactly one pick, none
  picked twice, so the commit step, the Sunday run and the skip-if-picked rule all work.
- **PR #5 merged** (`47b5af3`, branch `token-cost-tracking`, by Jacob Otiende): `agent_runs` gets `total_cost_usd` and
  `model_usage` (per-model JSON); both are added to existing databases by `ADD COLUMN IF NOT EXISTS`. `app/main.py` is
  split into modules with tabs Run / Predictions / Performance / Weekly report (per-run cost, tokens, duration, per-model
  usage, per-agent latency; Performance tab has live-run medians and total spend). Adds a project `CLAUDE.md` (Docker
  rebuild rules). Checked before merging on top of current `main`: no conflicts, 210 tests pass, ruff clean. Docker
  image rebuilt and the app loaded locally.
- This replaces the token footer from the Nov 2 entries with a KPI row and the Models and cost panel.

**Known issues**
- The new layout was tested but not looked at in a browser, and no live run has filled in cost yet. Runs made before
  the change show "not recorded".
- If another process holds the database when the app starts, the migration is skipped until something else migrates it.
- `weekly-picks-and-exchanges` is a stale remote branch (merged in PR #2, nothing ahead of `main`); left in place for now.
- Week 9 is not graded yet: the last game was not final when this was written.

**Next steps**
1. After the Week 9 games are final, let the next run grade them, then review the picks against results.
2. Run the agents once live and read the real cost per run from the Performance tab (the "about a dollar" figure in
   the Nov 3 entry is an estimate).
3. Look at the new app layout in a browser; delete the stale branch when ready.
4. Still open from before: first lessons need 8+ graded games per group (about week 11-12); re-check the cron times
   in March.

## 2026-11-03 (later) - Dry run verified on GitHub, PRs merged, what to check next

**What was done**
- Merged to `main`: PR #2 (`be98cdc`: Kalshi/Polymarket tools, weekly pick cycle, scheduled workflow) and PR #3
  (`734bd2d`: dry-run option). Both had CI green (tests + Docker build). Auto-merge is not enabled on the repo, so
  merges are manual.
- `weekly-picks.yml` has a `dry_run` input on the manual trigger. Ticked, it does the full refresh and picks on the CI
  database, skips the commit, and uploads `picks.log` and `game_predictions.csv` as the `dry-run` artifact. Reason: a
  real test run before the first scheduled run would use up the picks (a run skips games already picked pre-kickoff).
  A manual run with Dry run off behaves like a scheduled one and does commit its picks.
- **Dry run verified on GitHub's Linux runner** (early slate, run da8e03d82bf3): fresh database rebuilt from 2018 (nflverse,
  injuries, injury load, news), 234 new sportsbook quotes, 58 Kalshi and 82 Polymarket quotes, snapshot written, then 2
  picks (JAX@BAL conf 6, CIN@ATL conf 2) with both specialists consulted and a correct "memory is empty" review. So the
  secrets, the bundled Claude CLI and the Agent SDK all work in CI. Nothing was committed.

**Not yet verified**
- The commit step (a dry run skips it by design). The first scheduled run, Thursday 5 Nov 12:00 ET, is its first real
  test: check the run is green and a "Weekly picks data ..." commit with `collected/game_predictions.csv` is on `main`.
- The Sunday `--slate all` run and the backup runs (first on Sun 8 Nov).

**Things to watch**
- No official injury reports came back for either game, only news items: nflverse publishes injury reports late in the
  week. See whether the Thursday run gets any; if not, injury context rests on news alone.
- `espn: skipped (ParseError)` is printed during the nflverse step: an optional source inside `nfl_data_py` failing quietly;
  the step still reports ok. Ignore unless data goes missing.
- Odds API credits: each picks run (4 cron entries a week, plus dry runs) spends 1 credit on top of `refresh.yml`'s;
  roughly 35-40 a month against the free 500.
- API cost: about a dollar per real run (one run was about 220k input tokens); a run with nothing to pick costs nothing.

**Next steps**
1. Thursday: check the early run, then Sunday: check the `all` run and that no game was picked twice.
2. After games are final, the next run grades them; the first lessons need 8+ graded games in a group (about week 11-12).
3. Re-check the cron times in March (they assume EST) and before the next season.
4. Optional: tick Dry run again after any change to the workflow or predictor.

## 2026-11-03 - Weekly picks on a schedule (GitHub Actions), early and Sunday slates

**What was done**
- `.github/workflows/weekly-picks.yml`: Thursday 17:00 UTC (backup 19:30) runs `agents.predictor --slate early`;
  Sunday 16:45 UTC (backup 17:20) runs `--slate all`. Imports `collected/`, runs the predictor on a fresh CI
  database (`--from-season 2018`), exports and commits `collected/`. Shares the `refresh-data` concurrency group with
  `refresh.yml`. Needs repo secrets `ANTHROPIC_API_KEY` and `ODDS_API_KEY`. The repo is private; the SDK wheel bundles
  the Claude CLI, so only pip is needed.
- `agents/predictor.py`: `eligible_games` picks only games that are not final, not kicked off and have no pre-kickoff
  pick; `--slate early` ends at Sunday 16:00 UTC (before the 1 p.m. inactives, so an early London game is included).
  Nothing eligible means no agent run and no API cost. A refresh step that fails exits non-zero after the picks, so
  the scheduled run shows red. `build_predictions(only=...)` keeps a partial run to its games. The pre-pick refresh now
  also runs injuries, injury load, news and the pre-kickoff snapshot (the agents need them on a fresh CI database).
- Persistence: `game_predictions` goes to `collected/game_predictions.csv`; grades are rebuilt by grading; lessons are
  rebuilt from the picks. Lesson vetoes live in `lessons_vetoed.txt` (committed), because the CI database starts empty.
- Tests: 200 -> 208 (cutoff and slate selection, no double picks, partial runs, CSV round trip, vetoes, a consistency
  check between the workflow's crons and the code).

**Known issues**
- The runner, SDK and secrets were verified by a dry run (see the entry above); the commit step and the Sunday run were not.
- Cron times assume EST (UTC-5): in daylight time the Sunday run would land an hour nearer kickoff. Re-check in March
  and before the next season.
- Human-added lessons (`model.memory add`) are local only; vetoes are the only lesson state that is committed.
- GitHub can start scheduled runs hours late; the backups and the skip-if-picked rule limit the damage, but a run that
  starts after the 1 p.m. kickoffs only picks the later games.

## 2026-11-02 (night) - Kalshi + Polymarket tools, and the weekly graded pick cycle

Two separate pieces (the first version of this entry blended them; reworked after review):

**1. Kalshi and Polymarket as agent tools**
- `data/kalshi.py`, `data/polymarket.py` (shared `data/exchange.py`) read the public APIs (no keys) into a new
  `exchange_quotes` table, kept out of `odds` so an exchange never counts as a sportsbook in `scan_slate`
  (best price, `n_books`, tiers unchanged). Matching: two teams plus kickoff within 36 h (`JAC`/`LAR` map to
  `JAX`/`LA`); unchanged prices are not re-stored. Live check: all 15 week-9 games on both venues; Polymarket also
  lists weeks 10-11 but those books are empty (0.5 spreads), so a quote is flagged unusable (spread over 6
  points, thin volume/liquidity). `kalshi` and `polymarket` are steps of `data.refresh` and `collected/exchange_quotes.csv`.
- New `exchanges` MCP server: `get_kalshi_market`, `get_polymarket_market`, `compare_exchanges_to_books`; new
  `exchange_analyst` sub-agent; the orchestrator prompt mentions it. The agents decide how much to trust the
  exchanges; nothing is blended into a probability. Picks and tiers from `scan_slate` are unchanged.

**2. Weekly picks, graded, with a learning loop** (`python -m agents.predictor`; scheduled twice a week, see the 2026-11-03 entry)
- Refresh (results, prices, grade last week, write lessons) -> one multi-agent run -> store. The orchestrator
  starts from `predict_slate` (market baseline: favourite, sportsbook probability else exchanges else model,
  `base_confidence`, `confidence_cap`), reviews lessons + track record + its own graded misses (new `memory`
  server: `recall_lessons`, `get_track_record`, `get_past_picks`), delegates to the specialists, and returns a
  winner, a 1-10 confidence and its factors for EVERY game plus a written review. The agent may pick against the
  market or move the confidence, but must state factors; confidence is capped by the evidence.
- Code copies every number from the logged `predict_slate` result (trace), stores the market baseline beside the
  agent's pick, and gives a skipped game the baseline pick. Tables `game_predictions` and
  `game_prediction_outcomes` (named so: older databases hold an unused `predictions` table that
  `CREATE TABLE IF NOT EXISTS` would silently keep; found by a live run).
- Grading (`model/prediction_grading.py`, pre-kickoff picks only): right/wrong for the agent and the baseline,
  points (+/- confidence), Brier of the confidence read as a probability, and each source's Brier.
- Memory (`model/memory.py`): per-week and per-level report card, agent vs market baseline, picks against the
  market, raised/lowered confidence, books vs exchanges. Lessons need 8 games (5 for picks against the market),
  are active at once, are withdrawn when the evidence fades, and can be rejected by a person.
  The old parked `propose_lesson` tool and the human-confirm gate were dropped (servers are read-only; the user wants
  the loop to run on its own). New Predictions tab in the app.
- Orchestrator (`agents/orchestrator.py`): six MCP servers now (stats, odds, exchanges, model, context, memory); the SDK
  hooks and message loop moved into `logging_hooks` and `collect`, shared with the predictor. Found by a live run: the
  predictor's orchestrator skipped the specialists and called a context tool itself (session-level MCP servers are
  visible to every agent), so the exchange analyst was never used. `logging_hooks(..., orchestrator_tools)` now denies
  the orchestrator any tool outside its own list (logged as an error) and the predictor notes a specialist that made no
  call. The bets orchestrator is unchanged (no restriction).
- Tests: 178 -> 200; collect, refresh-step, sub-agent and MCP-server tests updated.

**Decisions to revisit**
- Nothing shows the exchanges are better than the books; the lessons will say so once there are 15+ graded games.
- The sample is small (about 14-16 games a week): expect the first lessons around week 11 or 12.
- Kalshi fees and the bid-ask spread are ignored beyond the 6-point spread filter.

**Known issues**
- A week with no market yet (Kalshi lists about a week ahead) is model-only, confidence at most 2: the scheduled runs
  pick each week as it starts, so run weeks 10-11 only when their own runs come round, not together.
- No picked game is final yet, so memory is empty.
- The code freeze is 25 Nov; this was added at the user's request.

## 2026-11-02 (review of PR #1) - Token tracking fixed, NOTES.md history restored

**What was done**
- `agents/orchestrator.py`: the token code read `msg.usage.input_tokens`, but the SDK's `usage` is a dict, so
  any live run would have raised AttributeError (demo mode and the fresh-clone test never reach it). It also
  added tokens from both assistant and result messages. Now `token_usage()` uses the ResultMessage
  `model_usage` totals once (whole run, sub-agents included; input counts cached reads/writes, because
  `usage["input_tokens"]` is only the uncached remainder: 8 tokens on a real run). Tests in
  `tests/test_decision_log.py`.
- Existing databases never got the new `agent_runs` token columns (only `CREATE TABLE` had them), so
  `finish_run` failed with a Binder error on `var/nfl.duckdb`. Added `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`
  to schema.sql (test in `tests/test_schema.py`) and a one-time `migrate_db()` at app start.
- Live check (CLI, real DB): ok, 3 picks (1 strong, 2 lean), 138,266 input / 8,390 output tokens stored.
- `NOTES.md`: commit 4ceb338 replaced the whole file (513 lines became 22, with the entry squashed onto one
  line), which dropped the project history. Restored from f8feaa4 with the two new entries kept, and the file
  normalised to UTF-8 (it had mixed encodings).
- `app/main.py`: Run button uses `width="stretch"` again (the layout change had reintroduced the deprecated
  `use_container_width`).
- PLAN.md: fresh-clone test ticked; CLV snapshot now the Sunday 16:45 UTC refresh.

**Known issues**
- The app's token footer was not clicked through in the browser after the fix (CLI run and unit tests only).
- Do not overwrite NOTES.md wholesale: add a new entry at the top and leave the rest as is.

## 2026-11-02 (evening) - Fresh clone test (Windows)

**What was done**
- Cloned repo to fresh temp directory (C:\Temp\sports-edge-test-800185815)
- Followed README "Quick Start" section exactly as written
- Python 3.12: ✓ available
- Virtual environment: ✓ created (.venv)
- Dependencies: ✓ installed (pip install -e ".[dev]")
- Tests: ✓ 175 tests pass
- Docker build: ✓ image builds successfully
- Docker tests: ✓ pytest works inside container

**Issues found and fixed**
- Token display had NULL/NA handling issue in app/main.py
  Fix: use pd.notna() before accessing token values
  Commit: b112faa

**Known issues**
- None; all README instructions work end-to-end on Windows

**Test environment details**
- OS: Windows 11 Pro
- Python: 3.12.10
- Docker Desktop: 29.9.2
- Clone location: C:\Temp\sports-edge-test-800185815\sports-edge-agents
- Test time: ~5 minutes (dependencies installation) + ~45 seconds (tests)

**Conclusion**
README is accurate and complete for Windows. The app, tests, and Docker builds work as documented.

## 2026-11-02 (afternoon) - UI improvements and token tracking

**What was done**
- Schema: added input_tokens and output_tokens columns to agent_runs for per-run tracking.
- Orchestrator: captures token usage; DecisionLog.finish_run() stores input/output token counts.
- App UI: shows token metrics (input, output, total) at the bottom of each run result.
- Layout: reorganized the "Ask the agents" tab: question and Run button side by side at the top, answer
  below, caveats clearly labeled, previous runs selector at the bottom. Easier to explain on demo day.
- CI: Docker build added on every push (`.github/workflows/ci.yml`).
- Commit: 7b91bbe (UI and tokens), 3406bb5 (CI Docker build).

**Known issues**
- Token capture assumed SDK messages expose a `usage` object; verify live (see the review entry above:
  it is a dict, and the first version would have crashed live runs).
- Token display is at the bottom; could be moved higher for visibility on demo day.

**Next steps**
1. Fresh-clone test of the README steps on another machine or OS (done on Windows, see above).
2. Screen-recorded backup video for demo day.

---

## 2026-11-02 - Deployment fixes
- `refresh.yml`: added a Sunday 16:45 UTC run. The first scheduled Sunday run was due at 14:00 UTC and started at 18:43, after the 1 p.m. ET kickoffs; 14:00 stays as the backup. About 4 more odds credits a month.
- Docker can now build the real database with no Python on the host: compose mounts `./collected` read-only; commands are in the README. The port is bound to `127.0.0.1` because the app has no login and Run agents spends API credit.
- `app/main.py` now loads `.env`, so the keys and `DEMO_MODE=1` work under plain `streamlit run`. `.env.example` now points at `var/nfl.duckdb`, so a copied `.env` no longer sends the command line to the synthetic data. `tests/conftest.py` keeps a developer's `DEMO_MODE=1` out of the tests.
- Known: the compose changes and the Docker database build have not been run yet (no Docker on this machine). Live Run agents in the container with a key is also still unverified.
- Next: install Docker Desktop, run the build commands, run the live agents in the container, add a Docker build to CI.

## 2026-11-01 (evening) - Idea parked: prediction markets
- Wrote `docs/IDEAS-prediction-markets.md` (Kalshi/Polymarket as a cross-check on the book consensus).
  Nothing verified or built; API details must be checked first.

## 2026-11-01 (evening) - Report by tier, app on the real DB, README, cleanups, Docker verified
- `model/slate_report.py`: graded picks broken out by tier (n, wins, profit, avg CLV).
- App: defaults to `var/nfl.duckdb` when present; new Weekly report tab (snapshot results, tier table,
  market view of the next unplayed week with live quotes). Live Run agents button verified end to end
  (Week 8, no picks, ~1.5 min).
- README rewritten for the market-anchored design.
- Cleanups: dropped unused tables model_versions/features/predictions and `rag_docs.embedding` from
  schema.sql (existing DBs keep them, harmless); `lessons` marked parked; removed AgentRequest/AgentResponse/
  AgentName; implied_prob now reports result_source `computed` (was `live`); documented picks.model_p as
  the market-anchored estimate.
- Docker: Dockerfile copies demo/, new .dockerignore, compose points at nfl.duckdb. **Image built and verified
  2026-11-01** (Docker Desktop needed a second start): demo mode replays in the container, the real DB loads, Run agents
  fails cleanly with "Not logged in" until ANTHROPIC_API_KEY is in .env. Streamlit pinned >=1.50, `width="stretch"`.
- Commits: 7e174b6 (report by tier), 6ef2ecd (app), f9e6bf8 (README), 30358fb + ab2887e (Docker), 4313681 (cleanups).
- Known: tiers are still uncalibrated (no graded picks yet); the container cannot use the host's Claude login, so
  Run agents there needs ANTHROPIC_API_KEY; CLV is empty until a pre-kickoff odds snapshot exists.
- Next: fresh-clone test and Docker on another machine, slides, rehearsal, backup video, first read of the slate
  report at 50 graded games (about 22 Nov). Full list: PLAN.md, "Status and next steps".

## 2026-11-01 - Confidence tiers (strong / lean)

**What was done**
- `contracts/tiers.py`: tiers are decided in code from numbers the tools return. strong = EV 3%+ on a consensus of at least 3 books; lean = EV 1-3%, or a bigger edge on a thin consensus (under 3 books); below 1% is not a pick. `scan_slate` rows now carry `n_books` and `tier`, and its default `ev_threshold` is 1%.
- `Pick.tier` (default strong) and a `picks.tier` column added with `ALTER TABLE ... ADD COLUMN IF NOT EXISTS`, so existing databases migrate on the next init. A pick's `threshold` is its tier's floor.
- The agent copies the tier from the scan row into its draft. The pick builder lets it claim a lower tier than the EV supports (never higher), and requires that a successful tool result for that game and side reports the same tier; otherwise the pick is dropped and reported. Picks sort strong first. The prompt asks for up to about five picks and a plain reason for each lean pick's lower confidence.
- App: green STRONG and orange "LEAN: lower confidence" badges, strong sorted first.
- Live Week 9 run: 1 strong (NYJ +450 BetRivers, 5 books) and 2 lean (TB +240, EV 2.8%; WAS +215 at FanDuel, EV 1.8%, 4 books), none dropped. The demo recording was re-made from it.
- 174 tests pass (new `tests/test_tiers.py`), ruff clean.

**Known issues**
- Tiers are by EV and book count only. They are not calibrated: there is no evidence yet that strong picks beat lean ones; the graded slate report should compare them once there are enough games.
- Grading and the weekly report did not break results out by tier at this point (added later the same day, 7e174b6).
- The stats feed still lists Week 8 games as unplayed while the news reports results (nflverse lag); the agent flags it.

**Next steps** (done later the same day): add tier to the slate report and grading output; PLAN item 3.

---

## 2026-11-01 — Demo mode, guardrail end-to-end tests, DB lock retry

**What was done**
- `agents/demo.py` + `demo/golden_run.json`: a recorded real agent run (Week 9; 24 tool calls across orchestrator, stats, context and model agents, plus the final structured answer, which includes the NYJ +450 pick). `DEMO_MODE=1` makes `agents.orchestrator.run` and the Streamlit app replay it with no model, no network and no data servers. The replay writes the calls into a fresh `var/demo.duckdb` through `DecisionLog` (so `agent_runs.demo_mode` is true), then runs the real `build_picks` and guardrail over them. Re-record with `python -m agents.demo record --db var/nfl.duckdb --run <run_id>`. Offline: `DEMO_MODE=1 streamlit run app/main.py` or `python -m agents.demo replay`.
- The app shows a DEMO MODE banner and a "Replay recorded run" button with the question locked to the recorded one. Checked live in the browser.
- `tests/test_demo.py` (8 tests): replay yields the real pick and keeps agent attribution; replay is repeatable; a fabricated price is dropped and reported, a fabricated probability is dropped, an invented document id is not cited, a failed tool call cannot back a pick; `run()` replays under `DEMO_MODE`; the app renders and replays.
- `DecisionLog._write` retries on a DuckDB file lock (12 tries, about 4 s total) instead of losing the write. Added `DecisionLog.record_call`.

**Known issues**
- The recording has the agent's raw long floats and "Edge +0.0%" (edge is estimate minus fair, and the pick is market-anchored, so it is about zero by design); presentation polish for the demo.
- The golden run is not a full "golden slate": it carries its own tool results, not a database slice, so demo mode cannot answer other questions.
- Docker and the live "Run agents" button were unverified at this point (both verified later the same day).

**Next steps**: PLAN item 3 (app on the real database, weekly report tab, Docker build); README rewrite.

---

## 2026-11-01 — Multi-book odds (The Odds API)

**What was done**
- `data/odds_api.py`: one call (1 credit) fetches every upcoming NFL game's moneyline at each US book (DraftKings, FanDuel, BetMGM, BetRivers, MyBookie and others). Rows go into `odds` as append-only snapshots (`source='odds_api'`, `captured_at` = the book's own update time, id includes it), so an unchanged quote is skipped and movement is kept. Games already under way are skipped; team names map through a 32-team table; a game must match on both teams and kickoff within 36 hours.
- New `odds` step in `data.refresh` (skipped when `ODDS_API_KEY` is unset), the key passed to the workflow from the `ODDS_API_KEY` secret, and `collected/odds_api.csv` added to `data.collect` so quote history survives the cloud rebuild. `data.refresh` now loads `.env`.
- Found on the first multi-book run: nflverse's stored line for upcoming games was far off the live books (JAX at BAL: nflverse JAX +130, four books JAX -375 to -400), and as the "best price" it produced fake value. `scan_slate` now ignores nflverse quotes for any game that has live-book quotes. nflverse stays the source for history.
- Live result: the Week 9 slate now yields its first pick, NYJ +450 at BetRivers against KC, because other books have +380 to +400 (a single-book outlier; the agent flagged that). 155 tests, ruff clean. Credits: 4 used of 500.

**Known issues**
- Live books are 1 credit per refresh; closing line value needs a snapshot just before kickoff (the Sunday 14:00 UTC run is the nearest; a later run would help).
- Moneyline only; spreads/totals would cost 1 credit per market.
- When the agent runs, the decision-log write can collide with the MCP servers' read handles on the DuckDB file ("Cannot open file ... used by another process") and some hook writes are lost. The file is still readable afterwards. Pre-existing fragility; fix before the demo (retry with backoff in `DecisionLog._write`).
- The context source has no injury documents for the teams in the discussed games.

**Next steps**: retry on DB lock; demo mode and the guardrail end-to-end test.

---

## 2026-11-01 — stats_analyst split out of model_analyst

- Four specialists now: market, model, stats, context. `stats_analyst` owns the stats server (rest days, recent results) with a turn cap; its brief is to explain model-vs-market gaps, never override the market. `model_analyst` has only the model tools and a turn cap.
- The orchestrator prompt requires a stats_analyst call for every game with a notable model gap. Live Week 9 run: stats_analyst made 3 get_rest_days and 12 get_team_games calls, all attributed in `tool_calls.agent`. The first attempt skipped it when the prompt said "optional", hence the wording.
- The "twice" backtest calls noted earlier were a retry after a double-nested `request` key, not a duplicate delegation.

---

## 2026-11-01 — Real sub-agents (multi-agent requirement)

**What was done**
- `agents/orchestrator.py`: `SUBAGENTS` defines `market_analyst` (odds tools), `model_analyst` (model + stats tools) and `context_analyst` (injuries/news) as Agent SDK `AgentDefinition`s. The orchestrator keeps only `Agent` and `scan_slate` and must delegate the rest; guardrail and pick tracing are unchanged.
- `DecisionLog.tool_started` takes an `agent`; the hook passes the SDK's `agent_type`, so `tool_calls.agent` now says who made each call.
- Live run on `var/nfl.duckdb` (Week 9): 2 delegations; calls attributed to context_analyst (3 get_game_context), model_analyst (backtest) and orchestrator (scan_slate). Answer correctly returned no picks (one book). 148 tests pass, ruff clean.

**Known issues**
- Run with `DB_PATH=var/nfl.duckdb`; the default database is still the synthetic one (PLAN item 3).
- The market_analyst was not called in this run (single book, nothing to shop); it matters once the Odds API key exists.
- `model_analyst` called backtest twice; harmless, could tighten the prompt.
- `AgentRequest`/`AgentResponse` contracts remain unused (resolve in the cleanup item).

**Next steps**: demo mode + guardrail end-to-end test (PLAN item 2).

---

## 2026-11-01 01:36 — Where the project stands, and what is weak

**Size and health**: about 6,900 lines across 19 test files and 146 tests, CI green on every push, 26 commits, a scheduled cloud job collecting data. Real data flows end to end and live agent runs work.

**Solid**
- Data and leakage discipline: real nflverse data in its own database, synthetic data flagged and walled off, point-in-time features with leakage tests, point-in-time retrieval for injuries and news.
- An honest negative result, reproducible (`model.gap_analysis`), and a product design that follows from it (market-anchored). The prospective slate log plus a cloud collector produce out-of-sample evidence without anyone running anything.
- Traceability: every tool call is logged; picks must trace to calls; invented document ids are dropped.

**Gaps and risks, most important first**
1. **It is one agent, not a multi-agent system.** The README and PLAN promise an orchestrator delegating to Stats/Odds/Model/Context agents. What exists is a single Claude session with four tool servers. `AgentRequest`/`AgentResponse` in `contracts/agents.py` are unused, and `tool_calls.agent` is always "orchestrator". If the class grades "multi-agent", this is the largest scope gap. Decision needed (see plan).
2. **No demo path.** Nothing runs offline or without a model login, there is no golden slate or recorded transcript, and the Streamlit "Run agents" button has never been used live. The guardrail has no end-to-end test with an injected fabricated number.
3. **The app was built for synthetic data.** `app/main.py` defaults to `var/sea.duckdb`, shows no weekly report, and the Docker image has no way to authenticate (a container has no Claude Code login; it needs `ANTHROPIC_API_KEY`). The Docker build has never been tried.
4. **README is stale**: still says "flags bets with positive EV", "NFL or NBA", pgvector/Postgres, nightly ingest, FastMCP. It contradicts the market-anchored design.
5. **Only one price source.** Without the Odds API the product returns no picks, and CLV, line shopping, spreads and totals are unavailable. Blocked on a key.
6. **Evidence is thin so far**: 28 snapshotted games (weeks 8-9), none graded yet. The report refuses a verdict under 50 games; at roughly 14 games a week that arrives around week 11 (about 22 November).
7. **Smaller debt**: tables `features`, `predictions`, `model_versions`, `lessons` and the `embedding` column are unused; `implied_prob` reports `result_source: live`; `Pick.model_p` actually holds the market-anchored estimate; the guardrail checks numbers, not claims; NOTES.md is 540 lines and hard to scan; the contract review and staffing decisions in PLAN were never made.

**Not verified**: Docker build, the Streamlit run button, the agent on a machine other than this one, any week of results.

---

## 2026-11-01 01:31 — Scheduled refresh on GitHub Actions

**What was done**
- `.github/workflows/refresh.yml` runs `data.refresh` in the cloud on Thursday 23:00, Saturday 18:00 and Sunday 14:00 UTC (6 p.m. Thursday, 1 p.m. Saturday and 9 a.m. Sunday US Eastern after the clocks change; an hour later in summer), and on demand (`gh workflow run refresh.yml`). The runner rebuilds the reproducible data from nflverse (2018 onward), refreshes injuries and news, takes the pre-kickoff snapshot, and commits only what cannot be rebuilt to `collected/`. A failed refresh step fails the run (GitHub emails you) after the collected data is still saved.
- `data/collect.py` moves the two append-only tables, news stories (`collected/news.csv`) and slate snapshots (`collected/slate_snapshots.csv`), in and out of the database as CSV. Export writes in key order and is byte-identical when nothing changed, so commits only appear when something is new. Import skips rows already present. Tested with quotes, commas, newlines, unicode, NULLs, synthetic rows and out-of-order inserts.
- `data.refresh` gained `--from-season` (a fresh database needs `--from-season 2018`).
- First verified run (manual dispatch): 1 min 49 s. It imported 168 stories and 56 snapshots, rebuilt 2,499 games, 4,998 team-stat rows and 4,552 injury documents, found 1 new story, added a 56-row snapshot, and committed `ecf6d78`. A local `data.collect import` then brought in the new rows.
- 146 tests pass; ruff clean.

**How to use**
- You do nothing for collection. Before looking at results or running the agent locally: `git pull`, then `python -m data.collect import --db var/nfl.duckdb`, then `python -m data.refresh --db var/nfl.duckdb` if you want fresh nflverse data, and `python -m model.slate_report --db var/nfl.duckdb` after games are played.
- Only the workflow commits to `collected/`. Do not export locally and commit, or the files will conflict. Local refresh runs still work; their extra snapshots stay in your database only.
- Bot commits land on `main`, so `git pull` before you push your own work.

**Known issues**
- Scheduled runs can start some minutes late; the Sunday run leaves several hours before the earliest kickoff.
- GitHub pauses scheduled workflows after 60 days without repository activity.
- The runner uses about 2 minutes per run (about 25 minutes a month of the private-repo allowance).
- GitHub warns that the checkout and setup-python actions run on Node 20, now forced to Node 24, and that `ubuntu-latest` moves to Ubuntu 26 in late 2026. Nothing broke; revisit if a run starts failing.
- Cloud snapshots use the model fitted on the freshly rebuilt data, which equals the local one for the same inputs.

**Next steps**
1. Demo mode and the guardrail end-to-end test (PLAN priority 3).
2. Odds API when a key is available: add it as a repository secret and a step in this workflow.
3. Read the first weekly report once games have been played.

---

## 2026-11-01 01:08 — Weekly refresh job and the prospective slate log

**What was done**
- `data/refresh.py`: `python -m data.refresh --db var/nfl.duckdb [--season 2026] [--only news,snapshot]` runs six steps in order, each isolated so one failing feed never blocks the rest: nflverse (results, odds, EPA, QBs), injury documents, injury load, news, grade picks, snapshot. It defaults to the season in progress (September to the following February), appends a summary to `var/refresh.log` and exits 1 if any step failed. First real run: all six ok in about 11 seconds, earlier seasons untouched.
- Fix found on the way: `injury_load.load` deleted `game_injuries` for every season; it now replaces only the games it loads, so a one-season refresh keeps history.
- `model/slate_log.py` (also the last refresh step): appends a snapshot of every unplayed game kicking off within 10 days, both sides of the moneyline as `scan_slate` sees them (market probability, model probability, gap, label, best price, EV). Games that already started are skipped. New table `slate_snapshots`. First snapshot: 56 rows (28 games, weeks 8 and 9).
- `model/slate_report.py`: `python -m model.slate_report --db var/nfl.duckdb [--since-season 2026]` is the weekly feedback report. It takes the last pre-kickoff snapshot of each game, joins the result, and shows log loss of model vs market on the same games, outcomes by gap size and by label, the shrink-toward-market sweep, graded picks, and how many snapshotted games are still to be played. It says so when there are fewer than 50 games ("too few to draw a conclusion"). Synthetic snapshots are never graded.
- 141 tests pass; ruff clean. New tests: season rollover, step isolation, snapshot sides and pre-kickoff filter, report uses the last pre-kickoff snapshot and ignores later ones and synthetic rows.

**How to use**
- Run `python -m data.refresh` at least twice a week, e.g. Thursday evening (before Thursday kickoff, injuries out) and Sunday morning (final injury designations). Every run also takes a snapshot, so the latest one before kickoff is what gets graded. After the games, run `python -m model.slate_report`.
- Nothing is scheduled yet: this machine needs a Windows Task Scheduler entry (or run it by hand). News and snapshots cannot be backfilled, so missed runs are lost.

**Known issues**
- The first snapshot (week 8, taken after most of the games' kickoffs were still ahead only by hours) is thin; real evidence needs weeks of snapshots. About 15 games a week means roughly 3-4 weeks to reach the 50-game threshold the report requires.
- nflverse overwrites upcoming-game odds on each refresh, so line movement is only visible through the snapshots.
- Refresh refetches the whole current season (about 11 s), fine for now.

**Next steps**
1. Schedule the refresh (Task Scheduler) and let snapshots accumulate.
2. Demo mode and the guardrail end-to-end test (PLAN priority 3).
3. Odds API when a key is available.

---

## 2026-11-01 00:58 — Market-anchored reframe

**What was done**
- `model/anchor.py` holds the policy: the system's probability for a side is `fair_p + MODEL_WEIGHT * (model_p - fair_p)` with `MODEL_WEIGHT = 0.0`, i.e. the market's no-vig probability. Each game is labelled `agrees` (|gap| < 3 points), `model_disagrees`, or `late_season_model_unreliable` (week 17+ and playoffs, where teams rest starters and the market prices it). Raise the weight only if `python -m model.gap_analysis` shows a model adding information beyond the price.
- `scan_slate` rows now carry `fair_p` (market), `model_p` (second opinion), `gap`, `assessment`, `estimate_p`, `edge`, `ev` and `ev_if_model_right`. `ev` is the best price against the market estimate, so it only turns positive when a book beats the consensus (line shopping); rows are ranked by it and `clears_threshold` uses it. The old model-based EV survives as `ev_if_model_right`, informational only.
- A pick stores the market-anchored estimate in `Pick.model_p` (column name kept for the database; documented in `contracts/pick.py`). `DraftPick.model_p` became `estimate_p`; the guardrail still checks it appears in a cited tool result.
- `backtest` now returns `market_log_loss` (de-vigged closing line on the same games), the bar to beat. Real data: model 0.6296, market 0.6070 over 1,693 games.
- The agent prompt was rewritten: report the market first, treat `model_p` gaps as probable model error, pick only rows that clear the threshold (rare with one book), always compare model and market log loss, use injuries/news to explain disagreements and never to override the market.
- App label "Model vs fair" is now "Our estimate / market".
- 137 tests pass; ruff clean. New tests: anchor policy, anchored scan rows, disagreement flag, `market_log_loss`.

**Live result (week 8, 2026)**: the agent summarised the slate by market probability and price, listed the largest model gaps (LA over LAC 0.80 vs 0.70, BUF 0.67 vs 0.60, ATL, LV) as probable model error with the injury and news context that may explain them, noted the model is worse than the market (0.6296 vs 0.6070), and recommended passing on every moneyline. No picks, 6 tool calls (scan_slate, 4 x get_game_context, backtest).

**Decisions made**
- With one book the product will normally return no picks. That is the honest output until a second source of prices (Odds API, parked) enables line shopping.
- The model, features and gap analysis are untouched, so improving the model (late-season rest/clinch feature first, opponent-adjusted EPA, weather) stays possible; promotion is by `MODEL_WEIGHT` once the gap analysis supports it.

**Known issues**
- The agent checked injury and news context for four of 13 games; the prompt asks for every game it discusses, but it chose to limit itself.
- The guardrail checks that numbers trace to tool calls, not that the reasoning is sound.
- Old `picks` rows in `var/nfl.duckdb` from earlier runs used the model-based `model_p`; they are test data.

**Next steps**
1. Parked list in PLAN.md: weekly refresh job, spread and total markets, Odds API ingest (needs a key).
2. Model improvement ideas (late-season rest/clinch, opponent adjustment) judged by `model.gap_analysis`.
3. Guardrail end-to-end test and demo mode.

---

## 2026-10-31 23:49 — Investigation: are the big model-vs-market gaps value or error?

**Answer: error.** Where the model and the market disagree, the market is right, and nothing we have adds information beyond the closing price. Reproduce with `python -m model.gap_analysis --db var/nfl.duckdb` (`model/gap_analysis.py`, 3 helper tests).

**What was done**: walk-forward analysis of `logreg_v3` against the de-vigged closing moneyline, 1,688 finished games, 2020-2025.
1. **Outcomes follow the market, not the model.** corr(model - market, outcome - market) = -0.012. For the side the model likes more than the market, by size of gap (model / market / actual win rate): gap 3-6% = 0.514 / 0.470 / 0.436; 6-10% = 0.527 / 0.448 / 0.438; 10-15% = 0.538 / 0.417 / 0.339; 15%+ = 0.583 / 0.383 / 0.455. Actual never beats the market's price in any bucket. (Rates sit a few points under the market everywhere; at these sample sizes that is within noise, about 2 points standard error per bucket.)
2. **Shrinking toward the market only hurts.** Log loss of market + w x (model - market): w=0 0.6070 (market), 0.25 0.6091, 0.50 0.6136, 1.0 0.6296 (model). A walk-forward logit blend gives the model a weight of 0.03-0.07.
3. **No feature explains outcomes beyond the price.** Adding one feature to the market's own logit (regular season, walk-forward) changes log loss by between -0.0005 and +0.0015; only the injury skill and line loads are even slightly negative, by amounts well inside noise. All features at once: +0.0054 (overfitting). Our public data is already in the line.
4. **Where gaps come from.** In the 200 largest gaps the logit contributions are Elo (0.29), starting QB (0.21), skill-position injuries (0.14), then small terms. Weeks 17-18 and playoffs are 15% of games but 29% of the 100 largest gaps: teams rest starters or have clinched, the market prices it, the model does not (e.g. 2020 week 17 KC at home vs LAC: model 0.78, market 0.28, KC lost).
5. **The missing-QB hypothesis is false for week 8, 2026**: all 26 starters are listed. The current outliers (LA -265 model 0.80 vs market 0.70; PHI +210) come from Elo and QB history plus injuries the position-group totals only partly capture, not from missing data.

**Consequences**
- A moneyline "edge" from this model is a flag that the model is wrong about something, not a flag for value. Flagged picks are not worth betting, and the agent has been saying so; the honest default answer to "what are the best moneyline bets?" is "none".
- Nothing here changes the earlier conclusion that public box-score data does not beat the closing line, but it removes the hope that a larger gap means a larger edge: the gap carries no information.
- Late-season games (weeks 17+, playoffs) need a rest/clinch signal before any model number is shown for them; the market's own price is the better estimate there.

**Options (not done; need a decision)**
1. Reframe the product: the system reports the market's no-vig probability as its base estimate, uses model/injury/news context only as explanation, and labels model-vs-market gaps "likely model error" (a `gap` field and warning in `scan_slate`, a stricter agent prompt).
2. Look for edges that do not depend on out-predicting the line: line shopping and arbitrage across books, which needs the Odds API (parked), closing-line value tracking, spreads and totals (parked), or props.
3. Keep the model as is and finish the Phase 3-4 work (demo mode, guardrail tests, paper trading) with an honest write-up that includes this result.

---

## 2026-10-31 23:29 — Injury features (logreg_v3) and the news ingest

**What was done**
- `data/injury_load.py`: `python -m data.injury_load --db var/nfl.duckdb --start 2018 --end 2026` builds `game_injuries` (new table), one row per team per game: sum over the injury report of P(miss) (Out 1.0, Doubtful 0.75, Questionable 0.25) times the player's average snap share over his previous 6 games (strictly earlier weeks, from nflverse snap counts), split into `skill_load` (WR/TE/RB/FB), `ol_load` (T/G/C) and `def_load`, plus `n_out`. QBs are excluded (`d_qb` covers them). Players are matched by gsis-to-pfr id, then by name + team; an unmatched player (rookie) counts 0, which under-counts rather than invents. 4,998 rows. Weeks with no report yet (most of the rest of 2026) are 0, i.e. unknown.
- `model/features.py`: `d_inj_skill`, `d_inj_ol`, `d_inj_def` (home minus away). `FEATURES_V3 = V2 + injuries`.
- `logreg_v3` is now the default model (`feat_v3`); `logreg_v2` and `elo_v1` remain selectable. The server resolves a version through `logreg.FEATURE_SETS`.
- `data/news.py`: `python -m data.news --db var/nfl.duckdb` reads four public RSS feeds (ESPN, CBS, Pro Football Talk, Yahoo) into `rag_docs` kind `news`: headline + the feed's own short summary + link only, one document per story and team named, `game_id` = that team's next game within 10 days, same headline from two feeds stored once, existing stories never re-inserted or deleted. First run: 138 feed items to 166 documents (134 linked to a game).
- Team tagging uses nicknames and multi-word cities only. A bare city is ambiguous with colleges (a "UNC nearly upsets No. 1 Miami" story would have been tagged Dolphins), so such stories get no team.
- `get_game_context` now returns, per team, the newest injury report plus up to 3 news stories before kickoff. The agent prompt tells it to use them.
- 130 tests pass; ruff clean (new: injury-load maths and point-in-time, v3 features, RSS parsing/tagging/dedupe/load, news in game context).

**Results (real data, 2020-2025 test seasons, 1,795 games with a line)**

| model | log loss |
|---|---|
| logreg_v3 (with injuries) | 0.6307 |
| logreg_v2 | 0.6322 |
| elo_v1 | 0.6381 |
| de-vigged market close | 0.6102 |

- Injuries help a little: 0.0015 of log loss, better in 5 of 6 test seasons (2022 worse). Coefficients have the right signs: more of the home skill group missing lowers home win probability (-0.14 standardised, the biggest of the three), then defence (-0.06) and line (-0.02).
- Betting at EV >= 3%: 1,213 bets, ROI -8.3% (95% interval -15.8% to -0.9%), against -13.6% for v2. Still negative with the whole interval below zero.
- Live effect: week-8 PHI at +210 fell from EV +27.5% (v2) to +10.5% (v3) because three missing receivers are now in the model. The gap to the market remains about 0.02 log loss. Public box scores plus injuries still do not beat the closing line.

**Decisions made**
- Injury snap share uses games strictly before the report week. The report itself is treated as known pre-game (2018-2024 timestamps; 2025+ approximated at kickoff minus 26 h).
- News cannot be backfilled (an RSS feed only shows the latest items), so it exists only from the first ingest. It is context for the agent, not a model feature or a backtest input.
- Retrieval stays TF-IDF: no embeddings model. News headlines and summaries are short; adding a heavy model dependency was not justified. `rag_docs.embedding` remains empty.

**Known issues**
- Run `python -m data.news` regularly (every few hours) or the news archive goes stale; nothing schedules it yet.
- Feeds publish headlines, so tagging by team name misses stories that use only a player name and mislabels rare cases (e.g. "Giants" baseball). Documents with no team are league news only.
- Injury load treats all positions in a group equally apart from snap share (a kicker-only absence is ignored, an edge rusher and a safety weigh the same per snap).
- 2026 `game_injuries` for games whose week has no report yet are 0 (unknown), which can bias those predictions toward "healthy". Refresh the injury ingest and `injury_load` each week.

**Next steps**
1. Weekly refresh job: nflverse schedule/results, injuries, injury_load, news, then grade picks.
2. Odds API: multi-book prices, open lines, CLV (needs a key).
3. Spread and total markets; guardrail end-to-end test; demo mode.

---

## 2026-10-31 22:59 — Context server and injury reports (RAG)

**What was done**
- `data/injuries.py`: `python -m data.injuries --db var/nfl.duckdb --start 2018 --end 2026` turns nflverse injury reports into `rag_docs` (kind `injury`), one document per team per week (4,552 documents). Players listed Out / Doubtful / Questionable by position and injury; the title flags a quarterback (e.g. `PHI injuries, 2018 week 1: 3 out | QB OUT: Carson Wentz`). Each document carries the `game_id` of that team's game. Rerun replaces injury documents for the loaded seasons; synthetic documents are untouched.
- `published_at` (for point-in-time retrieval): newest `date_modified` capped at kickoff for 2018-2024. The 2025+ files have no timestamp, so those documents use kickoff minus 26 hours (about the Friday report) and say "report time approximate" in the body. The approximation could let a late-week change leak in or hide one; it is flagged, not fixed.
- `rag/index.py`: filter (team, game, kind, as_of) then rank by TF-IDF cosine similarity; newest first with no query. No embeddings model: the corpus is short structured reports, so keyword matching is enough and everything stays offline and deterministic.
- New `context` MCP server (`python -m mcp_servers.context`): `search_context(query, team, game_id, kinds, as_of, limit)` and `get_game_context(game_id, as_of=kickoff)` (the newest report per team for that game, nothing published after kickoff, `missing_teams` when a report is not out yet).
- Agent: `context` added to the orchestrator's servers; the prompt requires `get_game_context` for each pick, stating what the reports say and citing `doc_id`s; picks keep only document ids that actually appeared in a tool result of the run (invented ids are dropped).
- 120 tests pass; ruff clean. New tests cover document building (grouping, QB flag, status filter, timestamps), idempotent load, point-in-time and per-game retrieval, ranking, and the citation filter.

**Live run (week 8, 2026, run 823a3c88e895)**
- The agent scanned the slate, pulled injury reports for the top three, and cited them. Finding: PHI (the +27.5% EV outlier) is missing three wide receivers (DeVonta Smith, Britain Covey, Dontayvion Wicks) and the model, which only sees injuries through the starting QB, cannot know. The agent said the model likely overstates PHI. So the model-versus-market gaps are partly explained by injuries the model ignores.

**Known issues**
- Injuries only. No news/RSS ingest yet, so there are no free-text documents and no embeddings.
- The model still ignores non-QB injuries. A numeric injury-impact feature (e.g. weighted count of Out starters by position) is the natural next model improvement, and the new documents are the data for it (needs a starter definition).
- The agent checked injuries for only the top three picks and listed the other three candidates as unreviewed.
- Report timing for 2025+ is approximate (see above).

**Next steps**
1. Injury-impact features in the model (position-weighted Out/Doubtful starters), test against the market's 0.610 log loss.
2. News/RSS ingest and embeddings.
3. Odds API for multi-book prices and CLV.

---

## 2026-10-31 22:40 — Slate-scan tool

**What was done**
- New model-mcp tool `scan_slate(season, week, model_version?, ev_threshold=0.03, limit=10, include_final=false)`: for every unplayed game of a week it takes the best moneyline price per side across books, the no-vig fair probability (mean over books quoting both sides) and the model's probability for that side, and returns rows ranked by EV with `edge`, `book`, `clears_threshold`, plus `n_games`, `n_scanned` and `skipped` (with reasons). 0.16 s for a 13-game slate. Every number a pick needs is in one row, so the guardrail traces a pick to a single call.
- `logreg.predict_games`: one feature pass for many games (equal to `predict_game`, tested). Elo is also supported via `model_version="elo_v1"`.
- Orchestrator prompt: start with `scan_slate` for week questions, draft picks only from rows that clear the threshold; `fixture` means synthetic, `cache` means real stored data.
- Live run on week 8, 2026 (run d70adebc6f99): 13 games scanned, six sides cleared 3% EV, all six stored with traces and none dropped by the guardrail. The agent again reported the -13.6% backtest ROI (CI -20.8% to -5.9%) and called the picks more likely noise than value; it flagged PHI +210 (model 41.1% vs market 30.9%, EV +27.5%) as a likely model error.
- 112 tests pass; ruff clean.

**Known issues**
- The largest "edges" are probably model mistakes, not value. PHI/WAS is the example; a backup QB that nflverse does not yet list (so `d_qb` is 0) is the first thing to check.
- Moneyline only; spread and total scanning needs the margin model.
- One book (nflverse) so "best price across books" is trivial until the Odds API is added.
- `implied_prob` still reports `result_source: live` (it is pure maths).

**Next steps**
1. Investigate the large-gap games (QB data for upcoming games) and consider shrinking model probabilities toward the market.
2. Odds API for real multi-book prices and CLV.
3. Context/RAG server for injuries and news.

---

## 2026-10-31 22:32 — First live agent run, and three bugs it found

**What was done**
- Live run on `var/nfl.duckdb` works end to end (Claude Code login): the orchestrator called the odds, model and math tools, the hooks logged every call to `tool_calls` (with `result_source`), structured output validated, picks were traced, guardrail-checked and stored in `picks`, and the answer carried honest caveats. ~1 minute per run.
- Bug 1, **timestamps**: Claude Code's MCP client rejects `date-time` strings without a timezone offset, so `get_current_odds` failed on every call. Bare-MCP tests missed it because that client does not validate. Fix: `UtcDatetime` in `contracts/types.py` serialises as `...Z`; naive database times are UTC by convention. `data/nflverse.py` now converts nflverse's Eastern kickoff times to UTC (`kickoff_utc`); real data reloaded.
- Bug 2, **guardrail trace**: valid picks were dropped because `fair_p` comes from `implied_prob`, whose result names no game, so the trace step never attached it. `model_p` and price still need a call that names the game; `fair_p` may match any successful call in the run.
- Change 3, **prompt**: the agent must call `backtest` (2020-2025) before listing picks and put ROI and its 95% interval in the caveats, saying so when the model has no demonstrated edge.
- 108 tests pass; ruff clean.

**Result of the live run (week 8, 2026, three games, run 3fd7851514af)**
- Picks: BUF home -166 (EV +13.4%), DEN home -105 (+9.3%), ATL away +105 (+4.6%), all with `trace_call_ids`. The agent noted the backtest ROI of -13.6% (95% CI -20.8% to -5.9%), concluded no demonstrated edge, and said the picks are more likely noise than value. That is the correct reading; these are paper picks, not recommendations to bet.

**Known issues**
- `implied_prob` labels its result `result_source: live` although it is pure maths; the agent then wonders whether data is synthetic. Cosmetic; it should be `computed` or `fixture`-free.
- The agent checks only the games it is asked to; no "scan the whole slate" tool yet, and a model-vs-market gap this large for one game (BUF 0.71 vs 0.60) is itself a warning sign of model error.
- `nflverse` is one book, one consensus line; no line shopping or CLV.
- Picks from this test run are in `var/nfl.duckdb` (gitignored); grade them after the games with `python -m model.grading --db var/nfl.duckdb`.

**Next steps**
1. Odds API (per-book prices, open lines, CLV) and a slate-scan tool.
2. Context/RAG server for injuries and news.
3. Guardrail end-to-end test with an injected fabricated number; demo mode (record and replay).

---

## 2026-10-31 15:56 — logreg_v2 served by model-mcp

**What was done**
- `mcp_servers/model.py` now serves `logreg_v2` (the default when no `model_version` is given) and `elo_v1`. `VERSIONS` lists them; add new models there.
- `predict`: rebuilds point-in-time features from games that kicked off before the game (and before `as_of`), fits on finished games from earlier seasons, predicts. Same setup as the walk-forward backtest, and it never reads the game's own result. About 0.13 s per call on the real database. `pred_margin` is empty for logreg (Elo still returns one).
- `backtest` with logreg runs `logreg.walk_forward` from the requested start season through the existing betting backtest. `model_info` reports kind, `feat_v2`, training cutoff and walk-forward log loss / Brier / game count (0.632 / 0.221 / 1,795 on the real data).
- A model needs at least ~200 finished games from earlier seasons; otherwise the tool says to use `elo_v1` (first season of a database).
- 106 tests pass; ruff clean. Existing Elo tests now ask for `elo_v1` explicitly; new tests cover default version, history requirement, no-lookahead (rewriting later scores leaves the prediction unchanged) and the backtest.

**Decisions made**
- The model is refit per call rather than pickled to an artifact: no stale or version-fragile files, and the fit is cheap. Revisit if latency or data size grows.
- `model_versions` and `predictions` tables are still not written; `model_info` computes its numbers on demand.

**Known issues**
- Upcoming games without a listed starter use an average QB, so their `d_qb` is 0 (probabilities lean on Elo and team form).
- Live agent run still unverified (needs `ANTHROPIC_API_KEY` or a fresh Claude Code login). To use real data: `DB_PATH=var/nfl.duckdb`.
- The model has no edge over the closing line, so the agent should usually return no picks; that is the correct answer, not a bug.

**Next steps**
1. Live agent run on `var/nfl.duckdb`; confirm `tool_calls` and the guardrail with a real model.
2. Odds API for per-book prices, open lines and CLV.
3. Context/RAG server for injury and news text.

---

## 2026-10-31 15:32 — Starting-QB feature

**What was done**
- New table `game_qbs` (game, team, starting QB id/name) in `contracts/schema.sql`; `data/nflverse.py` fills it from the schedule's `home_qb_id` / `away_qb_id` (4,726 rows, 151 QBs). Rerun `python -m data.nflverse` to refresh.
- `model/features.py`: new feature `d_qb`, home QB minus away QB. Each QB carries a decayed (0.92 per game he plays) sum of passing EPA and dropbacks (attempts + sacks), shrunk toward an average QB with a 100-dropback prior, so a new starter starts near zero. State updates only after the game. A missing starter counts as an average QB.
- Tests: schema, `game_qbs` ingest, and a QB leakage test (rewriting a game's own QB stats changes only later games). 102 pass; ruff clean.

**Results (same test seasons, 2020-2025, 1,795 games with a line)**

| model | log loss |
|---|---|
| logreg_v2 (with QB) | 0.6322 |
| logreg_v1 | 0.6358 |
| elo_v1 | 0.6381 |
| de-vigged market close | 0.6102 |

- QB gives about 0.0036 of log loss, better in 5 of 6 full seasons (e.g. 2021: 0.652 to 0.644). `d_qb` is the second-largest coefficient (0.30 standardised, after Elo 0.45), and it takes weight from the EPA team features.
- The gap to the market is still 0.022. Betting at EV >= 3%: 1,183 bets, ROI -13.6% (95% interval -20.8% to -5.9%), worse than v1's -9.5%. Better probabilities did not turn into better bets; with intervals this wide the two ROIs are not distinguishable, but neither is anywhere near profit.

**Decisions made**
- The starter comes from the nflverse schedule, which lists the QB who actually started. That is knowable shortly before kickoff and the closing line reflects it, so it is a fair comparison, but it is not known days ahead. Do not use `d_qb` for bets placed before inactives are announced.
- Not wired into model-mcp yet (it still serves Elo).

**Known issues**
- Upcoming games have no starter yet (272 team rows missing), so `d_qb` is 0 for them until nflverse lists one.
- No injuries (other than the QB), weather, travel, coaching or market-aware features.

**Next steps**
1. Serve `logreg_v2` from model-mcp (persist a fitted model, fill `model_versions`) so the agent uses it.
2. Odds API: open lines, per-book prices, CLV.
3. Live agent run (needs a working API login).

---

## 2026-10-31 15:20 — Point-in-time features and logistic regression

**What was done**
- `model/features.py`: one pass over games in kickoff order; each game's features come from state built only from earlier games, then its own result is added. Features (home minus away): Elo log-odds, exponentially weighted offensive EPA, EPA allowed, point margin, rest days, playoff flag. Averages shrink by half between seasons.
- `model/logreg.py`: `logreg_v1`, standardised logistic regression (C=0.3), walk-forward by season (train on all earlier seasons, predict the next; first test season 2020).
- `run_backtest` now accepts `probs` and `model_version`, so any model plugs into the same betting backtest.
- Leakage test: rewriting a game's result and box score and everything after it leaves that game's features and all earlier ones unchanged, while later games do change. 100 tests pass; ruff clean.

**Results (real data, 2020-2025 test seasons, 1,795 games with a line, moneyline)**

| model | log loss |
|---|---|
| logreg_v1 | 0.6358 |
| elo_v1 | 0.6381 |
| de-vigged market close | 0.6102 |

- logreg beats Elo in 4 of 6 full seasons but by about 0.002, which is noise-sized. Both are far from the market (0.025 behind).
- Betting where logreg shows EV >= 3%: 1,220 bets, ROI -9.5% (95% interval -16.8% to -2.0%). At 6%: 1,037 bets, -11.2%. Same shape as Elo; more selective thresholds do not help because the model is mostly noisier than the market, not biased in a useful direction.
- Standardised coefficients (fit through 2024): Elo 0.55, offensive EPA 0.24, rest 0.06, EPA allowed 0.07, margin 0.03. Elo dominates; EPA adds a little.

**Decisions made**
- The model is deliberately independent of the market. Feeding it the line would mostly reproduce the line and make a backtest meaningless.
- Not registered in the model MCP server yet; `predict` still serves Elo.

**Known issues**
- No quarterback signal. The market prices the starting QB heavily, and that is the most likely source of the gap. Needs the pre-game starter (nflverse schedule has `home_qb_id` / `away_qb_id`, not ingested yet) and a rolling QB EPA.
- No injuries, weather, travel or coaching features. No hyperparameter search (tuning on test seasons would leak).
- Conclusion for now: with public box-score data we do not beat the closing line. The write-up should say so plainly.

**Next steps**
1. Ingest starting QBs; add a rolling QB EPA feature and re-run.
2. Serve `logreg_v1` from model-mcp (persist a fitted model, fill `model_versions`).
3. Odds API for open lines and CLV.

---

## 2026-10-31 14:57 — Real data from nflverse

**What was done**
- `data/nflverse.py`: `python -m data.nflverse --db var/nfl.duckdb --start 2018 --end 2026` loads schedules/results, team stats (points, rest, yards, turnovers, offensive EPA per play; defensive EPA is the opponent's offensive EPA), QB game logs, odds and the team `name_map`. About 20 seconds. A rerun replaces nflverse rows for the loaded seasons in one transaction and leaves synthetic rows, other odds sources and the decision log alone.
- Result in `var/nfl.duckdb`: 2,499 games (2018-2026; 2026 is in progress, 108 final + the rest scheduled), 4,998 team-stat rows, 5,283 QB logs, 14,178 odds rows (2,363 games have a line), 33 name_map rows. All `is_synthetic = FALSE`.
- 2025/2026 data is missing from `nfl_data_py` (HTTP 404 / library NameError), so `_pbp` and `_weekly` fall back to the nflverse release parquet files. The newer player-stats file carries its own `game_id`, which is dropped before mapping.
- 97 tests pass (offline: odds signs, contract fit, EPA wiring, OAK to LV, idempotent reload).

**First real backtest (Elo `elo_v1`, 2019-2025, 1,960 games, moneyline)**
- Log loss 0.636 against 0.608 for the de-vigged market close on the same games. Brier 0.222.
- 1,425 bets at a 3% EV threshold: ROI -8.9%, 95% interval -15.6% to -1.9%. CLV not available (see below).
- Reading: Elo is clearly worse than the market and the losing ROI is statistically distinguishable from zero. There is no edge here. This is the honest baseline to beat.

**Decisions made**
- Real data goes in its own file (`var/nfl.duckdb`), separate from `var/sea.duckdb` (synthetic), so a real model can never be trained on or evaluated with fake rows.
- Franchise moves are canonicalised (OAK to LV, SD to LAC, STL/LAR to LA) in team columns; `game_id` keeps nflverse's spelling. Every mapping is in `name_map`.
- Spread: nflverse `spread_line` is positive when home is favoured, so home handicap = -spread_line.

**Known issues**
- nflverse has ONE consensus line per game, no per-book prices and no open/close history. So CLV is empty on real data and "best price across books" has nothing to choose from. The Odds API (Phase 2) is needed for both.
- 2018-2019: 8 games per season have no play-by-play EPA.
- 2026 games already played have partial EPA (216 of 544 team rows at load time; reload to refresh).
- The orchestrator's MCP servers can already read `var/nfl.duckdb` (`DB_PATH`), but the live agent run is still unverified.
- Player name matching for injuries/news (RSS to RAG) is not done; `name_map` has teams only.

**Next steps**
1. Logistic regression on point-in-time features (team EPA, rest, QB), judged against the 0.608 market log loss.
2. Odds API ingest for open/close and per-book prices.
3. Live agent run on real data.

---

## 2026-10-31 14:51 — Grading job and Streamlit shell

**What was done**
- `model/grading.py`: `python -m model.grading` fills `pick_outcomes` for picks on final games: win/loss/push at the pick's line (moneyline, spread, total), flat 1-unit profit, closing line and best closing price, and CLV (mean no-vig closing probability across books minus implied probability at pick time). CLV is left empty for spread/total when the closing line differs from the pick's line. Re-running grades nothing twice.
- `app/main.py`: Streamlit page with a question box (runs the orchestrator), the answer and caveats, a run selector, ranked pick cards (EV, edge, model vs fair, reasoning, graded result), a "DEMO DATA" warning for synthetic picks, and an expander listing the tool calls behind the run. Reads the database with short read-only connections.
- 13 new tests (grading cases, grade-once, app render via Streamlit AppTest). 92 pass; ruff clean.

**Known issues**
- Neither the app's "Run agents" button nor the orchestrator has run live (no working API login yet).
- Spread/total CLV ignores line movement; a line-aware CLV is still to do.

**Next steps**
1. Live run (needs `ANTHROPIC_API_KEY`), then check `tool_calls` and `picks` fill.
2. Feature pipeline + logistic regression; spread/total backtest.
3. Real data ingest (nflverse) and `name_map`.

---

## 2026-10-31 14:50 — Orchestrator and decision log

**What was done**
- `agents/decision_log.py`: `DecisionLog` writes `agent_runs` and `tool_calls`. Each write opens and closes its own connection, because the MCP servers hold read-only connections in other processes and DuckDB does not allow a writer and readers on one file together.
- `agents/orchestrator.py`: one Claude Agent SDK session (`claude-sonnet-5-5`) with the stats, odds and model servers over stdio, no built-in tools, and Pre/PostToolUse hooks feeding the decision log. Run with `python -m agents.orchestrator "question"`.
- `tests/test_decision_log.py`: 2 tests.
- `agents/guardrail.py`: `check_picks` accepts a `Pick` only if every `trace_call_id` is a successful call of the same run and its `price_american`, `model_p` and `fair_p` appear as numbers in the cited results (tolerance 5e-4). 3 tests (accept, fabricated number, unknown/failed call). 77 pass in total; ruff clean. Probabilities may also match as their complement (away/under).
- `agents/picks.py`: the model returns a `DraftAnswer` (summary + draft picks with game, side, price, model_p, fair_p, reasoning). Code computes edge and EV, attaches `trace_call_ids` by finding logged calls that mention the game and carry one of the numbers, validates with `Pick`, runs the guardrail, stores survivors in `picks` (best EV first) and lists drops as caveats. The orchestrator now uses a JSON-schema `output_format` and returns an `OrchestratorAnswer`. 2 tests; 79 pass. Live path still unverified (see above).

**Known issues**
- NOT verified end to end: the live run failed with "OAuth session expired" (the SDK uses the Claude Code login). Set `ANTHROPIC_API_KEY` in `.env` (or log in again) and rerun against `var/sea.duckdb` (`python -m data.synthetic --db var/sea.duckdb --seed 42`).
- Hook payload field names (`tool_name`, `tool_input`, `tool_response`, `error`) come from the SDK types, not from a real run yet.
- No sub-agents, guardrail or `picks` extraction yet; the answer is free text.

**Next steps**
1. Get a live run working; check that `tool_calls` fills.
2. Guardrail: reject numbers not traceable to `tool_calls`; produce validated `Pick`s.
3. Add the context/RAG tool server.

---

## 2026-10-27 (later) — MCP servers and Elo baseline

**What was done**
- `mcp_servers/stats.py`, `odds.py`, `model.py`: one server each, exposing exactly the tools in `contracts/tools.py` (a test enforces it). Run one with `python -m mcp_servers.stats` (stdio; database from `$DB_PATH`). Each tool takes one request model and returns one response model; the logic lives in plain functions so tests and other code can call it directly.
- `mcp_servers/common.py`: read-only `Database` helper; `@tool_errors` turns expected errors into readable tool errors; a missing database now says how to create one.
- `model/elo.py`: Elo baseline (`elo_v1`, 538-style, home edge 48, season reversion). Point-in-time: a prediction uses only games that kicked off earlier (tested by rewriting future scores).
- `model/backtest.py`: walk-forward moneyline backtest. Bets at the earliest odds, best price across books, flat 1 unit, one bet per game when EV >= threshold; log loss, Brier, ROI with 95% bootstrap interval, CLV.
- Verified over real stdio subprocesses as well as the in-memory client. 72 tests pass; ruff clean.
- First backtest on synthetic 2023: 272 games, log loss 0.641 (coin flip = 0.693), 211 bets, ROI -7.7% (95% interval -26% to +13%), CLV -1.1 points. That is the expected shape: the model has real signal but no edge over the market.

**Decisions made**
- The installed SDK is `mcp` 2.x, where `FastMCP` is now `MCPServer` (`from mcp.server.mcpserver import MCPServer`). The README and plan say FastMCP; this is the same idea under a new name.
- Plain exceptions are hidden from the caller by `MCPServer` (it returns only "Error executing tool X"), so every tool is wrapped with `@tool_errors`. New tools must use it.
- Tool arguments are nested under a `request` key, e.g. `{"request": {"game_id": "..."}}`.
- `result_source` is `fixture` for synthetic rows and `cache` for real rows served from the local database (`live` is reserved for real Odds API calls).

**Known issues**
- Backtest supports moneyline only; `predict` returns a margin but no total.
- Betting 211 of 272 games at a 3% threshold shows the Elo model is noisier than the market. The threshold and a calibration step belong to the Evaluation owner.
- `model_info` returns no metrics yet (the `model_versions` table is not populated).
- `mcp>=1.0` in `pyproject.toml` is too loose: v1 code does not run on 2.x. Pin to `mcp>=2.3,<3` once the team agrees.
- Last push: `b92b5d9` (MCP servers) on origin/main.

**Next steps**
1. Minimal orchestrator with the Claude Agent SDK that connects to these three servers and answers one question end to end, with decision-log hooks.
2. Pin the `mcp` version; add a context/RAG tool server.
3. Evaluation: logistic regression, spread/total markets, calibration.

---

## 2026-10-27 — Synthetic data generator

**What was done**
- `data/synthetic.py`: `generate(seed, seasons, weeks, upcoming_last_week)` builds games, team_stats, player_logs, name_map, odds and rag_docs. Default is 2021–2023, 18 weeks, 16 games a week: 864 games, 1,728 team-stat rows, 20,736 odds rows, 200 RAG docs. `load()` inserts into DuckDB and replaces earlier synthetic rows (real rows are never touched). Run with `python -m data.synthetic --db var/sea.duckdb --seed 42`.
- The fake world: each team has a latent strength that drifts between seasons; margin = 5 pts per strength unit + 2 pts home edge + noise (sd 13.5). Two books price from the true probability plus noise and a 4.5% margin, at an open and a close snapshot. The final week of the last season is an upcoming slate with no scores and no closing line.
- `tests/test_synthetic.py`: 14 tests (determinism, flags, ids, schedule, contract validation, odds shape, realistic vig, favorites/home win rates, reload behaviour). 51 tests pass in total; ruff clean.

**Decisions made**
- Strength scale 5 pts per unit (4 gave favorites winning only about 57%, too low).
- Players are one QB per team only, so player_logs is thin by design.

**Known issues**
- Schedule is simplified: every team plays every week (no byes) and pairings are random.
- No injuries are linked to results; RAG docs are templated text and have no embeddings yet.
- Last push: `88950e6` (synthetic generator) on origin/main.

**Next steps**
1. Stub the three MCP servers over this data (stats, odds, model).
2. Elo model + walk-forward backtest on synthetic data (Evaluation).
3. Minimal orchestrator and skeleton page.

---

## 2026-10-27 — Contracts v0 written (not yet committed)

**What was done**
- `contracts/schema.sql`: 14 tables + `line_history` view (reference data, odds snapshots, model/features/predictions, RAG docs, and the decision log: `agent_runs`, `tool_calls`, `picks`, `pick_outcomes`, `lessons`). CHECK constraints on market/side/price/status; `is_synthetic` on every table that can hold fake data. No foreign keys (DuckDB limits); relations are documented in comments.
- `contracts/tools.py`: request/response models and a `TOOLS` registry for the 9 README tools plus `recall_lessons` / `propose_lesson`.
- `contracts/pick.py`: `Pick` validates side-vs-market, line rules, `edge = model_p - fair_p`, EV recomputed from price, EV >= threshold, and a non-empty `trace_call_ids`.
- `contracts/agents.py`: `AgentRequest`, `AgentResponse`, `OrchestratorAnswer` (carries the responsible-use disclaimer).
- `contracts/odds.py`: American to decimal / implied, two-way de-vig, EV. `contracts/types.py`: enums and the canonical `game_id` (`2024_05_DEN_LV`).
- `data/db.py`: `connect()` / `init_schema()` for DuckDB.
- Tests: 37 pass locally (odds math with known values, contract validation, schema creation, CHECK constraints, Pick fields match the `picks` columns). Ruff clean.
- Last push: `dd2d70e` (contracts v0) on origin/main.

**Decisions made**
- `line_history` is a view over `odds` snapshots, not a separate table.
- Odds conversions live in `contracts/odds.py` so the Pick validator, odds-mcp and backtest share one implementation.
- Ruff `C408` ignored in `tests/`.

**Known issues**
- Contracts are v0 and still need the 45-minute team review before they're frozen.
- `rag_docs.embedding` is `FLOAT[]` with no fixed dimension; `rag/` decides the embedding model.
- Name-mapping rules, and how `game_id` is reconciled between nflverse and the odds API, are not designed yet.
- `GetCurrentOddsRequest` accepts either a `game_id` or `season`/`week`; the odds-mcp must reject neither-given.

**Next steps**
1. Commit and push; confirm CI passes.
2. Synthetic data generator that fills the schema, with a test that it validates against the contracts.
3. Stub the three MCP servers on synthetic data, then a minimal orchestrator and the skeleton page.
4. Hold the contract review with the team.

---

## 2026-10-26 (evening) — Repo scaffolded

**What was done**
- Created package dirs (`contracts data mcp_servers rag model agents app`), `tests/`, `docs/`, `var/`.
- Added `pyproject.toml` (deps + dev extras), `.gitignore`, `.env.example`, `Dockerfile`, `docker-compose.yml`, GitHub Actions CI (ruff + pytest), placeholder Streamlit page, `docs/CONTRIBUTING.md`, and a smoke test that every package imports.
- Local `.venv` on Python 3.12: install OK, 8 tests pass, ruff clean.
- Last push: `a848fb4` (scaffold) on origin/main; a follow-up commit restored three lines from the original `.gitignore` that the scaffold had overwritten (`data/raw/`, `cache/`, `.DS_Store`).

**Decisions made**
- MCP servers live in `mcp_servers/`, not `mcp/`, so they can't shadow the `mcp` SDK.
- Python pinned to `>=3.11,<3.14`.

**Known issues**
- Python 3.14 (this machine's default) can't install the deps because `nfl_data_py` pins an older numpy. Use 3.12.
- Docker build and the CI workflow have not been run.
- `claude-agent-sdk>=0.1` and `mcp>=1.0` are loose lower bounds; pin exact versions once the skeleton works.

**Next steps**
1. Commit and push the scaffold; confirm CI passes on GitHub.
2. Pick staffing variant and owners; get an Odds API key.
3. Write `contracts/schema.sql`, the Pydantic tool models and the `Pick` object.
4. Build the synthetic data generator and odds math with tests.

---

## 2026-10-26 (later) — Core decisions made

**What was done**
- Recorded the decisions in `PLAN.md`. Nothing is committed or pushed yet.

**Decisions made**
- League: NFL. Agent framework: Claude Agent SDK.
- Database: DuckDB only behind a thin data-access module (Postgres/pgvector can be swapped in later).
- Odds: nflverse closing lines for backtests, The Odds API free tier for current odds, frozen fixtures for the demo.

**Known issues**
- Odds API pricing came from third-party sources and conflicts on whether the free tier includes historical data. Needs checking against the provider's own page.

**Next steps**
1. Pick the staffing variant and area owners.
2. Get an Odds API key and confirm the free-tier terms.
3. Scaffold the repo, then freeze the contracts.

---

## 2026-10-26 — Repo cloned, plan and tracking docs written

**What was done**
- Cloned `Compati/Sports-edge-agents` into `apps/sports-edge-agents` (it contained only `README.md`).
- Planned the build: phases for the 6-week timeline, a four-person split, a solo plan, and a hybrid where one person builds a foundation and the others join by phase.
- Added the plan for a decision log (agent runs, tool calls, picks, graded outcomes, model versions, lessons) so past predictions feed back into the project.
- Added the plan for a narrow, read-mostly memory tool for the orchestrator, and an offline demo mode (local model on past data, frozen odds, replayed LLM transcripts, no API calls).
- Created `PLAN.md` and `NOTES.md`.
- Last push: none yet (nothing committed).

**Decisions made**
- None final. Recommendations: NFL, Claude Agent SDK, DuckDB only. All still open in `PLAN.md`.

**Known issues**
- No code yet. Owners for areas A–D and the staffing variant are undecided.

**Next steps**
1. Settle the open decisions in `PLAN.md` (league, framework, database, staffing, odds API).
2. Scaffold the repo layout, CI and `docker-compose`.
3. Freeze the contracts: schema (incl. decision-log tables), MCP tool signatures, agent I/O and the `Pick` object.
4. Build the synthetic data generator and odds math, then the skeleton that answers one question end to end.
