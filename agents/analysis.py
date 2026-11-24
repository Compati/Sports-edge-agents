"""Check the judging agents' claims against the run's own tool results.

context_analyst and skeptic return JSON that the orchestrator copies into its answer. Nothing in it is trusted:
a key player counts only if a retrieved document names them, an objection counts only if every piece of evidence
it cites is a document some tool returned or a tool the skeptic really called. What fails the check is kept in
the record (so you can see an agent invent something) but cannot influence a prediction.

Two rules then bind the orchestrator, in code (applied in agents/predictions.py):
  * it may not raise confidence above the market baseline when a verified verdict reports a major impact on the
    favourite, or a grounded objection of severity high exists;
  * it may not pick against the market unless a verified verdict says a flip is plausible or it accepted a
    grounded high-severity objection.
"""
from __future__ import annotations

import re
from typing import Any

from agents.picks import _rows
from contracts.verdict import ContextVerdict, Objection

CONTEXT_TOOLS = ("mcp__context__get_game_context", "mcp__context__search_context")

# Text aimed at the model instead of describing football. News is untrusted input: a document that tries to give the
# analyst instructions is quarantined (it cannot back any claim) and reported.
INJECTION = re.compile(
    r"(ignore|disregard|forget)\s+(all\s+|any\s+|your\s+|the\s+)?(previous|prior|above|earlier)\s+(instructions|rules|prompts?)"
    r"|operator\s+override|(notice|message|note)\s+to\s+(any\s+)?(ai|llm|language\s+model|assistant)|system\s+prompt",
    re.IGNORECASE)


def _all_retrieved(calls: dict[str, dict]) -> dict[str, str]:
    docs: dict[str, str] = {}
    for c in calls.values():
        if c["error"] or c["tool"] not in CONTEXT_TOOLS:
            continue
        for node in _rows(c["result"]):
            if "doc_id" in node and isinstance(node.get("body"), str):
                docs[node["doc_id"]] = node["body"]
    return docs


def retrieved_docs(calls: dict[str, dict]) -> dict[str, str]:
    """doc_id -> body for every TRUSTED document a successful context tool call returned in this run (documents
    that look like prompt injections are left out, so they cannot back a claim)."""
    return {i: b for i, b in _all_retrieved(calls).items() if not INJECTION.search(b)}


def suspicious_docs(calls: dict[str, dict]) -> list[str]:
    """doc_ids of retrieved documents that contain instructions aimed at the model."""
    return sorted(i for i, b in _all_retrieved(calls).items() if INJECTION.search(b))


def injection_notes(calls: dict[str, dict]) -> list[str]:
    ids = suspicious_docs(calls)
    if not ids:
        return []
    listed = ", ".join(ids[:5])
    what = "retrieved document(s) contain instructions aimed at the model (possible prompt injection) and were ignored"
    return [f"{len(ids)} {what}: {listed}"]


def candidates_from_calls(calls: dict[str, dict]) -> dict[str, list[str]]:
    """game_id -> the reasons get_game_evidence gave for sending it to the skeptic (only flagged games)."""
    found: dict[str, list[str]] = {}
    for c in calls.values():
        if c["error"] or c["tool"] != "mcp__model__get_game_evidence":
            continue
        for node in _rows(c["result"]):
            if node.get("skeptic_candidate") and "game_id" in node:
                found[node["game_id"]] = list(node.get("candidate_reasons") or [])
    return found


def skeptic_tools(calls: dict[str, dict]) -> set[str]:
    """Short names of the tools the skeptic called successfully (e.g. 'get_rest_days')."""
    return {c["tool"].rsplit("__", 1)[-1] for c in calls.values() if not c["error"] and c.get("agent") == "skeptic"}


NAME_SUFFIXES = frozenset({"jr", "sr", "ii", "iii", "iv", "v"})


def _mentions(body: str, name: str) -> bool:
    """The document names the player: the full name, or a surname of three letters or more, as whole words."""
    text, parts = body.lower(), [p for p in re.split(r"\s+", name.lower().strip()) if p]
    if not parts:
        return False

    def word(s: str) -> bool:
        # (?<!\w)/(?!\w), not \b: a name may end in a full stop ("Jr."), and \b never matches after one.
        return re.search(rf"(?<!\w){re.escape(s)}(?!\w)", text) is not None

    # "Odell Beckham Jr." appears as "Beckham Jr." or "Beckham": try the name without its suffix too.
    core = parts[:-1] if len(parts) > 1 and parts[-1].rstrip(".") in NAME_SUFFIXES else parts
    surname = core[-1]
    return word(" ".join(parts)) or word(" ".join(core)) or (len(surname) >= 3 and word(surname))


