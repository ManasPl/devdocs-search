# Knowledge guide: DevDocs Search

Every idea this project uses, explained from the start, with where it lives in the code.

---

## 1. What a search engine does

There are two halves:

1. **Crawling:** download pages, find their links, download those, and so on. This is how the engine learns what exists.
2. **Indexing and ranking:** turn the pages into a structure that answers "which pages contain these words?" in milliseconds, then sort those pages so the most useful come first.

Google, Elasticsearch and the search box on a documentation site all do these two things. This project does both, small enough to explain line by line.

---

## 2. Crawling politely: robots.txt

A site publishes `/robots.txt` to say which paths crawlers may fetch:

```
User-agent: *
Disallow: /docs/devel/
Allow: /docs/devel/public/
Disallow: /*?s=
```

The rules come from **RFC 9309**, the robots.txt standard since 2022:

- **Groups.** A crawler follows the group whose `User-agent` matches its own name most specifically. If there's no such group, it follows `*`.
- **Longest match wins.** For a URL, the rule with the longest matching path decides. `Allow: /docs/devel/public/` beats `Disallow: /docs/devel/` for pages under `public/`. If an Allow and a Disallow match with the same length, Allow wins.
- **Wildcards.** `*` matches any characters, and `$` anchors the end of the URL. So `/*.pdf$` blocks PDFs.
- **Errors:**
  - A missing robots.txt (4xx) means everything is allowed.
  - An unreachable one (5xx or a network error) means **nothing** is allowed, because the site may be struggling.

**Why write a parser?** Python's built-in `urllib.robotparser` doesn't support `*` or `$`. On redis.io, whose rules include `Disallow: */?s=`, it would get the answer wrong. `crawler/robots.py` implements the rules above, and its tests use the real robots.txt files of the four sites.

---

## 3. Politeness and the frontier

**Rate limiting per host.** The crawler waits at least 1 second between requests to the same site, and more if `Crawl-delay` asks for it. Different sites are crawled in parallel, so four sites mean about four pages per second in total.

**Retry-After.** A server may answer 429 (too many requests) or 503 (unavailable) with a `Retry-After` header. The crawler pauses that host for that long.

**The frontier** is the list of URLs waiting to be crawled. It lives in Postgres, in the `urls` table:
- Each URL has a state: `queued`, `fetching`, `done`, `failed`, `skipped` or `duplicate`.
- Fetchers claim URLs with `FOR UPDATE SKIP LOCKED`, the same queue technique as the DAG scheduler.
- A crash loses nothing. A URL stuck in `fetching` past its lease goes back to `queued`.

**Scope and caps.** Each site has allowed path prefixes, such as `/3/` for Python, and a page cap. Without them a crawler wanders off into old versions, translations and the rest of the web.

**Breadth-first.** URLs are claimed in order of depth (clicks from the start page), so the important top-level pages are fetched first. If the cap is hit, the pages left out are the deep ones.

---

## 4. One page, many URLs: normalisation and canonicals

These are all the same page:

```
https://docs.python.org/3/library/index.html
https://docs.python.org/3/library/
HTTPS://Docs.Python.org:443/3/library/#top
https://docs.python.org/3/library/./
```

**Normalisation** rewrites URLs into one form before they enter the frontier:
- lowercase scheme and host;
- drop default ports and `#fragments`;
- resolve `./` and `../`;
- sort query parameters.

The frontier's unique constraint on the normalised URL then stops repeats.

**`<link rel="canonical">`** is the page itself saying "my real address is X". It's respected when it points inside the same site.

---

## 5. Duplicate content: hashes and SimHash

Different URLs can still serve the same text.

**Exact duplicates.** The crawler hashes the page's extracted text with SHA-256. Two pages with the same hash are the same content, and the second is marked `duplicate`.

**Near duplicates** are pages that differ only slightly, such as a footer date or one changed sentence. A normal hash is useless here, because one changed letter gives a completely different hash. **SimHash** gives *similar* documents *similar* fingerprints:

1. Split the text into overlapping 3-word "shingles", and keep each distinct shingle once.
2. Hash each shingle to 64 bits.
3. For each of the 64 bit positions, add +1 if the shingle's bit is 1 and −1 if it's 0, summing over all shingles.
4. The fingerprint's bit is 1 where the sum is positive.

Two documents whose fingerprints differ in at most 3 bits are **candidates**. That count is the **Hamming distance**.

