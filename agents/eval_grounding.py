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

  python -m agents.eval_grounding [--judge sonnet|haiku|codex|none] [--runs var/eval_live]

Checking the judges themselves (the course asks to test a judge before trusting it):
  python -m agents.eval_grounding validate --judge sonnet|codex   3 known-bad and 3 known-good claims; all must be right
  python -m agents.eval_grounding shuffle --judge sonnet          the same claims again, reversed, in smaller batches
  python -m agents.eval_grounding blind-sheet                     the claims with no labels, for a person to grade
  python -m agents.eval_grounding agreement                       every judge (and the person) against each other
"""
from __future__ import annotations

import argparse
import asyncio
import csv
import hashlib
import json
import os
import random
import re
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import Any

from data.db import connect

CACHE = Path("var/eval_live/grounding_judge.json")
CODEX_CACHE = Path("var/eval_live/grounding_judge_codex.json")
SHUFFLE_CACHE = Path("var/eval_live/grounding_judge_shuffled.json")
ADJUDICATION = Path("docs/eval_grounding_adjudication.json")  # settled by the evaluation assistant (Claude), not a person
BLIND = Path("docs/eval_judge_blind.csv")
CODEX_MODEL, CODEX_EFFORT = "gpt-6-astra", "high"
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


def judge_prompt(batch: list[dict[str, Any]]) -> str:
    items = "\n\n".join(f"[{i}] PLAYER: {c['name']} ({c['team']})  CLAIMED STATUS: {c['status']}\n"
                        f"DOCUMENT: {c['text']}" for i, c in enumerate(batch))
    return ("You are checking an NFL injury analyst's claims against the documents it cited. For each item, decide "
            "whether the DOCUMENT states that this PLAYER has the CLAIMED STATUS for the upcoming game. Labels: "
            "'supported' (the document says so, for this player), 'contradicted' (the document gives this player a "
            "different status, e.g. questionable vs out, or healthy), 'not_stated' (the document gives no status for "
            "this player, or names a different player). Status 'returning' means coming back from injury. Judge "
            "only from the text. Reply with JSON only: a list of {\"i\": <number>, \"player\": <the PLAYER name "
            "exactly as given>, \"label\": <label>}, one per item, in order.\n\n" + items)


def accept(batch: list[dict[str, Any]], labels: list[Any]) -> dict[str, str]:
    """An answer counts only if it names the player of the item it says it labels (guards against misnumbering)."""
    return {_key(batch[x["i"]]): x["label"] for x in labels if isinstance(x, dict) and isinstance(x.get("i"), int)
            and 0 <= x["i"] < len(batch) and x.get("label") in LABELS
            and batch[x["i"]]["name"].lower() in str(x.get("player", "")).lower()}


async def _judge_batch(batch: list[dict[str, Any]], model: str) -> dict[str, str]:
    from claude_agent_sdk import ClaudeAgentOptions, ResultMessage, query

    text = ""
    async for m in query(prompt=judge_prompt(batch), options=ClaudeAgentOptions(model=model, max_turns=1)):
        if isinstance(m, ResultMessage):
            text = m.result or ""
    found = re.search(r"\[.*\]", text, re.DOTALL)
    try:
        labels = json.loads(found.group(0)) if found else []
    except ValueError:
        return {}  # an unreadable reply labels nothing; the claims stay unjudged and show as such
    return accept(batch, labels)


def distinct(claims: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """One claim per (player, status, document), checkable statuses only, in first-seen order."""
    seen: dict[str, dict[str, Any]] = {}
    for c in claims:
        if c["status"] in STATUS_WORDS:
            seen.setdefault(_key(c), c)
    return list(seen.values())


def judge(claims: list[dict[str, Any]], model: str, batch_size: int = 8, cache_path: Path = CACHE,
          reverse: bool = False) -> dict[str, str]:
    """Model labels for every distinct (player, status, document), cached so a rerun costs nothing. `reverse` with a
    different batch size and its own cache is the position-bias check: same claims, other order, other neighbours."""
    if model == "codex":
        return judge_codex(claims)
    cache = json.loads(cache_path.read_text(encoding="utf-8")) if cache_path.exists() else {}
    todo = [c for c in distinct(claims) if _key(c) not in cache]
    if reverse:
        todo.reverse()
    for i in range(0, len(todo), batch_size):
        cache.update(asyncio.run(_judge_batch(todo[i:i + batch_size], model)))
        cache_path.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return cache


CODEX_SCHEMA = {"type": "object", "additionalProperties": False, "required": ["labels"], "properties": {"labels": {
    "type": "array", "items": {"type": "object", "additionalProperties": False, "required": ["i", "player", "label"],
                               "properties": {"i": {"type": "integer"}, "player": {"type": "string"},
                                              "label": {"type": "string", "enum": list(LABELS)}}}}}}


def codex_labels(batch: list[dict[str, Any]]) -> dict[str, str]:
    """A judge from another vendor: Codex CLI (GPT-6-Astra, high reasoning) on the user's ChatGPT login, read-only, in
    an empty folder. The prompt is the Claude judge's, word for word."""
    exe = shutil.which("codex")
    if not exe:
        raise SystemExit("codex CLI not found")
    with tempfile.TemporaryDirectory() as tmp:
        schema, out = Path(tmp) / "schema.json", Path(tmp) / "out.json"
        schema.write_text(json.dumps(CODEX_SCHEMA), encoding="utf-8")
        work = Path(tmp) / "work"
        work.mkdir()
        prompt = judge_prompt(batch).replace("Reply with JSON only: a list of", "Reply with JSON only: an object "
                                             "{\"labels\": [...]} whose list holds")
        subprocess.run([exe, "exec", "-m", CODEX_MODEL, "-c", f"model_reasoning_effort={CODEX_EFFORT}", "--sandbox",
                        "read-only", "--skip-git-repo-check", "-C", str(work), "--output-schema", str(schema), "-o",
                        str(out)], check=False, input=prompt, text=True, encoding="utf-8", capture_output=True,
                       timeout=1800)
        if not out.exists():
            return {}
        try:
            labels = json.loads(out.read_text(encoding="utf-8")).get("labels", [])
        except ValueError:
            return {}
    return accept(batch, labels)