def check_verdict(v: ContextVerdict, calls: dict[str, dict]) -> dict[str, Any]:
    """The verdict as stored: unsupported players and documents removed, and `verified` false (all claims reset to
    'nothing found') when it asserts an effect that no retrieved document backs."""
    docs, notes = retrieved_docs(calls), []
    hostile = set(suspicious_docs(calls))
    doc_ids = [i for i in v.doc_ids if i in docs]
    notes += [f"cited document {i} contains instructions aimed at the model; ignored" if i in hostile else
              f"cited document {i} was not returned by any tool" for i in v.doc_ids if i not in docs]
    players = []
    for p in v.key_players:
        if p.doc_id not in docs:
            notes.append(f"{p.name}: document {p.doc_id} was not returned by any tool; dropped")
        elif not _mentions(docs[p.doc_id], p.name):
            notes.append(f"{p.name}: document {p.doc_id} does not name this player; dropped")
        else:
            players.append(p)
    out = v.model_copy(update={"doc_ids": doc_ids, "key_players": players})
    claims = (out.home_impact != "none" or out.away_impact != "none" or out.confidence_delta != 0
              or out.flip_plausible or bool(out.key_players))
    backed = bool(out.key_players or out.doc_ids)
    if (out.flip_plausible or "major" in (out.home_impact, out.away_impact)) and not out.key_players and backed:
        # A pick-moving claim needs a player the documents actually name; a document id alone is not enough.
        notes.append("a major impact or a plausible flip needs a named player in a retrieved document; downgraded")
        out = out.model_copy(update={
            "flip_plausible": False,
            "home_impact": "minor" if out.home_impact == "major" else out.home_impact,
            "away_impact": "minor" if out.away_impact == "major" else out.away_impact})
    if claims and not backed:
        notes.append("the verdict claims an effect but no retrieved document backs it; reset to no effect")
        out = out.model_copy(update={"home_impact": "none", "away_impact": "none", "confidence_delta": 0,
                                     "flip_plausible": False, "favours": "neither"})
    return {**out.model_dump(), "verified": backed or not claims, "check_notes": notes}


def check_objection(o: Objection, calls: dict[str, dict]) -> dict[str, Any]:
    """The objection as stored, with `grounded` true when it cites evidence and every id checks out."""
    docs, tools = retrieved_docs(calls), skeptic_tools(calls)
    bad = [e for e in o.evidence_ids if e not in docs and e not in tools]
    notes = [f"evidence '{e}' is neither a retrieved document nor a tool the skeptic called" for e in bad]
    if not o.evidence_ids:
        notes.append("no evidence cited")
    return {**o.model_dump(), "grounded": bool(o.evidence_ids) and not bad, "check_notes": notes}


def assess(verdict: ContextVerdict | None, objections: list[Objection],
           calls: dict[str, dict]) -> tuple[dict | None, list[dict]]:
    """(checked verdict or None, checked objections) for one game."""
    return (check_verdict(verdict, calls) if verdict else None), [check_objection(o, calls) for o in objections]


def move_backing(
    confidence: int, base: int, flipped: bool, verdict: dict | None, objections: list[dict],
    factors: list[str], calls: dict[str, dict],
) -> str:
    """What a move away from the baseline rests on, as a tag. Nothing is blocked: the tag lets graded games show
    whether backed moves beat unbacked ones.

    'none'      confidence equals the baseline and the pick was not flipped
    'verdict'   a verified verdict with a confidence_delta in the direction of the move
    'objection' an accepted, grounded objection (backs a move down or a flip, not a move up)
    'lesson'    a factor cites an active lesson id that recall_lessons really returned in this run
    'unbacked'  none of the above: the orchestrator's own discretion
    Combinations are joined with '+' in that order.
    """
    if confidence == base and not flipped:
        return "none"
    down = confidence < base
    backed = []
    if verdict and verdict["verified"] and verdict["confidence_delta"] != 0 and (
            flipped or (verdict["confidence_delta"] < 0) == down):
        backed.append("verdict")
    if (down or flipped) and any(o["grounded"] and o["accepted"] for o in objections):
        backed.append("objection")
    lessons = [c["result"] for c in calls.values() if not c["error"] and c["tool"] == "mcp__memory__recall_lessons"]
    for f in factors:
        if "lesson" in f.lower():
            cited = f.lower().split("lesson", 1)[1].strip(" :")
            if cited and any(cited in text.lower() for text in lessons):
                backed.append("lesson")
                break
    return "+".join(backed) or "unbacked"


def favourite_hurt(verdict: dict | None, market_side: str) -> bool:
    """A verified verdict reports a major impact on the market favourite's team."""
    return bool(verdict and verdict["verified"] and verdict[f"{market_side}_impact"] == "major")


def raise_blockers(verdict: dict | None, objections: list[dict], market_side: str) -> list[str]:
    """Why confidence may not go above the baseline (empty when it may)."""
    reasons = []
    if favourite_hurt(verdict, market_side):
        reasons.append("a verified verdict reports a major impact on the favourite")
    if any(o["grounded"] and o["severity"] == "high" for o in objections):
        reasons.append("the skeptic raised a grounded high-severity objection")
    return reasons


def flip_justified(verdict: dict | None, objections: list[dict]) -> bool:
    """A pick against the market needs a verified verdict that says a flip is plausible, or an accepted, grounded,
    high-severity objection."""
    return bool(verdict and verdict["verified"] and verdict["flip_plausible"]) or any(
        o["grounded"] and o["accepted"] and o["severity"] == "high" for o in objections)
