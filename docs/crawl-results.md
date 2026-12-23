# Crawl results

One full crawl on 2026-12-23, from an empty database, with the code in this repository.

| Site | Indexed | Duplicates | Dead links (404) | Other skipped | Left in queue | Note |
| --- | ---: | ---: | ---: | ---: | ---: | --- |
| docs.python.org/3 | 536 | 1 | 0 | 2 | 0 | whole site |
| postgresql.org/docs/current | 1,154 | 1 | 0 | 0 | 0 | whole site |
| fastapi.tiangolo.com (English) | 154 | 1 | 13 | 2 | 0 | whole site |
| redis.io/docs/latest | 800 | 44 | 0 | 9 | 1,620 | stopped at its 800-page cap |
| **Total** | **2,644** | **47** | **13** | **13** | | |

- **Time:** 19.3 minutes for 2,644 documents. The four sites were crawled in parallel, with at most one request per host per second, so politeness is the limit, not the code.
- **Index:** 52,592 distinct terms, 814,103 postings. The database is 105 MB, of which the postings take 75 MB.
- **Duplicates:**
  - 23 were caught by `rel=canonical`.
  - 24 were Redis near-duplicates caught by SimHash. Each was confirmed by sharing 94–99% of its 3-word shingles with an indexed page.
- **Dead links:** 13 FastAPI pages linked from the release notes no longer exist. `GET /api/dead-links` lists each one with the page that links to it.
- **Robots.txt:** no URL inside the four crawl scopes was disallowed.

## What the first crawl got wrong (fixed before this one)

| Problem | How it showed | Fix |
| --- | --- | --- |
| SimHash weighted shingles by how often they repeat | FastAPI's `APIRouter` and `FastAPI` reference pages came out 1 bit apart, but share only 38% of their text: a real page was dropped | Count each distinct shingle once, and confirm every candidate with the real shingle overlap (≥ 90%) |
| The FastAPI language list was guessed | 133 Hindi pages (`/hi/`) were crawled | The exclude list holds exactly the languages the site's language switcher links to |
| PostgreSQL's keyword index page | `bookindex.html` came top for keyword queries | Excluded, like Python's `genindex` |

## Ranking: before and after BM25F

Same index, same 24 queries (`eval/queries.json`, written before any results were seen):

| Ranking | Hit@3 | MRR |
| --- | ---: | ---: |
| BM25 per field, summed (title ×3) | 79% | 0.73 |
| BM25F: fields merged, then saturated once | **96%** | **0.86** |

The one query still missing is "redis pipelining". Its page was never fetched because of the Redis cap: a coverage miss, not a ranking one.
