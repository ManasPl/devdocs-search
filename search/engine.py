"""Answering a query: BM25 ranking in SQL, then snippets (KNOWLEDGE.md sections 8 and 9)."""

from __future__ import annotations

import html
import re
import time
from dataclasses import dataclass

import asyncpg

from search.config import Settings
from search.text import tokenize

# BM25F (section 8): for each query term, merge the weighted, length-normalised frequency
# from every field, then saturate once with k1 and multiply by one IDF.
#   w(t, d) = sum over fields f of  weight_f * tf_f / (1 - b + b * len_f / avg_len_f)
#   score   = sum over t of  idf(t) * w * (k1 + 1) / (w + k1)
#   idf(t)  = ln(1 + (N - n + 0.5) / (n + 0.5)),  n = documents containing t in any field
BM25_SQL = """
WITH q AS (SELECT id FROM terms WHERE term = ANY($1::varchar[])),
stats AS (
    SELECT count(*)::float AS n_docs, avg(body_len)::float AS avg_body, greatest(avg(title_len), 1)::float AS avg_title
    FROM documents
),
df AS (
    SELECT p.term_id, count(DISTINCT p.document_id)::float AS n
    FROM postings p JOIN q ON q.id = p.term_id
    GROUP BY p.term_id
),
weighted AS (
    SELECT p.document_id, p.term_id,
           sum(CASE p.field
                   WHEN 1 THEN $3::float * p.tf / (1 - $5::float + $5::float * d.title_len / stats.avg_title)
                   ELSE p.tf / (1 - $5::float + $5::float * d.body_len / stats.avg_body)
               END) AS w
    FROM postings p
    JOIN q ON q.id = p.term_id
    JOIN documents d ON d.id = p.document_id
    CROSS JOIN stats
    WHERE ($6::smallint IS NULL OR d.site_id = $6)
    GROUP BY p.document_id, p.term_id
),
scored AS (
    SELECT w.document_id,
           sum(ln(1 + (stats.n_docs - df.n + 0.5) / (df.n + 0.5)) * w.w * ($4::float + 1) / (w.w + $4::float))
               AS score,
           count(*) AS matched
    FROM weighted w JOIN df ON df.term_id = w.term_id CROSS JOIN stats
    GROUP BY w.document_id
)
SELECT s.document_id, s.score, s.matched, d.title, d.body, u.url, st.name AS site
FROM scored s
JOIN documents d ON d.id = s.document_id
JOIN urls u ON u.id = d.url_id
JOIN sites st ON st.id = d.site_id
ORDER BY s.score DESC, s.document_id
LIMIT $2
"""

WORD = re.compile(r"\S+")


@dataclass
class Hit:
    url: str
    title: str
    site: str
    score: float
    matched_terms: int
    snippet_html: str


def snippet(body: str, terms: set[str], width: int = 32) -> str:
    """The window of `width` words containing the most distinct query terms (then the most
    matches), found in one pass with a sliding window. Words are HTML-escaped first and then
    highlighted, so page text can never inject markup."""
    words = WORD.findall(body)
    if not words:
        return ""
    hits = [frozenset(t for t in tokenize(w) if t in terms) for w in words]
    counts: dict[str, int] = {}
    total = 0
    best, best_start = (-1, -1), 0
    for i, h in enumerate(hits):
        for t in h:
            counts[t] = counts.get(t, 0) + 1
        total += bool(h)
        if i >= width:  # drop the word leaving the window
            for t in hits[i - width]:
                counts[t] -= 1
                if not counts[t]:
                    del counts[t]
            total -= bool(hits[i - width])
        start = max(0, i - width + 1)
        if i >= width - 1 or i == len(hits) - 1:
            if (len(counts), total) > best:
                best, best_start = (len(counts), total), start
    # Centre the window on the matches it contains, so they have context on both sides.
    inside = [i for i in range(best_start, min(len(words), best_start + width)) if hits[i]]
    if inside:
        mid = (inside[0] + inside[-1]) // 2
        best_start = max(0, min(len(words) - width, mid - width // 2))
    out = []
    for w, h in zip(words[best_start : best_start + width], hits[best_start : best_start + width], strict=True):
        e = html.escape(w)
        out.append(f"<mark>{e}</mark>" if h else e)
    prefix = "… " if best_start > 0 else ""
    suffix = " …" if best_start + width < len(words) else ""
    return prefix + " ".join(out) + suffix


async def search(
    conn: asyncpg.Connection, s: Settings, query: str, limit: int = 10, site_id: int | None = None
) -> tuple[list[Hit], float]:
    terms = list(dict.fromkeys(tokenize(query)))
    if not terms:
        return [], 0.0
    t0 = time.perf_counter()
    rows = await conn.fetch(BM25_SQL, terms, limit, s.title_weight, s.k1, s.b, site_id)
    ms = (time.perf_counter() - t0) * 1000
    tset = set(terms)
    return [
        Hit(r["url"], r["title"], r["site"], round(r["score"], 3), r["matched"], snippet(r["body"], tset)) for r in rows
    ], ms