**Confirming a candidate.** SimHash is an estimate, so a candidate is checked before anything is thrown away. The engine compares the real sets of shingles with **Jaccard similarity**: shared shingles divided by all shingles. A page is a near-duplicate only if at least 90% of its shingles are shared. Dropping a real page loses it from search, which is worse than keeping one extra copy. Section 11 shows the false match that made this step necessary.

**Finding them fast.** Comparing every page with every other is quadratic. The trick is the **pigeonhole principle**: split the 64 bits into 4 blocks of 16. If two fingerprints differ in at most 3 bits, at least one block must be identical. So index each block, and only compare pages that share a block.

---

## 6. Extracting the text

A documentation page is mostly navigation: menus, sidebars, footers. Indexing those would make every page match "tutorial" and "search". Each site has a **content selector** (`div[role=main]` for Python, `#docContent` for PostgreSQL, and so on), and only that part is indexed. Code blocks are kept, because people search for function names.

---

## 7. The inverted index

A book's index maps words to page numbers. A search engine's **inverted index** maps each term to the documents containing it, and how often:

```
terms                  postings (doc, term frequency)
"skip"      ──▶  [(12, 3), (88, 1), (240, 5)]
"locked"    ──▶  [(12, 2), (240, 4)]
```

To answer "skip locked", the engine reads two short lists instead of scanning every document.

**Tokenizing** turns text into terms:
- lowercase;
- split on anything that isn't a letter or digit, so `skip_locked` and `asyncio.gather` become two words each;
- drop very common words ("the", "and").

There's no **stemming** ("running" → "run"). For code docs, exact identifiers matter more, and a stemmer would mangle names like `aiter`. That's a trade-off, written down here.

---

## 8. Ranking with BM25

A document is a better match when:
- the query terms appear in it **often** (term frequency);
- those terms are **rare** across all documents, so they carry information (inverse document frequency, **IDF**);
- it's **not just long**. A huge page mentions everything once, so long documents are scaled down.

**BM25** combines these. For each query term *t* in document *d*:

```
IDF(t)  = ln(1 + (N − n(t) + 0.5) / (n(t) + 0.5))
score   = IDF(t) × tf × (k1 + 1) / (tf + k1 × (1 − b + b × len(d) / avg_len))
```

- `N` is the number of documents.
- `n(t)` is the number of documents containing *t*.
- `tf` is how often *t* appears in *d*.
- `k1 = 1.2` makes repeated words help less and less: the 10th "skip" adds far less than the 2nd.
- `b = 0.75` sets how much long documents are scaled down.

The document's score is the sum over the query terms.

**Title and body together: BM25F.** A page titled "SELECT" is a better answer to "select" than one that mentions it once, so title matches count ×3. The question is *where* that weight goes. The obvious way is to score the title and body as two separate BM25 sums and add them. That turned out to be wrong (section 11). A very short title gets a huge length bonus, so one title word can outscore a page that matches every query word. **BM25F** (Robertson, Zaragoza and Taylor, 2004) merges the fields *before* saturating:

```
w(t, d) = 3 × tf_title / (1 − b + b × title_len / avg_title_len)
        + 1 × tf_body  / (1 − b + b × body_len  / avg_body_len)
score   = Σ over t of  IDF(t) × w × (k1 + 1) / (w + k1)
```

Since `w × (k1 + 1) / (w + k1)` can never exceed `k1 + 1`, each query term contributes at most `IDF × 2.2`. A page has to match *more of the query* to score higher, not just match one word loudly. `n(t)` counts documents containing *t* in any field.

---

## 9. Snippets

A result shows a short piece of the page with the query words highlighted. The engine slides a window over the page's words and picks the window containing the most distinct query terms. The text is HTML-escaped *before* `<mark>` tags are added, so page content can never inject HTML into the results page.

---

## 10. Measuring a search engine

- **Crawl rate:** pages per minute. This is limited mainly by politeness (1 per second per host), not by the code.
- **Index size:** documents, distinct terms and postings.
- **Query latency:** p50 and p95 over a fixed set of queries. (With 24 queries, p99 would just be the single slowest one.)
- **Quality.** For a fixed list of queries, the page a developer would want is written down by hand. Then:
  - **Hit@3:** how often that page is in the top 3.
  - **MRR** (mean reciprocal rank): 1 if it's first, ½ if second, ⅓ if third, and so on, averaged.

  These numbers let you tell whether a change to the ranking made it better or worse.

