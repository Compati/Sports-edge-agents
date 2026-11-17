# Hosting the app publicly

Goal (course requirement): a live URL anyone can open. The app is built so that is safe to do:

| What a visitor can do | What needs the passcode |
| --- | --- |
| Read the Predictions, Performance and Weekly report tabs (live data) | Run the agents live (spends Anthropic credit) |
| Replay a recorded run of real Week 9 data (the guardrail re-checks it live) | |

A locked visitor never sees the owner's logged questions: the Run tab shows only their own replay. Every run you can
see has a **Download this run (JSON)** button (question, answer, every tool call, picks). Use it before a restart:
the hosted database lives on the host's disk and a restart or redeploy wipes it.

A visitor's replay is written to a database of their own (`var/replays/<id>.duckdb`), never the live one. The passcode
check is constant-time, limited to 5 tries per session, and an unset `APP_PASSCODE` means nobody can unlock.
Unlocked sessions are limited to `MAX_LIVE_RUNS` (default 5) live runs.

## How a cold start works (`data/bootstrap.py`)

The database file is never in git, and rebuilding eight seasons of play-by-play on a free host runs out of memory. History
does not change, so the repo carries a compact snapshot (`deploy/history.duckdb.gz`, about 1.2 MB). On start the app:

1. restores the snapshot, 2. imports `collected/` (prices, exchange quotes, news, picks, kept current by the scheduled
GitHub runs), 3. runs only the free refresh steps for the current season (results, injuries, news, grading, lessons).
It never calls the Odds API, Kalshi or Polymarket. Measured locally: about 18 seconds. Rebuild the snapshot only after a big
change to history: `python -m data.bootstrap snapshot --src var/nfl.duckdb`, then commit it.

## Deploy on Streamlit Community Cloud (you do these clicks; I cannot sign in for you)

1. Open https://share.streamlit.io and sign in with the GitHub account that owns the repo. Authorize access to the private
   repository when asked.
2. **Create app** -> repository `Compati/Sports-edge-agents`, branch `main`, main file path `app/main.py`.
3. **Advanced settings**: Python **3.12** (the project needs 3.11-3.13), and paste your secrets (start from
   `.streamlit/secrets.toml.example`): `PUBLIC_MODE`, a long random `APP_PASSCODE`, and `ANTHROPIC_API_KEY`.
   Use an API key with a spend limit; it is only ever used after the passcode is entered.
4. Deploy. The first start installs `requirements.txt` and builds the database (a couple of minutes).
5. Set the app URL (Settings -> General) to something presentable, and put it in README.md.

## Checklist after deploying

- [ ] Open the URL in a private window (not signed in): the page loads, the header says "public demo", and there is no
      "Run agents" button, only "Replay recorded run".
- [ ] Click **Replay recorded run**: an answer, three picks and the agent activity table appear.
- [ ] Predictions, Performance and Weekly report tabs show data.
- [ ] Enter a wrong passcode: "Wrong passcode." Enter the right one: "Run agents" appears. Do one live run and check it
      completes (this is the part I could not test off-Docker: see Known limits).
- [ ] The newest sportsbook price date in the header is recent.

## Keeping it current

Pushing to `main` redeploys the app, and the scheduled GitHub runs commit fresh data to `collected/`, so the app rebuilds
with newer prices after each of them (about 18 seconds). Free apps go to sleep after a period of inactivity: open the URL a
few minutes before presenting so it is awake (and check the current sleep policy in Streamlit's docs).

Note the freshness tool: if the newest sportsbook price is more than 6 hours old, `predict_slate` caps confidence and the
agents say so. On a hosted copy that is the normal state between scheduled runs, and it is honest to show it.

## Known limits (say these in the presentation, do not hide them)

- Not yet verified on Streamlit Cloud itself: that the bundled Claude CLI runs there (the unlocked live run), and the memory
  headroom (free apps are small, about 1 GB). Replay and the read-only tabs do not need the CLI.
- The hosted copy is a read-mostly demo: live prices are as fresh as the last scheduled commit, not real time.
- Free hosts can restart at any time; visitor replays and any live-run history in `var/` do not survive a restart
  (download runs you want to keep, see above). Every push to `main` redeploys, including the scheduled data commits.
- Fallback if Streamlit Cloud will not work: the Dockerfile is a complete image (`docker build`, run with `PUBLIC_MODE=1`,
  `APP_PASSCODE`, `ANTHROPIC_API_KEY`, port 8501) for any container host.
