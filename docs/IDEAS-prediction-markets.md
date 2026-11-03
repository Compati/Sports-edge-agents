# Idea: prediction markets (Kalshi, Polymarket)

Status: **built 2026-11-02** as agent tools (see NOTES.md and README, "Kalshi and Polymarket tools").
Verified against the live public APIs: Kalshi `GET /trade-api/v2/markets?series_ticker=KXNFLGAME&status=open`
(two "<team> wins" binary markets per game, prices in dollars, no key) and Polymarket Gamma
`GET /events?series_id=12185&closed=false` (slug `nfl-<away>-<home>-<date>`, `moneyline` market, outcomes in
away/home order, no key). The agents read them through the `exchanges` server and weigh them themselves; they are
not blended into a probability and not used for line shopping. The notes below are the original plan, kept for the
open decisions (fees are still ignored; exchange quotes do not count toward the 3-book strong tier; far-dated
Polymarket books are flagged unusable by spread and depth).

## Why

Both exchanges list NFL game contracts ("Will NYJ win?"). A contract price in cents is an implied
probability with no sportsbook vig, and exchange prices are often sharp. They could give the agents a
second, independent view of the market next to the sportsbook consensus.

## Facts to verify before building

- Kalshi: public REST market data (prices, order book, volume) readable without an account? Fee schedule.
- Polymarket: metadata API (Gamma) plus order-book API (CLOB), public reads? Which NFL markets exist.
- Rate limits, data terms, and whether reading from the US is fine.
- Contract wording: does "win" include overtime? How are ties handled?

## How it would plug in

1. **Ingest** (`data/kalshi.py`, `data/polymarket.py`, modeled on `data/odds_api.py`): match each contract to a
   `game_id` (team-name map), take the mid-price or ask as a probability, write rows to `odds` with
   `book='kalshi'` and a distinct `source`. Add as a `data.refresh` step and to the cloud workflow, and to
   `collected/` if it cannot be rebuilt.
2. **Use in the agent**, least to most ambitious:
   - **Cross-check (recommended first):** show the exchange probability next to the sportsbook consensus in
     `scan_slate` and the market view; agents mention large gaps the way they mention model gaps.
   - **Extra consensus input:** add it to the fair-probability average. Riskier if the market is thin.
   - **Line shopping:** not recommended. We only recommend, and trading on these platforms depends on the
     user's state and eligibility.
3. **Guardrail:** unchanged. The data arrives through a logged tool call, so quoted numbers still trace.

## Decisions to make

- Does an exchange quote count toward the 3-book minimum for a strong tier? (Suggested: no, until we see how thin.)
- Liquidity filter: skip quotes with a wide spread or low volume.
- Binary-contract probabilities do not need de-vigging, but the bid-ask spread and Kalshi fees do matter.
- New MCP tool or extend the odds server? (Suggested: extend the odds server's `get_current_odds`.)

## Suggested first step (about a day, read-only)

A throwaway script: fetch this week's NFL markets, map them to `game_id`s, and print the exchange
probability beside our consensus for each game. If the gaps look informative or the exchange tightens
our estimate, wire it in; if the markets are thin or noisy, drop it.

## Timing

Post-demo unless the prototype is quick. Code freeze is 25 Nov; no new features after that.
Related parked item: spreads and totals (rerun `model.gap_analysis` on historical lines first).
