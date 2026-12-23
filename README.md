# DevDocs Search

A web crawler and search engine for developer documentation: Python, PostgreSQL, Redis and FastAPI. The crawler follows each site's robots.txt and waits between requests to the same host. It skips duplicate and near-duplicate pages. The search engine builds its own **inverted index** in Postgres and ranks results with **BM25**, the formula behind Lucene and Elasticsearch, written out here so every step can be explained.

Try a search like "SKIP LOCKED", "asyncio gather timeout" or "redis stream consumer group".

![Search results for "stream consumer group"](docs/search-page.jpg)

## Results

From one full crawl ([docs/crawl-results.md](docs/crawl-results.md)) and 24 test queries ([docs/eval-results.md](docs/eval-results.md)):

| | |
| --- | --- |
| Pages indexed | **2,644**: Python 536, PostgreSQL 1,154 and FastAPI 154 (each whole site), plus Redis 800 (capped) |
| Crawl time | 19.3 min, at most 1 request per second per host |
| Index | 52,592 terms, 814,103 postings, 105 MB in Postgres |
| Duplicates skipped | 47: 23 by `rel=canonical`, 24 near-duplicates (SimHash, each confirmed by ≥ 90% shared text) |
| Search quality | **Hit@3 96%, MRR 0.86** (up from 79% and 0.73 after switching to BM25F) |
| Query time | p50 7 ms, p95 17 ms |

The first real crawl and the evaluation found three bugs that the tests had missed:

1. SimHash dropped a real page as a "near-duplicate".
2. A guessed language list let 133 Hindi pages in.
3. A ranking that summed title and body scores put "ALTER GROUP" first for "stream consumer group".

[KNOWLEDGE.md section 11](KNOWLEDGE.md#11-what-the-real-crawl-taught) explains each one and its fix. The learning notes for every concept are in [KNOWLEDGE.md](KNOWLEDGE.md).

## What it shows

- **Polite crawling:**
  - Its own robots.txt parser, following RFC 9309 with `*` and `$` wildcards. Python's built-in parser doesn't support wildcards.
  - One request per second per host, honouring `Retry-After`.
  - A page cap and a URL scope per site.
- **A crawl frontier in Postgres:** URLs are claimed with `SKIP LOCKED`, retried with backoff, and dead links are recorded along with the page that linked to them.
- **Duplicates:**
  - URL normalisation.
  - `rel=canonical`.
  - An exact content hash.
  - **SimHash** for near-duplicates, with an index that finds similar fingerprints without comparing every pair. Each candidate is confirmed by the real overlap of the text.
- **Indexing:** a tokenizer, an inverted index (term → documents) and document lengths. Titles count more than body text.
- **Ranking:** **BM25F** computed in SQL (title and body merged, then saturated once), with snippets that highlight the matched words.
- **Measured:** crawl rate, index size, query latency (p50/p95), and result quality on a fixed set of test queries.

## Stack

Python 3.12, httpx (async), BeautifulSoup and lxml, PostgreSQL 16 with asyncpg, FastAPI, Docker Compose, pytest and GitHub Actions.

## Run it

```bash
docker compose up -d                          # Postgres on port 5438
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
.venv/bin/python -m search.crawl --max-pages 50          # quick: 50 pages per site, ~1 min
.venv/bin/python -m search.crawl                         # full: ~20 min
.venv/bin/uvicorn search.api:app --port 8003             # http://localhost:8003
.venv/bin/python -m eval.run                             # Hit@3, MRR, query times
.venv/bin/pytest -q                                      # 65 tests; the crawler tests use a fake web server
```

The crawler can be stopped and started again: it continues from the frontier in Postgres. API: `GET /api/search?q=…&site=…`, `GET /api/stats`, `GET /api/dead-links`.

## Layout

| Path | What it does |
| --- | --- |
| `search/robots.py` | robots.txt parser (RFC 9309) |
| `search/urls.py` | URL normalisation and per-site scope |
| `search/text.py` | Content extraction, tokenizer, SimHash |
| `search/crawl.py` | Frontier, politeness, retries, redirects, canonicals |
| `search/indexer.py` | Duplicate checks and the inverted index |
| `search/engine.py` | BM25F in SQL, snippets |
| `search/api.py`, `search/static/` | Search API and page |
| `migrations/001_schema.sql` | Tables: sites, urls, documents, simhash_blocks, terms, postings |
| `eval/` | Test queries and the evaluation script |