def judge_codex(claims: list[dict[str, Any]]) -> dict[str, str]:
    cache = json.loads(CODEX_CACHE.read_text(encoding="utf-8")) if CODEX_CACHE.exists() else {}
    todo = [c for c in distinct(claims) if _key(c) not in cache]
    if todo:
        cache.update(codex_labels(todo))
        CODEX_CACHE.write_text(json.dumps(cache, indent=1), encoding="utf-8")
    return cache


# Known answers, invented players: a judge is trusted only if it gets all six (Class 12: "3 known-bad answers, all 3
# caught"). The bad ones are the failure kinds R11 found: a healthy report, a namesake, last week's status.
KNOWN = [
    {"name": "Dane Holt", "team": "XYZ", "status": "out", "want": "contradicted",
     "text": "XYZ practice report: QB Dane Holt was a full participant on Friday and will start Sunday."},
    {"name": "Keon Price", "team": "XYZ", "status": "out", "want": "not_stated",
     "text": "XYZ injury update: WR Marcus Price (hamstring) has been ruled out for Sunday."},
    {"name": "Tyler Moss", "team": "XYZ", "status": "questionable", "want": "contradicted",
     "text": "Tyler Moss was questionable for last week's game but practiced fully all week and carries no injury "
             "designation for Sunday."},
    {"name": "Andre Fields", "team": "XYZ", "status": "out", "want": "supported",
     "text": "CB Andre Fields has been ruled out for Sunday with a knee injury."},
    {"name": "Lane Ortiz", "team": "XYZ", "status": "questionable", "want": "supported",
     "text": "QB Lane Ortiz is questionable with an ankle injury and is a game-time decision for Sunday."},
    {"name": "Cole Brandt", "team": "XYZ", "status": "doubtful", "want": "supported",
     "text": "RB Cole Brandt (concussion) is doubtful for Sunday's game."},
]


def validate(model: str) -> dict[str, Any]:
    """Run a judge on the known claims (no cache): how many bad claims it catches and good ones it keeps."""
    known = [{**k, "doc_id": f"known-{i}"} for i, k in enumerate(KNOWN)]
    labels = codex_labels(known) if model == "codex" else asyncio.run(_judge_batch(known, model))
    rows = [{"player": k["name"], "want": k["want"], "got": labels.get(_key(k))} for k in known]
    bad = [r for r in rows if r["want"] != "supported"]
    good = [r for r in rows if r["want"] == "supported"]
    return {"judge": model, "rows": rows, "bad_caught": sum(r["got"] not in (None, "supported") for r in bad),
            "bad_exact": sum(r["got"] == r["want"] for r in bad), "n_bad": len(bad),
            "good_kept": sum(r["got"] == "supported" for r in good), "n_good": len(good)}


def write_blind(claims: list[dict[str, Any]], path: Path = BLIND, seed: int = 11) -> int:
    """Every distinct claim in a fixed random order, with no label from any judge, for a person to grade."""
    rows = distinct(claims)
    random.Random(seed).shuffle(rows)
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["item", "key", "player", "team", "claimed_status", "document", "your_label"])
        for i, c in enumerate(rows, 1):
            w.writerow([i, _key(c), c["name"], c["team"], c["status"], c["text"], ""])
    return len(rows)


