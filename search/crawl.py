"""The crawler (KNOWLEDGE.md sections 2-6).

  python -m search.crawl                       # all four sites, up to each site's page cap
  python -m search.crawl --sites python --max-pages 50

One loop per site: each host gets at most one request at a time, at least 1 s apart
(longer if robots.txt asks), so four sites are crawled in parallel at ~4 pages/s total.
"""

from __future__ import annotations

import argparse
import asyncio
import logging
import time
from dataclasses import replace
from email.utils import parsedate_to_datetime

import asyncpg
import httpx

from search import indexer
from search.config import SITES, Settings, Site
from search.db import create_pool, migrate
from search.robots import Robots
from search.text import extract
from search.urls import in_scope, normalize

log = logging.getLogger("crawl")
RETRYABLE = {429, 500, 502, 503, 504}


def retry_after_seconds(value: str | None) -> float | None:
    if not value:
        return None
    try:
        return max(0.0, float(value))
    except ValueError:
        try:
            return max(0.0, parsedate_to_datetime(value).timestamp() - time.time())
        except (TypeError, ValueError):
            return None


class Crawler:
    def __init__(self, settings: Settings, pool: asyncpg.Pool, http: httpx.AsyncClient):
        self.s, self.pool, self.http = settings, pool, http
        self.site_ids: dict[str, int] = {}
        self.robots: dict[str, tuple[Robots, float]] = {}
        self.next_allowed: dict[str, float] = {}
        self.counts: dict[str, dict[str, int]] = {}

    # ---- setup ---------------------------------------------------------------------------

    async def setup(self, sites: list[Site]) -> None:
        async with self.pool.acquire() as c:
            for site in SITES:  # every site gets an id, so cross-site links can be queued
                self.site_ids[site.name] = await c.fetchval(
                    """INSERT INTO sites(name, host) VALUES ($1, $2)
                       ON CONFLICT (name) DO UPDATE SET host = $2 RETURNING id""",
                    site.name,
                    site.host,
                )
            # Anything left 'fetching' by a crash goes back in the queue.
            await c.execute("UPDATE urls SET state = 'queued' WHERE state = 'fetching' AND lease_expires_at < now()")
        await self.prune()
        for site in sites:
            async with self.pool.acquire() as c:
                await self.enqueue(c, [site.start_url], None, -1, None)

    async def prune(self) -> int:
        """Apply scope changes to what is already stored: URLs now out of scope are marked
        skipped and their documents leave the index."""
        async with self.pool.acquire() as c:
            rows = await c.fetch("SELECT id, url FROM urls WHERE state IN ('queued', 'done', 'duplicate')")
            gone = [r["id"] for r in rows if in_scope(r["url"]) is None]
            if gone:
                async with c.transaction():
                    await c.execute("DELETE FROM documents WHERE url_id = ANY($1::bigint[])", gone)
                    await c.execute(
                        "UPDATE urls SET state = 'skipped', reason = 'out of scope' WHERE id = ANY($1::bigint[])", gone
                    )
                log.info("pruned %s URLs that are now out of scope", len(gone))
        return len(gone)

    async def robots_for(self, site: Site) -> Robots:
        cached = self.robots.get(site.host)
        if cached and time.monotonic() - cached[1] < self.s.robots_ttl_seconds:
            return cached[0]
        status, text = None, ""
        try:
            r = await self.http.get(f"https://{site.host}/robots.txt")
            status, text = r.status_code, r.text
        except httpx.HTTPError as e:
            log.warning("%s: robots.txt unreachable (%s): crawling nothing there for now", site.host, e)
        robots = Robots.from_response(status, text)
        async with self.pool.acquire() as c:
            await c.execute(
                "UPDATE sites SET robots_txt = $2, robots_status = $3, robots_fetched_at = now() WHERE host = $1",
                site.host,
                text[:500_000],
                status,
            )
        self.robots[site.host] = (robots, time.monotonic())
        return robots

    # ---- frontier --------------------------------------------------------------------------

    async def enqueue(self, conn, links: list[str], base: str | None, depth: int, found_on: int | None) -> int:
        rows = {}
        for link in links:
            url = normalize(link, base)
            site = in_scope(url) if url else None
            if site is None or url in rows:
                continue
            robots = await self.robots_for(site)
            ok = robots.allowed(url, self.s.bot_token)
            rows[url] = (
                url,
                self.site_ids[site.name],
                depth + 1,
                "queued" if ok else "skipped",
                None if ok else "disallowed by robots.txt",
            )
        if not rows:
            return 0
        recs = list(rows.values())
        res = await conn.execute(
            """INSERT INTO urls(url, site_id, depth, state, reason, found_on)
               SELECT u, s, d, st, r, $6 FROM unnest($1::text[], $2::smallint[], $3::int[], $4::varchar[], $5::text[])
                    AS t(u, s, d, st, r)
               ON CONFLICT (url) DO NOTHING""",
            [r[0] for r in recs],
            [r[1] for r in recs],
            [r[2] for r in recs],
            [r[3] for r in recs],
            [r[4] for r in recs],
            found_on,
        )
        return int(res.split()[-1])

    async def claim(self, site_id: int) -> asyncpg.Record | None:
        async with self.pool.acquire() as c:
            return await c.fetchrow(
                """UPDATE urls SET state = 'fetching', attempts = attempts + 1,
                       lease_expires_at = now() + make_interval(secs => $2)
                   WHERE id = (SELECT id FROM urls
                               WHERE site_id = $1 AND state = 'queued' AND next_try_at <= now()
                               ORDER BY depth, id FOR UPDATE SKIP LOCKED LIMIT 1)
                   RETURNING id, url, depth, attempts""",
                site_id,
                self.s.lease_seconds,
            )

    async def finish(
        self, row, state: str, status: int | None = None, reason: str | None = None, duplicate_of: int | None = None
    ) -> None:
        async with self.pool.acquire() as c:
            await c.execute(
                """UPDATE urls SET state = $2, http_status = $3, reason = $4, duplicate_of = $5,
                       fetched_at = now(), lease_expires_at = NULL WHERE id = $1""",
                row["id"],
                state,
                status,
                reason,
                duplicate_of,
            )

    async def retry(self, row, status: int | None, reason: str, wait: float | None = None) -> None:
        if row["attempts"] >= self.s.max_attempts:
            await self.finish(row, "failed", status, f"{reason} (gave up after {row['attempts']} attempts)")
            return
        wait = wait if wait is not None else self.s.retry_base_seconds * 2 ** (row["attempts"] - 1)
        async with self.pool.acquire() as c:
            await c.execute(
                """UPDATE urls SET state = 'queued', http_status = $2, reason = $3, lease_expires_at = NULL,
                       next_try_at = now() + make_interval(secs => $4) WHERE id = $1""",
                row["id"],
                status,
                reason,
                wait,
            )

    # ---- one site --------------------------------------------------------------------------

    async def wait_turn(self, site: Site, robots: Robots) -> None:
        delay = max(self.s.min_delay_seconds, robots.crawl_delay(self.s.bot_token) or 0)
        now = time.monotonic()
        start = max(now, self.next_allowed.get(site.host, 0))
        self.next_allowed[site.host] = start + delay
        if start > now:
            await asyncio.sleep(start - now)

    async def run_site(self, site: Site) -> None:
        sid = self.site_ids[site.name]
        n = self.counts.setdefault(site.name, {})
        while True:
            indexed = await self.pool.fetchval("SELECT count(*) FROM documents WHERE site_id = $1", sid)
            if indexed >= site.max_pages:
                log.info("%s: reached its cap of %s pages", site.name, site.max_pages)
                return
            row = await self.claim(sid)
            if row is None:
                waiting = await self.pool.fetchval(
                    "SELECT count(*) FROM urls WHERE site_id = $1 AND state IN ('queued', 'fetching')", sid
                )
                if waiting == 0:
                    log.info("%s: nothing left to crawl", site.name)
                    return
                await asyncio.sleep(1)  # retries scheduled for later
                continue
            robots = await self.robots_for(site)
            if not robots.allowed(row["url"], self.s.bot_token):  # robots.txt may have changed
                await self.finish(row, "skipped", reason="disallowed by robots.txt")
                continue
            await self.wait_turn(site, robots)
            outcome = await self.fetch_one(site, row)
            n[outcome] = n.get(outcome, 0) + 1

    async def fetch_one(self, site: Site, row) -> str:
        url = row["url"]
        try:
            async with self.http.stream("GET", url) as r:
                if r.status_code in RETRYABLE:
                    wait = retry_after_seconds(r.headers.get("retry-after"))
                    if wait:  # the server asked us to slow down: pause the whole host
                        self.next_allowed[site.host] = time.monotonic() + wait
                    await self.retry(row, r.status_code, f"HTTP {r.status_code}", wait)
                    return "retry"
                if r.status_code != 200:
                    await self.finish(row, "failed", r.status_code, f"HTTP {r.status_code}")
                    return "failed"
                final = normalize(str(r.url))
                if final != url:
                    # Redirected: queue the real address (if allowed) and skip this one.
                    async with self.pool.acquire() as c:
                        await self.enqueue(c, [final], None, row["depth"] - 1, row["id"])
                    await self.finish(row, "skipped", r.status_code, f"redirects to {final}")
                    return "redirect"
                if "html" not in r.headers.get("content-type", ""):
                    await self.finish(row, "skipped", r.status_code, f"not HTML: {r.headers.get('content-type')}")
                    return "skipped"
                body = bytearray()
                async for chunk in r.aiter_bytes():
                    body.extend(chunk)
                    if len(body) > self.s.max_bytes:
                        await self.finish(row, "skipped", r.status_code, f"larger than {self.s.max_bytes} bytes")
                        return "skipped"
                html = body.decode(r.encoding or "utf-8", "replace")
        except (httpx.TimeoutException, httpx.TransportError) as e:
            await self.retry(row, None, f"{type(e).__name__}")
            return "retry"

        page = extract(html, site, self.s.max_text_chars)
        canonical = normalize(page.canonical, url) if page.canonical else None
        if canonical and canonical != url and in_scope(canonical):
            async with self.pool.acquire() as c:
                await self.enqueue(c, [canonical], None, row["depth"] - 1, row["id"])
            await self.finish(row, "duplicate", 200, f"canonical is {canonical}")
            return "canonical"
        async with self.pool.acquire() as c:
            stored = await indexer.store(
                c, row["id"], self.site_ids[site.name], page, self.s.near_dup_bits, self.s.near_dup_jaccard
            )
            if stored.outcome in ("indexed", "empty"):  # hub pages with no text still lead somewhere
                await self.enqueue(c, page.links, url, row["depth"], row["id"])
        if stored.outcome == "indexed":
            await self.finish(row, "done", 200)
        elif stored.outcome == "duplicate":
            await self.finish(row, "duplicate", 200, stored.reason, stored.document_id)
        else:
            await self.finish(row, "skipped", 200, stored.reason)
        return stored.outcome


