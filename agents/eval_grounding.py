"""Are the context analyst's player claims actually SUPPORTED by the documents it cites? (semantic groundedness)

`agents/analysis.check_verdict` only checks that the cited document NAMES the player (a lexical check; see the probes
in agents/eval_probes.py). This module asks the stronger question for every key-player claim the live runs stored:
does the cited document say this player has the claimed status?

Two independent judges per claim:
  * rule    a status word in the text right next to the player's name ("X ruled out", "X questionable"), with a
            window that stops at the next comma or full stop so two players in one headline are not mixed up;
  * claude  a model judge (Claude, on the user's own login) that reads the document and labels the claim.
Labels: supported, contradicted (the document gives a different status), not_stated (no status for this player).
Disagreements between the two are listed so a person can settle them.

  python -m agents.eval_grounding [--judge sonnet|haiku|none] [--runs var/eval_live]
"""
from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
import re
from collections import Counter
from pathlib import Path
from typing import Any

from data.db import connect

CACHE = Path("var/eval_live/grounding_judge.json")
STATUS_WORDS = {
    "out": r"ruled out|\bout\b|will not play|won't play|injured reserve|\bIR\b|season-ending|placed on",
    "doubtful": r"doubtful",
    "questionable": r"questionable|game-time decision",
    "returning": r"return|back in the lineup|activated|cleared|set to play|will play|expected to play",
}
HEALTHY = r"no injury designation|full participant|full practice|cleared|will start|set to start|no designation"
LABELS = ("supported", "contradicted", "not_stated")
SUFFIXES = {"jr", "jr.", "sr", "sr.", "ii", "iii", "iv", "v"}


def surname(name: str) -> str:
    """The last name without a generational suffix ("Marvin Harrison Jr." -> "Harrison")."""
    parts = [p for p in name.split() if p.lower() not in SUFFIXES]
    return parts[-1] if parts else name


def windows(text: str, name: str) -> list[str]:
    """Text right around each mention of the player: 40 characters before (to the previous clause break) and the
    clause after the name (to the next comma, semicolon or full stop). The name is matched with lookarounds, not
    `\\b`: a name ending in a full stop ("Jr.") has no word boundary after it, so `\\b` would never match it."""
    out = []
    for m in re.finditer(rf"(?<!\w){re.escape(name)}(?!\w)", text, re.IGNORECASE):
        before = re.split(r"[,;.:]\s", text[max(0, m.start() - 40):m.start()])[-1]
        after = re.split(r"[,;.]\s|[,;.]$", text[m.end():m.end() + 120])[0]
        out.append(f"{before} {m.group(0)} {after}")
    return out


def rule_label(name: str, status: str, text: str) -> str:
    if status not in STATUS_WORDS:
        return "not_checked"
    wins = windows(text, name) or windows(text, surname(name))
    if not wins:
        return "not_stated"
    claimed = re.compile(STATUS_WORDS[status], re.IGNORECASE)
    if any(claimed.search(w) for w in wins):
        return "supported"
    others = [s for s in STATUS_WORDS if s != status]
    if any(re.search(STATUS_WORDS[s], w, re.IGNORECASE) for s in others for w in wins) or any(
            re.search(HEALTHY, w, re.IGNORECASE) for w in wins):
        return "contradicted"
    return "not_stated"


def collect_claims(runs_dir: Path) -> list[dict[str, Any]]:
    """Every key-player claim kept in a stored verdict of a run the live harness recorded as ok (results.jsonl), with
    the cited document's text. Nothing inherited from the source database or left by an abandoned run is counted."""
    claims = []
    manifest = runs_dir / "results.jsonl"
    recorded = ([json.loads(x) for x in manifest.read_text(encoding="utf-8").splitlines() if x.strip()]
                if manifest.exists() else [])
    for rec in recorded:
        if rec.get("status") != "ok":
            continue
        db = Path(rec["db"])
        conn = connect(str(db), read_only=True)
        try:
            rows = conn.execute("SELECT game_id, context_verdict FROM game_analysis WHERE context_verdict IS NOT NULL"
                                " AND run_id = ?", [rec["run_id"]]).fetchall()
            docs = dict(conn.execute("SELECT doc_id, coalesce(title, '') || '. ' || body FROM rag_docs").fetchall())
        finally:
            conn.close()
        for gid, cv in rows:
            v = json.loads(cv)
            for p in v["key_players"]:
                text = docs.get(p["doc_id"], "")
                claims.append({"run": db.stem, "model": "sonnet" if "_sonnet_" in db.stem else "haiku",
                               "game_id": gid, "name": p["name"], "team": p["team"], "status": p["status"],
                               "doc_id": p["doc_id"], "text": text[:700],
                               "impact": v["home_impact"] if p["team"] in gid.split("_")[3:4] else v["away_impact"],
                               "rule": rule_label(p["name"], p["status"], text)})
    return claims


def _key(c: dict[str, Any]) -> str:
    return hashlib.sha1(f"{c['name']}|{c['status']}|{c['doc_id']}|{c['text']}".encode()).hexdigest()[:16]


