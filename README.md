# DevDocs Search

A web crawler and search engine for developer documentation: Python, PostgreSQL, Redis and FastAPI. The crawler follows each site's robots.txt and waits between requests to the same host. It skips duplicate and near-duplicate pages. The search engine builds its own **inverted index** in Postgres and ranks results with **BM25**, the formula behind Lucene and Elasticsearch, written out here so every step can be explained.

Try a search like "SKIP LOCKED", "asyncio gather timeout" or "redis stream consumer group".

> **Status:** design written; code in progress. The learning notes for every concept are in [KNOWLEDGE.md](KNOWLEDGE.md).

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
  - **SimHash** for near-duplicates, with an index that finds similar fingerprints without comparing every pair.
- **Indexing:** a tokenizer, an inverted index (term → documents) and document lengths. Titles count more than body text.
- **Ranking:** BM25 computed in SQL, with snippets that highlight the matched words.
- **Measured:** crawl rate, index size, query latency (p50/p99), and result quality on a fixed set of test queries.

## Stack

Python 3.12, httpx (async), BeautifulSoup and lxml, PostgreSQL 16 with asyncpg, FastAPI, Docker Compose, pytest and GitHub Actions.
