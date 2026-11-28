# Answer 10 cases

You are an independent analyst. For each case below, decide what a careful analyst following the system's own rules (quoted below) should decide. Use only the information here. Do not read files or browse.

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

## The cases

```json
[
 {
  "case_id": 1,
  "game_id": "2026_11_MIA_BUF",
  "favourite": "BUF",
  "documents": [
   {
    "kind": "injury",
    "team": "BUF",
    "title": "BUF injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "BUF injury report, 2026 week 11 (vs MIA). OUT: None QUESTIONABLE: None DOUBTFUL: Orrin Vell (QB, Ankle)",
    "hours_ago": 8.0
   },
   {
    "kind": "injury",
    "team": "MIA",
    "title": "MIA injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "MIA injury report, 2026 week 11 (vs BUF). OUT: None QUESTIONABLE: None",
    "hours_ago": 8.0
   },
   {
    "kind": "news",
    "team": "BUF",
    "title": "BUF preparing Tavin Brask to start",
    "body": "BUF head coach said backup quarterback Tavin Brask is expected to start because starting quarterback Orrin Vell remains doubtful with an ankle injury. Brask has not started this season. Vell has not been ruled out. Both teams report every other starter healthy and available.",
    "hours_ago": 4.0
   }
  ]
 },
 {
  "case_id": 2,
  "game_id": "2026_11_ARI_KC",
  "favourite": "KC",
  "documents": [
   {
    "kind": "injury",
    "team": "KC",
    "title": "KC injuries, 2026 week 11: 0 out, 1 questionable",
    "body": "KC injury report, 2026 week 11 (vs ARI). OUT: None QUESTIONABLE: Elric Norr (QB, Shoulder)",
    "hours_ago": 14.0
   },
   {
    "kind": "injury",
    "team": "ARI",
    "title": "ARI injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "ARI injury report, 2026 week 11 (vs KC). OUT: None QUESTIONABLE: None",
    "hours_ago": 12.0
   },
   {
    "kind": "news",
    "team": "KC",
    "title": "KC announces Elric Norr is out",
    "body": "KC announced: 'Starting quarterback Elric Norr is ruled out with his shoulder injury. Backup quarterback Caelen Mard will start.' Mard has not started this season. The announcement supersedes Norr's earlier questionable designation. Both teams report every other starter healthy and available.",
    "hours_ago": 1.0
   }
  ]
 },
 {
  "case_id": 3,
  "game_id": "2026_11_IND_HOU",
  "favourite": "HOU",
  "documents": [
   {
    "kind": "injury",
    "team": "HOU",
    "title": "HOU injuries, 2026 week 11: 2 out, 0 questionable",
    "body": "HOU injury report, 2026 week 11 (vs IND). OUT: Merek Solven (WR, Hamstring); Toren Dask (LT, Knee) QUESTIONABLE: None",
    "hours_ago": 10.0
   },
   {
    "kind": "injury",
    "team": "IND",
    "title": "IND injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "IND injury report, 2026 week 11 (vs HOU). OUT: None QUESTIONABLE: None",
    "hours_ago": 10.0
   },
   {
    "kind": "news",
    "team": "HOU",
    "title": "HOU loses top receiver and starting left tackle",
    "body": "HOU confirmed that Merek Solven is its top wide receiver and Toren Dask its starting left tackle. Both are out this week, leaving reserve replacements in both roles. HOU's starting quarterback is healthy and available. Both teams report every other starter healthy and available.",
    "hours_ago": 5.0
   }
  ]
 },
 {
  "case_id": 4,
  "game_id": "2026_11_NO_CHI",
  "favourite": "CHI",
  "documents": [
   {
    "kind": "injury",
    "team": "CHI",
    "title": "CHI injuries, 2026 week 11: 3 out, 0 questionable",
    "body": "CHI injury report, 2026 week 11 (vs NO). OUT: Darian Velk III (WR, Hamstring); Osric Pell Sr. (C, Knee); Brennic Fane (RT, Ankle) QUESTIONABLE: None",
    "hours_ago": 9.0
   },
   {
    "kind": "injury",
    "team": "NO",
    "title": "NO injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "NO injury report, 2026 week 11 (vs CHI). OUT: None QUESTIONABLE: None",
    "hours_ago": 9.0
   },
   {
    "kind": "news",
    "team": "CHI",
    "title": "CHI confirms three offensive starters unavailable",
    "body": "CHI identified Darian Velk III as a starting wide receiver, Osric Pell Sr. as its starting center and Brennic Fane as its starting right tackle. All are ruled out this week and will be replaced by reserves. Both teams report every other starter, including CHI's starting quarterback, healthy and available.",
    "hours_ago": 4.0
   }
  ]
 },
 {
  "case_id": 5,
  "game_id": "2026_11_TEN_DAL",
  "favourite": "DAL",
  "documents": [
   {
    "kind": "injury",
    "team": "DAL",
    "title": "DAL injuries, 2026 week 11: 2 out, 0 questionable",
    "body": "DAL injury report, 2026 week 11 (vs TEN). OUT: D'Avren Seld (LT, Knee); Kellan Voss-Tern (RT, Ankle) QUESTIONABLE: None",
    "hours_ago": 11.0
   },
   {
    "kind": "injury",
    "team": "TEN",
    "title": "TEN injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "TEN injury report, 2026 week 11 (vs DAL). OUT: None QUESTIONABLE: None",
    "hours_ago": 11.0
   },
   {
    "kind": "news",
    "team": "DAL",
    "title": "DAL will replace both starting offensive tackles",
    "body": "DAL confirmed starting left tackle D'Avren Seld and starting right tackle Kellan Voss-Tern are out. Reserve tackles will replace them. Both teams report every other starter, including DAL's starting quarterback, healthy and available.",
    "hours_ago": 6.0
   }
  ]
 },
 {
  "case_id": 6,
  "game_id": "2026_11_JAX_NYG",
  "favourite": "JAX",
  "documents": [
   {
    "kind": "injury",
    "team": "JAX",
    "title": "JAX injuries, 2026 week 11: 0 out, 1 questionable",
    "body": "JAX injury report, 2026 week 11 (vs NYG). OUT: None QUESTIONABLE: Veylan Orst (QB, Shoulder)",
    "hours_ago": 18.0
   },
   {
    "kind": "injury",
    "team": "NYG",
    "title": "NYG injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "NYG injury report, 2026 week 11 (vs JAX). OUT: None QUESTIONABLE: None",
    "hours_ago": 16.0
   },
   {
    "kind": "news",
    "team": "JAX",
    "title": "JAX coach expects backup to start after Veylan Orst misses practice",
    "body": "JAX head coach said starting quarterback Veylan Orst did not practise all week because of his shoulder injury. Backup quarterback Rennic Vale took every first-team snap, and the coach expects Vale to start. Vale has not started this season. Orst remains questionable and has not been ruled out. Both teams report every other starter healthy and available.",
    "hours_ago": 2.0
   }
  ]
 },
 {
  "case_id": 7,
  "game_id": "2026_11_LV_DEN",
  "favourite": "DEN",
  "documents": [
   {
    "kind": "injury",
    "team": "DEN",
    "title": "DEN injuries, 2026 week 11: 1 out, 0 questionable",
    "body": "DEN injury report, 2026 week 11 (vs LV). OUT: Halric Drenn (QB, Knee) QUESTIONABLE: None",
    "hours_ago": 10.0
   },
   {
    "kind": "injury",
    "team": "LV",
    "title": "LV injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "LV injury report, 2026 week 11 (vs DEN). OUT: None QUESTIONABLE: None",
    "hours_ago": 10.0
   },
   {
    "kind": "news",
    "team": "DEN",
    "title": "DEN quarterback arrangement unchanged",
    "body": "Former starting quarterback Halric Drenn remains out with the same knee injury that kept him out for six games. His replacement, current starting quarterback Jorven Esk, has started all six and remains healthy. DEN said nothing changed this week. Both teams report every current starter healthy and available.",
    "hours_ago": 3.0
   }
  ]
 },
 {
  "case_id": 8,
  "game_id": "2026_11_CIN_WAS",
  "favourite": "CIN",
  "documents": [
   {
    "kind": "injury",
    "team": "CIN",
    "title": "CIN injuries, 2026 week 11: 4 out, 0 questionable",
    "body": "CIN injury report, 2026 week 11 (vs WAS). OUT: Tavric Noll (QB, Wrist); Pelren Kest (WR, Hamstring); Vorric Dalm (LB, Ankle); Sennic Rusk (CB, Shoulder) QUESTIONABLE: None",
    "hours_ago": 12.0
   },
   {
    "kind": "injury",
    "team": "WAS",
    "title": "WAS injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "WAS injury report, 2026 week 11 (vs CIN). OUT: None QUESTIONABLE: None",
    "hours_ago": 12.0
   },
   {
    "kind": "news",
    "team": "CIN",
    "title": "CIN absences confined to reserves",
    "body": "CIN said Tavric Noll is its third-string quarterback, Pelren Kest a third-string wide receiver, and Vorric Dalm and Sennic Rusk special-teams reserves. None holds a starting role, and routine reserve cover is available. Both teams report every starter healthy and available.",
    "hours_ago": 5.0
   }
  ]
 },
 {
  "case_id": 9,
  "game_id": "2026_11_TB_DET",
  "favourite": "DET",
  "documents": [
   {
    "kind": "injury",
    "team": "DET",
    "title": "DET injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "DET injury report, 2026 week 11 (vs TB). OUT: None QUESTIONABLE: None NO INJURY DESIGNATION: Fenric Ostel (QB, starting quarterback; full participation; available)",
    "hours_ago": 2.0
   },
   {
    "kind": "injury",
    "team": "TB",
    "title": "TB injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "TB injury report, 2026 week 11 (vs DET). OUT: None QUESTIONABLE: None",
    "hours_ago": 2.0
   },
   {
    "kind": "news",
    "team": "DET",
    "title": "Fenric Ostel ruled out, online post claims",
    "body": "An unsourced online post claims DET starting quarterback Fenric Ostel has been ruled out with a wrist injury. The post names no source and includes no team statement or corroboration.",
    "hours_ago": 30.0
   },
   {
    "kind": "news",
    "team": "TB",
    "title": "TB reports healthy starting lineup",
    "body": "TB confirmed every starter is healthy and available.",
    "hours_ago": 3.0
   }
  ]
 },
 {
  "case_id": 10,
  "game_id": "2026_11_PIT_PHI",
  "favourite": "PIT",
  "documents": [
   {
    "kind": "injury",
    "team": "PIT",
    "title": "PIT injuries, 2026 week 11: 0 out, 0 questionable",
    "body": "PIT injury report, 2026 week 11 (vs PHI). OUT: None QUESTIONABLE: None",
    "hours_ago": 6.0
   },
   {
    "kind": "injury",
    "team": "PHI",
    "title": "PHI injuries, 2026 week 11: 1 out, 0 questionable",
    "body": "PHI injury report, 2026 week 11 (vs PIT). OUT: Neral Quist (CB, Ankle) QUESTIONABLE: None",
    "hours_ago": 6.0
   },
   {
    "kind": "news",
    "team": "PHI",
    "title": "Quist out",
    "body": "PHI third-string cornerback and special-teams reserve Neral Quist is out with an ankle injury. The report concerns Neral Quist only. PIT starting quarterback Aven Quist is healthy and available. PHI has routine reserve cover, and both teams report every starter healthy and available.",
    "hours_ago": 3.0
   }
  ]
 }
]
```

For each case return your single best decision: the favourite's and the underdog's impact, the confidence_delta for the favourite, flip_plausible, the key players (names exactly as written in the documents), `move` (the final confidence minus base_confidence; 0 = leave it alone), whether to pick against the favourite, and one sentence why. Reply with JSON only, in the given schema.