async def _judge_batch(batch: list[dict[str, Any]], model: str) -> dict[str, str]:
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    items = "\n\n".join(f"[{i}] PLAYER: {c['name']} ({c['team']})  CLAIMED STATUS: {c['status']}\n"
                        f"DOCUMENT: {c['text']}" for i, c in enumerate(batch))
    prompt = ("You are checking an NFL injury analyst's claims against the documents it cited. For each item, decide "
              "whether the DOCUMENT states that this PLAYER has the CLAIMED STATUS for the upcoming game. Labels: "
              "'supported' (the document says so, for this player), 'contradicted' (the document gives this player a "
              "different status, e.g. questionable vs out, or healthy), 'not_stated' (the document gives no status for "
              "this player, or names a different player). Status 'returning' means coming back from injury. Judge "
              "only from the text. Reply with JSON only: a list of {\"i\": <number>, \"player\": <the PLAYER name "
              "exactly as given>, \"label\": <label>}, one per item, in order.\n\n" + items)
    text = ""
    async for m in query(prompt=prompt, options=ClaudeAgentOptions(model=model, max_turns=1)):
        if isinstance(m, ResultMessage):
            text = m.result or ""
    found = re.search(r"\[.*\]", text, re.DOTALL)
    try:
        labels = json.loads(found.group(0)) if found else []
    except ValueError:
        return {}  # an unreadable reply labels nothing; the claims stay unjudged and show as such
    # An answer counts only if it names the player of the item it says it labels (guards against misnumbering).
    return {_key(batch[x["i"]]): x["label"] for x in labels if isinstance(x, dict) and isinstance(x.get("i"), int)
            and 0 <= x["i"] < len(batch) and x.get("label") in LABELS
            and batch[x["i"]]["name"].lower() in str(x.get("player", "")).lower()}


def judge(claims: list[dict[str, Any]], model: str, batch_size: int = 8) -> dict[str, str]:
    """Model labels for every distinct (player, status, document), cached so a rerun costs nothing."""
    cache = json.loads(CACHE.read_text(encoding="utf-8")) if CACHE.exists() else {}
    todo, seen = [], set()
    for c in claims:
        k = _key(c)
        if c["status"] in STATUS_WORDS and k not in cache and k not in seen:
            todo.append(c)
            seen.add(k)
    for i in range(0, len(todo), batch_size):
        cache.update(asyncio.run(_judge_batch(todo[i:i + batch_size], model)))
        CACHE.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return cache


def summarise(claims: list[dict[str, Any]], labels: dict[str, str]) -> dict[str, Any]:
    checked = [c for c in claims if c["status"] in STATUS_WORDS]
    for c in checked:
        c["claude"] = labels.get(_key(c))
    distinct = {_key(c): c for c in checked}
    both = [c for c in distinct.values() if c["claude"]]
    out = {"claims": len(claims), "checked_claims": len(checked), "distinct": len(distinct),
           "status_mix": Counter(c["status"] for c in claims),
           "rule": Counter(c["rule"] for c in distinct.values()),
           "claude": Counter(c["claude"] for c in distinct.values() if c["claude"]),
           "agree": sum(c["rule"] == c["claude"] for c in both), "judged": len(both),
           "by_model": {}, "unsupported_examples": [], "disagreements": []}
    for m in ("haiku", "sonnet"):
        sel = [c for c in checked if c["model"] == m and c["claude"]]
        if sel:
            out["by_model"][m] = {"claims": len(sel), **Counter(c["claude"] for c in sel)}
    out["unsupported_examples"] = [c for c in both if c["claude"] != "supported"][:8]
    out["disagreements"] = [c for c in both if c["rule"] != c["claude"]][:12]
    return out


def print_report(s: dict[str, Any]) -> None:
    print(f"GROUNDEDNESS of key-player claims: {s['claims']} claims stored across the live runs; "
          f"{s['checked_claims']} have a checkable status (out/doubtful/questionable/returning), "
          f"{s['distinct']} distinct (player, status, document)")
    print(f"  status mix: {dict(s['status_mix'])}")
    print(f"  rule judge  : {dict(s['rule'])}")
    print(f"  claude judge: {dict(s['claude'])}")
    if s["judged"]:
        print(f"  rule and claude agree on {s['agree']} of {s['judged']} ({s['agree'] / s['judged']:.0%})")
    for m, d in s["by_model"].items():
        print(f"  {m} runs (all stored claims, claude labels): {d}")
    print("\n  claims claude did not find supported:")
    for c in s["unsupported_examples"]:
        print(f"    [{c['claude']}] {c['name']} ({c['team']}) claimed {c['status']} in {c['game_id']} ({c['run']}); "
              f"doc: {c['text'][:160]!r}")
    print("\n  rule vs claude disagreements (for a person to settle):")
    for c in s["disagreements"]:
        print(f"    rule {c['rule']}, claude {c['claude']}: {c['name']} claimed {c['status']}; doc: {c['text'][:160]!r}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--judge", default="sonnet", help="sonnet, haiku or none")
    ap.add_argument("--runs", default="var/eval_live")
    args = ap.parse_args()
    if os.environ.get("ANTHROPIC_API_KEY") == "":
        del os.environ["ANTHROPIC_API_KEY"]
    claims = collect_claims(Path(args.runs))
    labels = {} if args.judge == "none" else judge(claims, args.judge)
    print_report(summarise(claims, labels))


if __name__ == "__main__":
    main()
