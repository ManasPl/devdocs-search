-- DevDocs Search schema. Section numbers refer to KNOWLEDGE.md.

CREATE TABLE sites (
    id          SMALLSERIAL PRIMARY KEY,
    name        VARCHAR(50) UNIQUE NOT NULL,
    host        VARCHAR(255) UNIQUE NOT NULL,
    robots_txt  TEXT,
    robots_status INT,                      -- NULL = fetch failed (treated as disallow all)
    robots_fetched_at TIMESTAMPTZ
);

-- The crawl frontier: every URL ever seen, and what happened to it (section 3).
CREATE TABLE urls (
    id               BIGSERIAL PRIMARY KEY,
    url              TEXT UNIQUE NOT NULL,      -- normalised (section 4)
    site_id          SMALLINT NOT NULL REFERENCES sites(id),
    depth            INT NOT NULL,              -- clicks from the start page: crawled breadth-first
    state            VARCHAR(12) NOT NULL DEFAULT 'queued'
                     CHECK (state IN ('queued', 'fetching', 'done', 'failed', 'skipped', 'duplicate')),
    found_on         BIGINT REFERENCES urls(id), -- the page that linked here (for dead-link reports)
    attempts         INT NOT NULL DEFAULT 0,
    next_try_at      TIMESTAMPTZ NOT NULL DEFAULT now(),
    lease_expires_at TIMESTAMPTZ,
    http_status      INT,
    reason           TEXT,                      -- why skipped/failed/duplicate
    duplicate_of     BIGINT,                    -- documents.id for duplicates
    fetched_at       TIMESTAMPTZ
);
CREATE INDEX idx_urls_frontier ON urls(site_id, depth, id) WHERE state = 'queued';
CREATE INDEX idx_urls_leases ON urls(lease_expires_at) WHERE state = 'fetching';

CREATE TABLE documents (
    id            BIGSERIAL PRIMARY KEY,
    url_id        BIGINT UNIQUE NOT NULL REFERENCES urls(id),
    site_id       SMALLINT NOT NULL REFERENCES sites(id),
    title         TEXT NOT NULL,
    body          TEXT NOT NULL,
    content_hash  CHAR(64) UNIQUE NOT NULL,     -- exact duplicates can't be stored twice (section 5)
    simhash       BIGINT NOT NULL,
    body_len      INT NOT NULL,                 -- tokens, for BM25 length normalisation
    title_len     INT NOT NULL,
    indexed_at    TIMESTAMPTZ NOT NULL DEFAULT now()
);

-- SimHash split into four 16-bit blocks; near-duplicates share at least one (section 5).
CREATE TABLE simhash_blocks (
    block        SMALLINT NOT NULL,
    value        INT NOT NULL,
    document_id  BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    PRIMARY KEY (block, value, document_id)
);

-- The inverted index (section 7).
CREATE TABLE terms (
    id    SERIAL PRIMARY KEY,
    term  VARCHAR(60) UNIQUE NOT NULL
);
CREATE TABLE postings (
    term_id      INT NOT NULL REFERENCES terms(id),
    field        SMALLINT NOT NULL CHECK (field IN (0, 1)),   -- 0 body, 1 title
    document_id  BIGINT NOT NULL REFERENCES documents(id) ON DELETE CASCADE,
    tf           INT NOT NULL CHECK (tf > 0),
    PRIMARY KEY (term_id, field, document_id)
);