---

## 11. What the real crawl taught

The tests passed before the first real crawl. The crawl and the measurements still found these problems, and each one now has a test:

1. **Sites don't follow one layout.** PostgreSQL page headings are `<h2>`, not `<h1>`. Some PostgreSQL pages have no heading at all, so the title falls back to `<title>` with the "PostgreSQL: Documentation: 19:" prefix removed. The Redis docs home page has no `section.prose`, so each site has a *list* of content selectors, tried in order. Look at real pages before writing selectors.
2. **Index pages match everything.** Python's `genindex` and PostgreSQL's `bookindex.html` list every keyword, so they came top for keyword queries without answering anything. They're excluded from the crawl. Changing the scope also removes pages already stored (`Crawler.prune`).
3. **Don't guess a list the site can tell you.** I first excluded FastAPI translations with a guessed language list. It missed Hindi, and 133 `/hi/` pages were crawled. The list now holds exactly the languages the site's own language switcher links to.
4. **SimHash weighted by repeats gave a false match.** FastAPI's `APIRouter` and `FastAPI` reference pages share huge, repeated parameter tables but only 38% of their 3-word shingles. With shingles weighted by repeat count, their fingerprints were 1 bit apart, and a real page was dropped as a "near-duplicate". Two fixes:
   - Count each distinct shingle once. The pair is now 28 bits apart.
   - Confirm every SimHash candidate with the real shingle overlap: at least 90% shared (section 5).

   The trade-off: real mirror pages sharing 94% of their text can sit 4–6 bits apart, beyond the 3-bit candidate limit, so a few near-copies may be kept. Keeping an extra copy is cheaper than losing a page.
5. **The evaluation found the ranking bug.** With title and body scored separately and summed, "stream consumer group" returned "ALTER GROUP" and "DROP GROUP" first: one-word titles matching one query word. XREADGROUP, which matches all three words, came 11th. Switching to BM25F (section 8) raised Hit@3 from 79% to 96% and MRR from 0.73 to 0.86 on the same index and queries. The queries and their expected pages were written before any results were seen. But I did change the ranking after seeing these results, so the real test of BM25F is new queries, not these 24.
6. **Check the cause of a miss before changing the ranking.** Early on, most misses came from pages that hadn't been crawled yet. The one miss left ("redis pipelining") is a page beyond the Redis 800-page cap. It's a coverage miss, and no ranking change would fix it.
7. **Snippets need a sliding window.** Rescoring every window from scratch is O(words × window). Redis's streams page is 200,000 characters. Updating counts as the window slides makes it one pass: 29 ms for a 65,000-word page.

---

## 12. Glossary

| Term | Meaning |
| --- | --- |
| Frontier | The queue of URLs waiting to be crawled |
| robots.txt | A site's rules for crawlers (RFC 9309) |
| Normalisation | Rewriting a URL into one standard form |
| Canonical URL | The address a page declares as its real one |
| Shingle | A run of consecutive words, used for similarity |
| SimHash | A fingerprint where similar texts get similar bits |
| Jaccard similarity | Shared items ÷ all items of two sets; used to confirm near-duplicates |
| Hamming distance | The number of bits that differ between two fingerprints |
| Inverted index | Term → list of documents containing it |
| Posting | One (document, frequency) entry in that list |
| TF / IDF | How often a term is in a document / how rare it is overall |
| BM25 | The standard ranking formula combining TF, IDF and length |
| BM25F | BM25 for documents with fields: merge weighted fields, then saturate once |
| MRR | Mean reciprocal rank: 1/position of the right answer, averaged |

---

## 13. Interview questions to practise

1. How does robots.txt decide between an Allow and a Disallow that both match a URL?
2. What should a crawler do if robots.txt returns 503? Why?
3. How do you stop a crawler from downloading the same page under different URLs?
4. Explain SimHash. Why can't you use SHA-256 for near-duplicates?
5. How does the pigeonhole trick avoid comparing every pair of fingerprints?
6. What's an inverted index, and why is it fast?
7. Walk through BM25. What do k1 and b control?
8. How would you measure whether a ranking change made search better?
9. Why can adding separate BM25 scores for title and body rank the wrong page first? What does BM25F do instead?
10. SimHash says two pages are 1 bit apart. Are they duplicates? How would you check?
11. A query's expected page isn't in the results. What do you check before changing the ranking?
