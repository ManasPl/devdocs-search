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

1. Split the text into overlapping 3-word "shingles".
2. Hash each shingle to 64 bits.
3. For each of the 64 bit positions, add +1 if the shingle's bit is 1 and −1 if it's 0, summing over all shingles.
4. The fingerprint's bit is 1 where the sum is positive.

Two documents are near-duplicates if their fingerprints differ in at most 3 bits. That count is the **Hamming distance**.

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

The document's score is the sum over the query terms. Title matches are scored separately and weighted ×3, because a page titled "SELECT" is a better answer to "select" than one that mentions it once.

---

## 9. Snippets

A result shows a short piece of the page with the query words highlighted. The engine slides a window over the page's words and picks the window containing the most distinct query terms. The text is HTML-escaped *before* `<mark>` tags are added, so page content can never inject HTML into the results page.

---

## 10. Measuring a search engine

- **Crawl rate:** pages per minute. This is limited mainly by politeness (1 per second per host), not by the code.
- **Index size:** documents, distinct terms and postings.
- **Query latency:** p50 and p99 over a fixed set of queries.
- **Quality.** For a fixed list of queries, the page a developer would want is written down by hand. Then:
  - **Hit@3:** how often that page is in the top 3.
  - **MRR** (mean reciprocal rank): 1 if it's first, ½ if second, ⅓ if third, and so on, averaged.

  These numbers let you tell whether a change to the ranking made it better or worse.

---

## 11. Glossary

| Term | Meaning |
| --- | --- |
| Frontier | The queue of URLs waiting to be crawled |
| robots.txt | A site's rules for crawlers (RFC 9309) |
| Normalisation | Rewriting a URL into one standard form |
| Canonical URL | The address a page declares as its real one |
| Shingle | A run of consecutive words, used for similarity |
| SimHash | A fingerprint where similar texts get similar bits |
| Hamming distance | The number of bits that differ between two fingerprints |
| Inverted index | Term → list of documents containing it |
| Posting | One (document, frequency) entry in that list |
| TF / IDF | How often a term is in a document / how rare it is overall |
| BM25 | The standard ranking formula combining TF, IDF and length |
| MRR | Mean reciprocal rank: 1/position of the right answer, averaged |

---

## 12. Interview questions to practise

1. How does robots.txt decide between an Allow and a Disallow that both match a URL?
2. What should a crawler do if robots.txt returns 503? Why?
3. How do you stop a crawler from downloading the same page under different URLs?
4. Explain SimHash. Why can't you use SHA-256 for near-duplicates?
5. How does the pigeonhole trick avoid comparing every pair of fingerprints?
6. What's an inverted index, and why is it fast?
7. Walk through BM25. What do k1 and b control?
8. How would you measure whether a ranking change made search better?
