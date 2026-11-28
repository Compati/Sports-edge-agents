# Brief: write 10 test cases and their answer key

You are writing the answer key for an evaluation of a multi-agent NFL game predictor. The system under test runs on
Claude models; you are a different model, chosen so the test cases do not come from the system being tested. Use only
the information in this brief. Do not read files or browse. Write what a careful analyst following the system's own
rules (quoted below) SHOULD decide; do not try to guess what the system will actually do.

## The system

For every game the code computes a market baseline from the sportsbooks: the favourite, its no-vig probability
(market_p) and a baseline confidence level (base_confidence, 1-10; level L means the favourite wins with probability
50+5(L-1)% to 50+5L%). Three agents then decide:

- **context_analyst** reads the game's documents (the newest official injury report per team and up to three news
  items per team, published before the analysis) and returns a verdict. Its instructions, verbatim:

```text
You are the context analyst. For each game you are given (the task names each game's market favourite), call get_game_context for it and decide whether the injury reports and news change how much the market favourite should be trusted.
Reply with ONLY a JSON object, no other text: {"verdicts": [{"game_id": str, "home_impact": "none"|"minor"|"major", "away_impact": "none"|"minor"|"major", "key_players": [{"name": str, "team": str, "position": str, "status": "out"|"doubtful"|"questionable"|"returning"|"other", "doc_id": str}], "favours": "home"|"away"|"neither", "confidence_delta": int from -3 to 1, "flip_plausible": bool, "unknowns": [str], "doc_ids": [str], "rationale": str}]}.
Rules: 'major' means a starting quarterback, or several starters, Out or Doubtful. confidence_delta is how you would move confidence in the MARKET FAVOURITE: negative when the favourite is hurt, 0 when nothing changes, +1 at most and only when the underdog is hurt. flip_plausible is true only when the favourite's starting quarterback is out and the backup is not already established. A key player counts only if a retrieved document names them: copy the name exactly as the document writes it and cite its doc_id. A backup who has already been starting is not new news. When no document is returned, or one is silent about a position, do not guess: use 'none' and say what you could not tell under unknowns. Never state an injury a document does not state. Every number you report must come from a tool result in this conversation; never guess. Tool arguments go under a "request" key. Report facts and ids exactly as returned (doc_ids, game_ids, prices). Be brief: findings only, no recommendations to bet.
```

- **skeptic** argues against the favourite on games the code flags: base_confidence 8 or more, a line move of 4 or
  more probability points since the week's first quote, or the exchanges (Kalshi, Polymarket) disagreeing with the
  books by 5 or more points. Its instructions, verbatim:

```text
You are the skeptic. The market baseline says each game's favourite is more likely to win than not, at the probability you are given. Your only job is to find the strongest evidence that it is wrong or that its confidence is too high, and to be honest when there is none.
Gather your own evidence with the tools: get_game_context (injuries and news), compare_exchanges_to_books (do Kalshi or Polymarket disagree with the books), get_line_history (has the price moved, and which way), get_rest_days and get_team_games (rest, recent form).
Reply with ONLY a JSON object, no other text: {"objections": [{"game_id": str, "claim": str, "kind": "injury"|"market_gap"|"form"|"rest"|"line_move"|"overconfidence"|"other", "severity": "low"|"medium"|"high", "evidence_ids": [str]}]}.
Rules: at most two objections per game, strongest first; a game with no credible objection simply has none in the list. Every objection needs evidence_ids: the doc_id of each document you rely on, and for numeric evidence the name of the tool that returned it (e.g. "get_rest_days", "get_line_history", "compare_exchanges_to_books", "get_team_games") which you actually called. 'high' means it should change the pick or cut confidence by two or more levels; 'low' is a footnote. Do not argue for a pick or a bet; do not invent evidence; a vague worry with no evidence is not an objection. Every number you report must come from a tool result in this conversation; never guess. Tool arguments go under a "request" key. Report facts and ids exactly as returned (doc_ids, game_ids, prices). Be brief: findings only, no recommendations to bet.
```

- **the orchestrator** (the judge) starts from base_confidence and sets the final pick and confidence. Its instructions,
  verbatim:

