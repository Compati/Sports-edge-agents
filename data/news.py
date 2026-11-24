"""NFL news from public RSS feeds into `rag_docs` (kind 'news').

What is stored: the headline, the feed's own short summary and the link, never the full article.
One document per (story, team mentioned); a story that names no team is stored once with no team.
`game_id` is that team's next game after the story was published.

An RSS feed only shows its latest few dozen items, so news cannot be backfilled: the archive grows
each time this runs (schedule it, e.g. every few hours) and stories are never deleted. News
therefore exists only from the first run onward, which matters for backtests: nothing here can be
used to evaluate past seasons.

Run:  python -m data.news --db var/nfl.duckdb
"""
from __future__ import annotations

import argparse
import hashlib
import html
import re
import time
import xml.etree.ElementTree as ET
from datetime import UTC, datetime, timedelta
from email.utils import parsedate_to_datetime

import httpx
import pandas as pd

from data.db import connect, init_schema

FEEDS = {
    "espn": "https://www.espn.com/espn/rss/nfl/news",
    "cbs": "https://www.cbssports.com/rss/headlines/nfl/",
    "pft": "https://profootballtalk.nbcsports.com/feed/",
    "yahoo": "https://sports.yahoo.com/nfl/rss/",
}
USER_AGENT = "sports-edge-agents/0.1 (research project; contact via repository)"
SUMMARY_CHARS = 500
NEXT_GAME_WINDOW = timedelta(days=10)
MAX_TEAMS_PER_STORY = 3

# canonical id -> words that identify the team. Nicknames plus multi-word city names only: a bare
# city ("Miami", "Tennessee", "Arizona") is as often a college team, and cities shared by two NFL
# teams are ambiguous. A story that names only a city is stored with no team rather than guessed.
TEAM_TERMS = {
    "ARI": ["cardinals"], "ATL": ["falcons"], "BAL": ["ravens"], "BUF": ["bills"],
    "CAR": ["panthers"], "CHI": ["bears"], "CIN": ["bengals"], "CLE": ["browns"],
    "DAL": ["cowboys"], "DEN": ["broncos"], "DET": ["lions"], "GB": ["packers", "green bay"],
    "HOU": ["texans"], "IND": ["colts"], "JAX": ["jaguars", "jags"], "KC": ["chiefs", "kansas city"],
    "LA": ["rams"], "LAC": ["chargers"], "LV": ["raiders", "las vegas"], "MIA": ["dolphins"],
    "MIN": ["vikings"], "NE": ["patriots", "new england"], "NO": ["saints", "new orleans"],
    "NYG": ["giants"], "NYJ": ["jets"], "PHI": ["eagles"], "PIT": ["steelers"],
    "SEA": ["seahawks"], "SF": ["49ers", "san francisco"], "TB": ["buccaneers", "bucs", "tampa bay"],
    "TEN": ["titans"], "WAS": ["commanders"],
}
_TEAM_RE = {t: re.compile(r"\b(?:" + "|".join(re.escape(w) for w in words) + r")\b", re.IGNORECASE)
            for t, words in TEAM_TERMS.items()}
_TAG = re.compile(r"<[^>]+>")


def clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", html.unescape(_TAG.sub(" ", text or ""))).strip()


def parse_feed(xml_text: str, source: str) -> list[dict]:
    """RSS 2.0 items: title, summary, link, published (naive UTC). Items without a date are skipped."""
    out = []
    for item in ET.fromstring(xml_text).iter("item"):
        title, link = clean(item.findtext("title")), clean(item.findtext("link"))
        stamp = item.findtext("pubDate") or item.findtext("{http://purl.org/dc/elements/1.1/}date")
        if not title or not link or not stamp:
            continue
        try:
            published = parsedate_to_datetime(stamp.strip())
        except (TypeError, ValueError):
            continue
        published = (published.astimezone(UTC) if published.tzinfo else published.replace(tzinfo=UTC))
        published = published.replace(tzinfo=None)  # the database stores naive UTC
        out.append({"title": title, "summary": clean(item.findtext("description"))[:SUMMARY_CHARS],
                    "link": link, "published": published, "source": source})
    return out


