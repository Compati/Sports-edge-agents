# Week 9 (2026) results: first graded week of the agent

Scope: the first week the scheduled picker ran end to end and was graded. 15 games, one pick each, all made before
kickoff (early run: JAX@BAL, CIN@ATL; Sunday run: the other 13). Source: `game_predictions` and
`game_prediction_outcomes` in the database, graded with `python -m model.prediction_grading --db var/nfl.duckdb`.

## Headline

| | Agent | Market baseline |
|---|---|---|
| Correct | 14 / 15 (93%) | 14 / 15 (93%) |
| Brier score (lower is better) | 0.1213 | 0.1195 |
| Points (+confidence right, -confidence wrong) | +57 | n/a |

Other probability sources on the same games: exchanges (Kalshi/Polymarket) 0.1174, books 0.1195, our model 0.1236.

**The agent did not beat the market, and could not have.** It picked the market favourite in all 15 games (zero
picks against the market), so its winners are the baseline's winners. The only thing it changed was confidence: it
lowered one game from the baseline (that pick hit), which is why its Brier is 0.002 worse than the baseline's.

## Games

Score is away-home; "Mkt P" is the market win probability of the picked team.

| Game | Score | Pick | Conf | Mkt P | Result |
|---|---|---|---|---|---|
| JAX @ BAL | 33-10 | JAX | 6 | 80% | right |
| CIN @ ATL | 34-17 | CIN | 3 | 61% | right |
| DEN @ CAR | 26-21 | DEN | 2 | 60% | right |
| DAL @ IND | 27-23 | DAL | 4 | 66% | right |
| NYJ @ KC | 12-35 | KC | 7 | 80% | right |
| DET @ MIA | 19-9 | DET | 5 | 73% | right |
| CLE @ NO | 22-23 | NO | 4 | 67% | right |
| NYG @ PHI | 19-11 | NYG | 2 | 58% | right |
| LA @ WAS | 20-13 | LA | 4 | 67% | right |
| HOU @ LAC | 44-22 | HOU | 4 | 68% | right |
| GB @ NE | 45-27 | NE | 3 | 61% | **wrong** |
| ARI @ SEA | 3-17 | SEA | 6 | 78% | right |
| LV @ SF | 17-38 | SF | 6 | 79% | right |
| TB @ CHI | 24-27 | CHI | 4 | 70% | right |
| BUF @ MIN | 23-6 | BUF | 3 | 61% | right |

## Calibration

| Confidence band | n | Hit | Implied by confidence |
|---|---|---|---|
| Low (1-3) | 5 | 80% | 60% |
| Mid (4-6) | 9 | 100% | 71% |
| High (7-10) | 1 | 100% | 82% |

The picks hit more often than the confidence claimed in every band. The market's own average win probability for
the 15 picked teams was 68.6%, so about 10.3 wins were expected and 14 happened. With 15 games the standard
deviation of the win count is about 1.7, so this week was roughly two standard deviations lucky. The agent was
underconfident, but one week cannot tell luck from a real pattern. Groups under 8 games are noise by our own rule, and
every band here except mid is under 8.

## What this does and does not show

- **Shows:** the pipeline works unattended: scheduled runs, one pick per game, no double picks, grading, and the
  report all produced results. Two independent markets (books and exchanges) agree closely, and the exchanges were
  marginally closer to the outcomes.
- **Does not show:** any skill beyond the market. A market-following agent that wins 93% in a week mostly reflects
  favourites winning. The earlier 2020-2025 backtest (model log loss 0.6296 vs market 0.6070) is still the best evidence:
  public box scores plus injuries do not beat the closing line, and the agent is designed around that (start from the
  market, deviate only on decisive news or a lesson).
- **Not measured yet:** value of the agent's extra layers (news, injuries, lessons). That needs picks that differ
  from the market, which the prompt allows only rarely, and lessons, which need 8+ graded games per group.

## Caveats

- n = 15 games, one week. No conclusion about edge, ROI or calibration is supported.
- No money was staked; this is prediction grading only. No closing-line or ROI figures are included.
- Cost per run is not in this data: Week 9's runs predate the cost tracking added in PR #5.
- Exchange quotes carry a thin-market flag; the exchange Brier is on the games where a usable quote existed.

## Next

1. Week 10 picks (Thursday run), then re-grade. Keep adding rows to this table each week.
2. First lessons around week 11-12 (8+ graded games per group); watch for the first pick against the market and grade it
   separately.
3. One live run to read the real cost per run, then compare model choices (`SEA_MODEL`, `SEA_SUBAGENT_MODEL`).
4. At about 50 graded games, the verdict in `model.slate_report` becomes meaningful.