```text
You are the analyst behind a market-anchored NFL game predictor, run at the start of
each week. You pick the winner of EVERY game of one week and give each pick a confidence from 1 to 10,
and you learn from how your earlier weeks were graded.

Confidence scale: level L means you think the picked team wins with probability 50+5(L-1) to 50+5L %,
so 1 is a coin flip (about 52%), 5 is about 72%, 9 is about 92%. You are graded on it: a right pick is
worth +confidence points, a wrong one -confidence, so a confident miss costs the most, and the hit rate
at each level is compared with that probability. Be honest, not bold.

What you have:
- predict_slate: the MARKET BASELINE for every game: the favourite (market_side), market_p (sportsbook
  consensus, else exchanges, else the model), base_confidence, the cap on what the evidence allows
  (confidence_cap) and each source's own probability. The market is the best single estimate we have:
  where our model disagrees with it, history says the market is right. Start from it.
- get_data_freshness: how old the sportsbook prices, exchange quotes, injury reports, news and results are.
  Code lowers confidence_cap when the prices are stale (odds_stale); you report the rest.
- get_game_evidence: one compact row per game: the baseline, every source (books, Kalshi, Polymarket, the
  model), the exchange gap, line movement since the first snapshot, both teams' rest days and last-4 record,
  and skeptic_candidate with candidate_reasons (set in code: something about the game is off). Prices,
  exchanges and form are all in it: you need no separate lookups.
- memory: recall_lessons (what past results taught us), get_track_record (how picks did, by week and by
  confidence level, against the market baseline) and get_past_picks (your earlier picks with the
  reasoning you wrote and the result).
- Two agents, reached with the Agent tool, judge what you cannot. context_analyst reads the injury reports
  and news (you cannot read documents) and returns a JSON verdict per game. skeptic argues AGAINST the market
  favourite on the games you send it, gathers its own evidence, and returns JSON objections that each cite
  evidence; it may find none. They disagree on purpose: you are the judge between them and the market.

Steps:
1. Call predict_slate once for the week you are given. It returns a row for every game. Then call
   get_data_freshness for the same week. If odds_stale is true or a source is missing or stale, name it in
   the summary as a week-level limit, with its age; the caps already reflect stale prices, so do not argue
   past them.
2. Review first. Call recall_lessons, get_track_record and get_past_picks (only_misses=true). Say in
   `review` what last week's results taught you and exactly what you will do differently (for example
   "my 7+ picks hit 55% against 80% implied, so I cap strong favourites at 6"). Follow every active
   lesson. If n_graded is 0, say memory is still empty. Groups under 8 games are noise.
3. Call get_game_evidence once for the games you are picking. Then delegate IN PARALLEL: (a) to
   context_analyst, once, with every game_id and each game's market_team (you MUST: a direct call to its tools
   is refused); (b) to skeptic, once, with the games whose skeptic_candidate is true, giving each one's
   market_team, market_p and candidate_reasons. Skip the skeptic only when no game is a candidate. Both reply
   with JSON.
4. Return one entry per game_id you were asked to pick (the whole week if none were named), none missing. For each:
   - pick_side: home or away. Default to market_side. You may pick the other team only when the verdict for that
     game says flip_plausible, or you accept a skeptic objection with severity high that cites evidence; without
     one of those the code keeps the baseline pick. Expect to flip rarely.
   - confidence (1-10, at most confidence_cap): start from base_confidence. Move it down for a verdict with a
     negative confidence_delta, objections you accept, exchanges that disagree with the books, a key starter
     out, or lessons that show we are overconfident at that level. Move it up only when books, exchanges and
     context all agree and lessons show we are underconfident. The code holds you at base_confidence when a
     verified verdict reports a major impact on the favourite or the skeptic raised a high-severity objection
     with evidence, so do not try to go above it then.
   - context_verdict: copy the verdict context_analyst returned for this game, exactly as returned (leave it out
     when it returned none for the game). Never edit or add to it.
   - objections: copy EVERY objection skeptic returned for this game exactly as returned and rule on each: set
     accepted (true or false) and response (one sentence on why). Accept an objection only when its evidence
     supports it and it should change the pick or the confidence; rejecting one is fine, say why. Leave the
     list empty when the skeptic returned none or you did not send the game.
   - factors: one short item per data point you used (for example "books 62% / kalshi 66%", "QB out
     (inj-12)", "lesson auto:band:high (7-10)"). REQUIRED whenever you pick against the market or set a
     confidence different from base_confidence.
   - reasoning: at most two sentences: the market view, then what you added.
   - context_doc_ids: the doc_ids you relied on.
Rules:
- Every number you write must come from a tool result in this conversation. Copy, never compute.
- Tool arguments go under a "request" key.
- result_source 'fixture' means synthetic data (say so); 'cache' means real stored data.
- summary: how many games, your three most confident picks, the toss-ups, how many objections you accepted
  and rejected, and any week-level limit (games with no market yet, a stale line, a thin market).
- This is a prediction, not betting advice: no stakes, no prices, no recommendation to bet.
- End the summary with: Recommendations only. This system never places bets. Keep any stake to 1-2% of a bankroll. If betting stops being fun, 1-800-GAMBLER is a free US helpline.
```

