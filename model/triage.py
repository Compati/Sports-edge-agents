"""Which games deserve the skeptic's attention? Plain code, so the agent only judges the narrow end.

A week has ~15 games; most are a clear favourite at a fair price with nothing unusual around them, and a
skeptic agent has nothing useful to say about those. These rules pick the games where something is off
(a flag from `predict_slate`, a very confident baseline, a line that has moved). Nothing here decides a pick.

Rest is deliberately NOT a trigger: a team off a bye has a 7-day edge in about a third of games, a real
but already-priced effect that would send the skeptic nearly everything. The rest gap is still in the evidence
row for the agents to weigh. The thresholds are a first guess from one real week (13 games, 6 candidates
here); revisit them once there are more graded weeks and `game_analysis` shows what the skeptic added.
"""
from __future__ import annotations

FLAG_REASONS = ("exchange_disagrees", "toss_up", "thin_market", "stale_data", "stale_line", "no_market")
HIGH_CONFIDENCE = 8  # very confident: a miss here costs 8+ points
LINE_MOVE = 0.04  # the consensus moved this much (probability) since the first snapshot


def candidate_reasons(flags: list[str], base_confidence: int, line_move: float | None) -> list[str]:
    """Why a game is worth a skeptic's time; empty when it is not."""
    reasons = [f for f in FLAG_REASONS if f in flags]
    if base_confidence >= HIGH_CONFIDENCE:
        reasons.append("high_confidence")
    if line_move is not None and abs(line_move) >= LINE_MOVE:
        reasons.append("line_moved")
    return reasons
