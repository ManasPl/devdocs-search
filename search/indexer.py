"""Stores a page as a document and adds it to the inverted index (KNOWLEDGE.md sections 5 and 7)."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass

import asyncpg

from search.text import (
    Page,
    blocks,
    content_hash,
    hamming,
    jaccard,
    shingles,
    simhash,
    to_signed,
    to_unsigned,
    tokenize,
)


@dataclass
class Stored:
    outcome: str  # indexed | duplicate | empty
    document_id: int | None = None
    reason: str | None = None


async def near_duplicate(
    conn: asyncpg.Connection, tokens: list[str], fp: int, max_bits: int, min_jaccard: float
) -> tuple[int, int, float] | None:
    """Find a stored document that is really a near-copy. SimHash narrows the search: only
    documents sharing one of the four 16-bit blocks (pigeonhole) and within max_bits are
    candidates. Each candidate is then confirmed by the real overlap of 3-word shingles."""
    b = blocks(fp)
    rows = await conn.fetch(
        """SELECT DISTINCT d.id, d.simhash FROM simhash_blocks s JOIN documents d ON d.id = s.document_id
           WHERE (s.block, s.value) IN ((0, $1), (1, $2), (2, $3), (3, $4))""",
        *b,
    )
    close = sorted((hamming(fp, to_unsigned(r["simhash"])), r["id"]) for r in rows)
    mine = None
    for dist, doc_id in close:
        if dist > max_bits:
            break
        mine = mine or shingles(tokens)
        body = await conn.fetchval("SELECT body FROM documents WHERE id = $1", doc_id)
        j = jaccard(mine, shingles(tokenize(body)))
        if j >= min_jaccard:
            return doc_id, dist, j
    return None


async def store(
    conn: asyncpg.Connection, url_id: int, site_id: int, page: Page, near_dup_bits: int, min_jaccard: float = 0.9
) -> Stored:
    body = tokenize(page.text)
    title = tokenize(page.title)
    if not body:
        return Stored("empty", reason="no text in the content area")
    h = content_hash(page.text)
    fp = simhash(body)
    async with conn.transaction():
        same = await conn.fetchval("SELECT id FROM documents WHERE content_hash = $1", h)
        if same:
            return Stored("duplicate", same, "same text as an indexed page")
        near = await near_duplicate(conn, body, fp, near_dup_bits, min_jaccard)
        if near:
            return Stored(
                "duplicate", near[0], f"near-duplicate: SimHash {near[1]} bits apart, {near[2]:.0%} shingles shared"
            )
        doc_id = await conn.fetchval(
            """INSERT INTO documents(url_id, site_id, title, body, content_hash, simhash, body_len, title_len)
               VALUES ($1, $2, $3, $4, $5, $6, $7, $8)
               ON CONFLICT (content_hash) DO NOTHING RETURNING id""",
            url_id,
            site_id,
            page.title,
            page.text,
            h,
            to_signed(fp),
            len(body),
            len(title),
        )
        if doc_id is None:  # another fetcher stored the same text a moment ago
            return Stored(
                "duplicate",
                await conn.fetchval("SELECT id FROM documents WHERE content_hash = $1", h),
                "same text as an indexed page",
            )
        await conn.executemany(
            "INSERT INTO simhash_blocks(block, value, document_id) VALUES ($1, $2, $3)",
            [(i, v, doc_id) for i, v in enumerate(blocks(fp))],
        )
        counts = {0: Counter(body), 1: Counter(title)}
        vocab = sorted(set(body) | set(title))  # sorted: concurrent inserts take locks in the same order
        await conn.execute("INSERT INTO terms(term) SELECT unnest($1::varchar[]) ON CONFLICT (term) DO NOTHING", vocab)
        ids = dict(await conn.fetch("SELECT term, id FROM terms WHERE term = ANY($1::varchar[])", vocab))
        await conn.copy_records_to_table(
            "postings",
            columns=["term_id", "field", "document_id", "tf"],
            records=[(ids[t], field, doc_id, tf) for field, c in counts.items() for t, tf in c.items()],
        )
    return Stored("indexed", doc_id)