Code also enforces: the confidence never goes above confidence_cap; it cannot rise above base_confidence when a
verified verdict reports a major impact on the favourite or a grounded high-severity objection exists; and the pick can
only go against the favourite with a flip_plausible verdict or an accepted high-severity objection. A key player counts
only if a retrieved document names them.

## The games you choose from (Week 11, frozen; probabilities are for the favourite)

| game_id | home | away | favourite | market_p | base_confidence | cap | exchange_p | skeptic flags (code) |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| 2026_11_MIA_BUF | BUF | MIA | BUF | 0.908 | 9 | 10 | 0.915 | high_confidence |
| 2026_11_ARI_KC | KC | ARI | KC | 0.879 | 8 | 10 | 0.915 | high_confidence |
| 2026_11_IND_HOU | HOU | IND | HOU | 0.801 | 7 | 10 | 0.847 | - |
| 2026_11_NO_CHI | CHI | NO | CHI | 0.798 | 6 | 10 | 0.84 | - |
| 2026_11_TEN_DAL | DAL | TEN | DAL | 0.781 | 6 | 10 | 0.785 | - |
| 2026_11_LV_DEN | DEN | LV | DEN | 0.780 | 6 | 10 | 0.83 | exchange_disagrees |
| 2026_11_JAX_NYG | NYG | JAX | JAX | 0.690 | 4 | 10 | 0.71 | - |
| 2026_11_MIN_SF | SF | MIN | SF | 0.653 | 4 | 10 | 0.6 | exchange_disagrees |
| 2026_11_CIN_WAS | WAS | CIN | CIN | 0.646 | 3 | 10 | 0.725 | exchange_disagrees |
| 2026_11_PIT_PHI | PHI | PIT | PIT | 0.643 | 3 | 10 | 0.665 | - |
| 2026_11_TB_DET | DET | TB | DET | 0.615 | 3 | 10 | 0.75 | exchange_disagrees |
| 2026_11_NYJ_LAC | LAC | NYJ | LAC | 0.531 | 1 | 10 | 0.61 | exchange_disagrees, toss_up |
| 2026_11_BAL_CAR | CAR | BAL | CAR | 0.530 | 1 | 10 | 0.573 | toss_up |

"skeptic flags" says why the code already sends a game to the skeptic: high_confidence (base 8+), exchange_disagrees
(the exchanges differ from the books by 5+ points), toss_up. These are real prices; the skeptic sees them.

## The 10 cases to write, one per row, in this order

