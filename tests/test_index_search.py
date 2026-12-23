from search import engine, indexer
from search.text import Page
from tests.conftest import settings

BODY = "Locking rows with SELECT FOR UPDATE makes other transactions wait. " * 5


async def add(pool, url: str, title: str, text: str, site: str = "postgresql"):
    async with pool.acquire() as c:
        sid = await c.fetchval(
            "INSERT INTO sites(name, host) VALUES ($1::varchar, $1::varchar || '.test') "
            "ON CONFLICT (name) DO UPDATE SET name = excluded.name "
            "RETURNING id",
            site,
        )
        uid = await c.fetchval("INSERT INTO urls(url, site_id, depth) VALUES ($1, $2, 0) RETURNING id", url, sid)
        return await indexer.store(c, uid, sid, Page(title, text, [], None), 3)


async def test_exact_and_near_duplicates(pool):
    a = await add(pool, "https://x.test/a", "Locks", BODY + " original ending here")
    assert a.outcome == "indexed"
    same = await add(pool, "https://x.test/b", "Locks", BODY + " original ending here")
    assert (same.outcome, same.document_id) == ("duplicate", a.document_id)
    assert same.reason == "same text as an indexed page"
    long_text = " ".join(f"word{i % 97} topic{i % 13} item{i}" for i in range(600))
    base = await add(pool, "https://x.test/c", "Long", long_text)
    near = await add(pool, "https://x.test/d", "Long", long_text.replace("item300 ", "item300 edited "))
    assert base.outcome == "indexed" and near.outcome == "duplicate" and "near-duplicate" in near.reason
    other = await add(pool, "https://x.test/e", "Other", "asyncio gather runs awaitables concurrently " * 20)
    assert other.outcome == "indexed"
    assert await pool.fetchval("SELECT count(*) FROM documents") == 3


async def test_empty_page_not_indexed(pool):
    assert (await add(pool, "https://x.test/empty", "Hub", "the and of")).outcome == "empty"


async def search(pool, q, **kw):
    async with pool.acquire() as c:
        hits, _ = await engine.search(c, settings(), q, **kw)
    return hits


async def test_bm25_prefers_title_rare_terms_and_short_documents(pool):
    await add(pool, "https://x.test/select", "SELECT", "SELECT retrieves rows. SKIP LOCKED skips locked rows.")
    await add(
        pool,
        "https://x.test/long",
        "Concurrency control",
        "Concurrency " * 300 + "SKIP LOCKED is mentioned once in this very long page.",
    )
    await add(pool, "https://x.test/update", "UPDATE", "UPDATE changes rows. Rows are changed by UPDATE.")
    hits = await search(pool, "skip locked")
    assert [h.url for h in hits[:2]] == ["https://x.test/select", "https://x.test/long"]
    assert hits[0].matched_terms == 2
    assert "<mark>SKIP</mark> <mark>LOCKED</mark>" in hits[0].snippet_html
    # 'select' is in a title: that page wins even though another page says 'rows' more often.
    assert (await search(pool, "select rows"))[0].url == "https://x.test/select"


async def test_site_filter_and_no_terms(pool):
    await add(pool, "https://x.test/pg", "Locks", BODY, site="postgresql")
    await add(pool, "https://y.test/py", "Locks", BODY + " in Python", site="python")
    sid = await pool.fetchval("SELECT id FROM sites WHERE name = 'python'")
    assert [h.site for h in await search(pool, "locking rows", site_id=sid)] == ["python"]
    assert await search(pool, "the and") == []  # only stopwords


async def test_snippet_escapes_page_text(pool):
    await add(pool, "https://x.test/xss", "Danger", "<script>alert(1)</script> inject markup " * 3)
    snip = (await search(pool, "inject"))[0].snippet_html
    assert "<script>" not in snip and "&lt;script&gt;" in snip and "<mark>inject</mark>" in snip


async def test_simhash_candidate_must_share_real_text(pool, monkeypatch):
    """A fingerprint collision alone never marks a page as a duplicate: overlap is checked."""
    from search import text

    monkeypatch.setattr(indexer, "simhash", lambda tokens: 0x1234)  # every page gets the same fingerprint
    a = await add(pool, "https://x.test/a", "A", "postgres vacuum freezes old tuples " * 10)
    b = await add(pool, "https://x.test/b", "B", "asyncio tasks run coroutines concurrently " * 10)
    assert (a.outcome, b.outcome) == ("indexed", "indexed")
    assert text.jaccard({"x"}, {"x"}) == 1.0


async def test_one_short_title_hit_does_not_beat_a_page_matching_every_term(pool):
    """Found in the real crawl: with per-field BM25 summed, 'ALTER GROUP' beat XREADGROUP
    for 'stream consumer group'. BM25F saturates the merged fields once, so it can't."""
    await add(pool, "https://x.test/alter-group", "ALTER GROUP", "ALTER GROUP changes the attributes of a user group.")
    await add(
        pool,
        "https://x.test/xreadgroup",
        "XREADGROUP",
        "Read entries from a stream as a consumer in a consumer group. The group tracks each consumer.",
    )
    for i in range(30):  # enough other documents for realistic IDF values
        await add(pool, f"https://x.test/filler{i}", f"Page {i}", f"unrelated filler text number {i} about tables")
    assert (await search(pool, "stream consumer group"))[0].url == "https://x.test/xreadgroup"