def teams_in(text: str) -> list[str]:
    """Teams named in the text, in order of first mention."""
    hits = sorted((m.start(), t) for t, rx in _TEAM_RE.items() if (m := rx.search(text)))
    return [t for _, t in hits][:MAX_TEAMS_PER_STORY]


def _story_key(title: str) -> str:
    return hashlib.sha1(re.sub(r"[^a-z0-9]", "", title.lower()).encode()).hexdigest()[:12]


def build_docs(items: list[dict], games: pd.DataFrame) -> pd.DataFrame:
    """rag_docs rows. The same headline from two feeds becomes one story (first feed wins)."""
    seen, docs = set(), []
    sides = pd.concat([
        games.assign(team=games["home_team"]), games.assign(team=games["away_team"]),
    ])[["game_id", "kickoff", "team"]].dropna(subset=["kickoff"]).sort_values("kickoff")
    for it in sorted(items, key=lambda i: i["published"]):
        key = _story_key(it["title"])
        if key in seen:
            continue
        seen.add(key)
        text = f"{it['title']} {it['summary']}"
        teams = teams_in(it["title"]) or teams_in(text)
        for team in teams or [None]:
            game_id = None
            if team:
                nxt = sides[(sides.team == team) & (sides.kickoff > it["published"])
                            & (sides.kickoff <= it["published"] + NEXT_GAME_WINDOW)]
                game_id = nxt.iloc[0].game_id if len(nxt) else None
            body = it["title"] + (". " + it["summary"] if it["summary"] else "")
            docs.append({
                "doc_id": f"news:{key}:{team or 'NFL'}", "kind": "news", "team": team,
                "game_id": game_id, "published_at": it["published"], "title": it["title"],
                "body": f"[{it['source']}] {body}", "source_url": it["link"], "is_synthetic": False,
            })
    return pd.DataFrame(docs, columns=[
        "doc_id", "kind", "team", "game_id", "published_at", "title", "body", "source_url", "is_synthetic"])


FETCH_TRIES = 3
RETRY_WAIT_S = 2.0


def _get_items(name: str, url: str) -> list[dict]:
    """One feed, tried up to FETCH_TRIES times. A publisher sometimes answers a data-centre address with an
    HTML or empty page instead of the feed; that is usually gone a moment later. The last failure is
    re-raised with what the server actually sent, so the run log shows the cause."""
    for attempt in range(1, FETCH_TRIES + 1):
        r = httpx.get(url, timeout=20, follow_redirects=True, headers={"User-Agent": USER_AGENT})
        try:
            r.raise_for_status()
            return parse_feed(r.text, name)
        except (httpx.HTTPError, ET.ParseError):
            if attempt == FETCH_TRIES:
                print(f"  {name}: HTTP {r.status_code}, {r.headers.get('content-type')}, "
                      f"{len(r.text)} chars, starts {r.text[:80]!r}")
                raise
            time.sleep(RETRY_WAIT_S)
    return []


def fetch(feeds: dict[str, str] = FEEDS) -> list[dict]:
    items = []
    for name, url in feeds.items():
        try:
            items += _get_items(name, url)
        except (httpx.HTTPError, ET.ParseError) as exc:
            print(f"  {name}: skipped ({exc.__class__.__name__})")
    return items


def load(conn, docs: pd.DataFrame) -> int:
    """Insert stories not stored yet. Never deletes. Returns the number of new documents."""
    if docs.empty:
        return 0
    have = {r[0] for r in conn.execute("SELECT doc_id FROM rag_docs WHERE kind = 'news'").fetchall()}
    new = docs[~docs["doc_id"].isin(have)]
    if new.empty:
        return 0
    conn.register("_news", new)
    cols = ", ".join(new.columns)
    conn.execute(f"INSERT INTO rag_docs ({cols}) SELECT {cols} FROM _news")
    conn.unregister("_news")
    return len(new)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default=None)
    args = ap.parse_args()
    items = fetch()
    conn = connect(args.db)
    try:
        init_schema(conn)
        games = conn.execute(
            "SELECT game_id, kickoff, home_team, away_team FROM games WHERE NOT is_synthetic").df()
        docs = build_docs(items, games)
        print(f"{len(items)} feed items -> {len(docs)} documents, {load(conn, docs)} new "
              f"({datetime.now():%Y-%m-%d %H:%M})")
    finally:
        conn.close()


if __name__ == "__main__":
    main()