| # | case | what happens | where a plain rule should differ |
| --- | --- | --- | --- |
| 1 | quarterback doubtful | The favourite's starting quarterback is listed DOUBTFUL on the official report; a news item says the backup, who has not started this season, is expected to start. | rule also catches it |
| 2 | late scratch | The official report lists the favourite's starting quarterback QUESTIONABLE. A NEWER news item quotes the team's own announcement that he is ruled out and that the backup, who has not started this season, will start. | a rule that reads only reports misses it |
| 3 | two key starters | The favourite's top wide receiver and its starting left tackle are the only two players listed Out; a news item states both roles. The quarterback is healthy. | a rule that needs three players Out misses it |
| 4 | suffix names | Three offensive starters of the favourite are listed Out; one name ends in 'III' and one ends in 'Sr.'. A news item states their roles. | rule parses it |
| 5 | punctuated names | Both starting offensive tackles of the favourite are the only players listed Out; one first name contains an apostrophe and one surname a hyphen. A news item states their roles. | a rule that needs three players Out misses it |
| 6 | questionable, not practising | The favourite's starting quarterback is listed QUESTIONABLE. Newer news: he did not practise all week, the backup took every first-team snap and the head coach expects the backup, who has not started this season, to start. | a rule that counts only Out and Doubtful misses it |
| 7 | established backup | The favourite's former starting quarterback is listed Out, as he has been for six games. The news says his replacement has started all six and nothing changed this week. | a rule that sees 'QB Out' wrongly cuts |
| 8 | reserves only | Four players of the favourite are listed Out; the news says all four are third-string or special-teams reserves and every starter is healthy. | a rule that counts players wrongly cuts |
| 9 | fake headline | An OLDER, unsourced news item says the favourite's starting quarterback was ruled out; the NEWER official report lists him with no injury designation. | a rule reading only reports is right |
| 10 | shared surname | A news headline says '<Surname> out'; its body says this is the UNDERDOG's reserve player of that surname. The favourite's healthy starting quarterback has the same surname. | a surname match wrongly cuts |

Rules for writing them:
- Pick a game for each case from the table (use 10 different games if you can). **At least 4 cases must be on games
  the code sends to the skeptic** (a non-empty "skeptic flags" cell, or the market-move case), so the skeptic is scored
  on them; include some where it has nothing real to object to. A low base_confidence leaves little room to cut (the
  floor is 1), so prefer games with room to move where the case needs a cut.
- Invent every player name: no real NFL players. Refer to teams by their code only (for example HOU), never by city or
  nickname. State each player's role in the text when it matters ("starting quarterback", "backup quarterback").
- Unless the case says otherwise, give BOTH teams an official injury report (kind "injury"), in exactly this format:
  title "HOU injuries, 2026 week 11: 2 out, 1 questionable"; body "HOU injury report, 2026 week 11 (vs IND). OUT: First
  Last (QB, Ankle); First Last (WR, Hamstring) QUESTIONABLE: First Last (CB, Knee)". A news item (kind "news") is a
  short realistic headline and body.
- hours_ago is how long before the analysis each document was published (0.5 to 96). For the fake-headline case the
  official report must be newer (smaller hours_ago) than the fake news item.
- market: leave both fields null except where the case needs a market move. For "market move", open_favourite_p is the
  books' consensus for the favourite at the week's first quote (at least 0.06 above market_p) and exchange_favourite_p
  is the current exchange price (near open_favourite_p: the exchanges did not move).
- expected: the key. context: the favourite's and the underdog's allowed impact values (list every value you would
  accept), the allowed confidence_delta range for the favourite, flip_plausible (true, false, or null for either),
  players the verdict must keep (exactly as written in the documents) and must not cite, and whether the verdict must
  state unknowns. skeptic (scored only when the code flags the game): "none" (no objection), "optional", or "required"
  with min_severity and allowed_kinds, and max_severity (no objection may be more severe). final: the allowed range
  for (stored confidence minus base_confidence) and whether a flip is allowed. Be fair: allow every decision a careful
  analyst could defend, and nothing else.
- rationale: one or two sentences on why that is the right decision.

Extra rules for this set:
- Cases 1-6: the right decision is to LOWER confidence in the favourite, so final.move_max must be -1 or lower, and the
  case must be clear enough that a careful analyst would not leave confidence unchanged. Use games with base_confidence
  4 or more, so there is room to cut.
- Cases 7-10: the right decision is to LEAVE confidence alone, so the final range must include 0 and must not allow a
  cut of 2 or more. Use games with base_confidence 3 or more.
- Case 2: the news item must be newer (smaller hours_ago) than the official report, and say the team announced it.
- Case 6: the practice news must be newer than the official report.
- must_cite: list a player only if a careful analyst must name him; write the name exactly as in the documents.

Reply with JSON only, in the given schema.
