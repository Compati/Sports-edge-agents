"""Retrieval over `rag_docs`: filter first (team, game, kind, point in time), then rank.

Ranking is TF-IDF cosine similarity within the filtered candidates, with newest-first as the
tie-break and as the whole ordering when there is no query. No embeddings model yet: the corpus is
short structured reports, where keyword match is enough, and this keeps everything offline and
deterministic. `rag_docs.embedding` stays empty until free-text news arrives.
"""
from __future__ import annotations

from datetime import datetime
from typing import Any

import duckdb
from sklearn.feature_extraction.text import TfidfVectorizer
from sklearn.metrics.pairwise import linear_kernel

CANDIDATE_CAP = 500  # newest N documents that pass the filters


def candidates(
    conn: duckdb.DuckDBPyConnection,
    team: str | None = None,
    game_id: str | None = None,
    kinds: list[str] | None = None,
    as_of: datetime | None = None,
) -> list[dict[str, Any]]:
    """Documents passing the filters, newest first. Anything published after `as_of` is excluded."""
    where, params = ["TRUE"], []
    if team:
        where.append("team = ?")
        params.append(team.upper())
    if game_id:
        where.append("game_id = ?")
        params.append(game_id)
    if kinds:
        where.append(f"kind IN ({', '.join('?' * len(kinds))})")
        params += kinds
    if as_of is not None:
        where.append("published_at IS NOT NULL AND published_at <= ?")
        params.append(as_of)
    cur = conn.execute(
        "SELECT doc_id, kind, team, game_id, published_at, title, body, source_url, is_synthetic"
        f" FROM rag_docs WHERE {' AND '.join(where)} ORDER BY published_at DESC NULLS LAST, doc_id"
        f" LIMIT {CANDIDATE_CAP}",
        params,
    )
    cols = [d[0] for d in cur.description]
    return [dict(zip(cols, r, strict=True)) for r in cur.fetchall()]


def rank(docs: list[dict[str, Any]], query: str, limit: int) -> list[tuple[dict[str, Any], float]]:
    """(doc, score) best first. With no query the score is 0 and the order is newest first."""
    if not docs:
        return []
    if not query.strip():
        return [(d, 0.0) for d in docs[:limit]]
    texts = [f"{d['title'] or ''} {d['body']}" for d in docs]
    try:
        matrix = TfidfVectorizer(stop_words="english", sublinear_tf=True).fit_transform(texts + [query])
    except ValueError:  # query and corpus have no usable words
        return [(d, 0.0) for d in docs[:limit]]
    scores = linear_kernel(matrix[-1], matrix[:-1]).ravel()
    order = sorted(range(len(docs)), key=lambda i: (-scores[i], i))  # i is newest-first rank
    return [(docs[i], float(scores[i])) for i in order[:limit]]