async def report(pool, started: float, stop: asyncio.Event) -> None:
    while not stop.is_set():
        try:
            await asyncio.wait_for(stop.wait(), timeout=30)
        except TimeoutError:
            pass
        rows = await pool.fetch(
            """SELECT s.name, count(d.id) AS docs FROM sites s LEFT JOIN documents d ON d.site_id = s.id
               GROUP BY s.name ORDER BY s.name"""
        )
        total = sum(r["docs"] for r in rows)
        mins = (time.monotonic() - started) / 60
        log.info(
            "%s documents (%.0f/min): %s",
            total,
            total / mins if mins else 0,
            ", ".join(f"{r['name']} {r['docs']}" for r in rows),
        )


async def main(a: argparse.Namespace) -> None:
    s = Settings()
    sites = [x for x in SITES if not a.sites or x.name in a.sites.split(",")]
    if a.max_pages:
        sites = [replace(x, max_pages=a.max_pages) for x in sites]
    pool = await create_pool(s.database_url, max_size=12)
    await migrate(pool)
    async with httpx.AsyncClient(
        headers={"User-Agent": s.user_agent, "Accept": "text/html,application/xhtml+xml"},
        timeout=s.request_timeout,
        follow_redirects=True,
        max_redirects=5,
    ) as http:
        crawler = Crawler(s, pool, http)
        await crawler.setup(sites)
        started = time.monotonic()
        stop = asyncio.Event()
        progress = asyncio.create_task(report(pool, started, stop))
        await asyncio.gather(*(crawler.run_site(x) for x in sites))
        stop.set()
        await progress
        log.info("finished in %.1f min: %s", (time.monotonic() - started) / 60, crawler.counts)
    await pool.close()


if __name__ == "__main__":
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    logging.getLogger("httpx").setLevel(logging.WARNING)
    ap = argparse.ArgumentParser()
    ap.add_argument("--sites", help="comma-separated: python,postgresql,redis,fastapi")
    ap.add_argument("--max-pages", type=int, help="override every site's page cap")
    asyncio.run(main(ap.parse_args()))