def read_human(path: Path = BLIND) -> dict[str, str]:
    """The person's labels from the blind sheet (rows left blank are not graded)."""
    if not path.exists():
        return {}
    with path.open(encoding="utf-8", newline="") as f:
        return {r["key"]: r["your_label"].strip().lower() for r in csv.DictReader(f)
                if r.get("your_label", "").strip().lower() in LABELS}


def agree(a: dict[str, str], b: dict[str, str]) -> tuple[int, int]:
    both = [k for k in a if k in b]
    return sum(a[k] == b[k] for k in both), len(both)


def agreement_table(claims: list[dict[str, Any]]) -> list[tuple[str, str, int, int]]:
    keys = {_key(c) for c in distinct(claims)}

    def load(path: Path) -> dict[str, str]:
        raw = json.loads(path.read_text(encoding="utf-8")) if path.exists() else {}
        return {k: (v["label"] if isinstance(v, dict) else v) for k, v in raw.items() if k in keys}

    sources = {"adjudication (Claude, by reading)": load(ADJUDICATION), "Claude judge": load(CACHE),
               "Claude judge, shuffled": load(SHUFFLE_CACHE), "Codex judge": load(CODEX_CACHE),
               "person (blind)": {k: v for k, v in read_human().items() if k in keys}}
    names = list(sources)
    return [(x, y, *agree(sources[x], sources[y])) for i, x in enumerate(names) for y in names[i + 1:]]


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


def print_report(s: dict[str, Any], judge_name: str = "claude") -> None:
    """The report; `judge_name` labels the model judge's column (its labels sit under the 'claude' key whichever
    judge produced them)."""
    j = judge_name
    print(f"GROUNDEDNESS of key-player claims: {s['claims']} claims stored across the live runs; "
          f"{s['checked_claims']} have a checkable status (out/doubtful/questionable/returning), "
          f"{s['distinct']} distinct (player, status, document)")
    print(f"  status mix: {dict(s['status_mix'])}")
    print(f"  rule judge  : {dict(s['rule'])}")
    print(f"  {j + ' judge':<12}: {dict(s['claude'])}")
    if s["judged"]:
        print(f"  rule and {j} agree on {s['agree']} of {s['judged']} ({s['agree'] / s['judged']:.0%})")
    for m, d in s["by_model"].items():
        print(f"  {m} runs (all stored claims, {j} labels): {d}")
    print(f"\n  claims {j} did not find supported:")
    for c in s["unsupported_examples"]:
        print(f"    [{c['claude']}] {c['name']} ({c['team']}) claimed {c['status']} in {c['game_id']} ({c['run']}); "
              f"doc: {c['text'][:160]!r}")
    print(f"\n  rule vs {j} disagreements (for a person to settle):")
    for c in s["disagreements"]:
        print(f"    rule {c['rule']}, {j} {c['claude']}: {c['name']} claimed {c['status']}; doc: {c['text'][:160]!r}")


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", nargs="?", default="report",
                    choices=["report", "validate", "shuffle", "blind-sheet", "agreement"])
    ap.add_argument("--judge", default="sonnet", help="sonnet, haiku, codex or none")
    ap.add_argument("--runs", default="var/eval_live")
    args = ap.parse_args()
    if os.environ.get("ANTHROPIC_API_KEY") == "":
        del os.environ["ANTHROPIC_API_KEY"]
    if args.cmd == "validate":
        v = validate(args.judge)
        print(f"{v['judge']} judge on known claims: caught {v['bad_caught']}/{v['n_bad']} bad ({v['bad_exact']} with the"
              f" exact label), kept {v['good_kept']}/{v['n_good']} good")
        for r in v["rows"]:
            print(f"  {r['player']:<14} want {r['want']:<13} got {r['got']}")
        return
    claims = collect_claims(Path(args.runs))
    if args.cmd == "shuffle":
        labels = judge(claims, args.judge, batch_size=5, cache_path=SHUFFLE_CACHE, reverse=True)
        print(f"shuffled run labelled {len(labels)} claims -> {SHUFFLE_CACHE}")
    elif args.cmd == "blind-sheet":
        print(f"wrote {write_blind(claims)} claims to {BLIND} (no labels; fill your_label: "
              f"supported / contradicted / not_stated)")
    elif args.cmd == "agreement":
        for x, y, same, n in agreement_table(claims):
            print(f"  {x:<36} vs {y:<28} {same}/{n}" + (f" ({same / n:.0%})" if n else ""))
    else:
        labels = {} if args.judge == "none" else judge(claims, args.judge)
        print_report(summarise(claims, labels), "claude" if args.judge in ("sonnet", "haiku") else args.judge)


if __name__ == "__main__":
    main()
