"""The crawler against a fake web server (httpx.MockTransport): no real sites are contacted."""

import re
import time
from dataclasses import replace

import httpx

from search import crawl
from search.config import Site
from tests.conftest import settings

SITE = Site(
    "python",
    "docs.python.org",
    "https://docs.python.org/3/",
    ("/3/",),
    ('div[role="main"]',),
    remove=("a.headerlink",),
    exclude=re.compile("genindex"),
    max_pages=50,
)


def page(title: str, body: str, links: list[str] = (), canonical: str | None = None) -> str:
    a = "".join(f'<a href="{u}">{u}</a> ' for u in links)
    c = f'<link rel="canonical" href="{canonical}">' if canonical else ""
    return (
        f"<html><head><title>{title}</title>{c}</head><body><nav>menu</nav>"
        f'<div role="main"><h1>{title}</h1><p>{body}</p>{a}</div></body></html>'
    )


ROBOTS = "User-agent: *\nDisallow: /3/private/\n"


class FakeWeb:
    def __init__(self, routes: dict):
        self.routes = routes
        self.requests: list[tuple[float, str]] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        self.requests.append((time.monotonic(), url))
        handler = self.routes.get(url)
        if handler is None:
            return httpx.Response(404, text="not found")
        if callable(handler):
            return handler(request)
        if isinstance(handler, httpx.Response):
            return handler
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, text=handler)


async def run(pool, routes: dict, **over):
    web = FakeWeb({"https://docs.python.org/robots.txt": httpx.Response(200, text=ROBOTS), **routes})
    max_pages = over.pop("max_pages", None)
    s = settings(**over)
    async with httpx.AsyncClient(transport=httpx.MockTransport(web), follow_redirects=True) as http:
        c = crawl.Crawler(s, pool, http)
        site = replace(SITE, max_pages=max_pages) if max_pages else SITE
        await c.setup([site])
        await c.run_site(site)
    rows = await pool.fetch("SELECT id, url, state, http_status, reason, found_on FROM urls ORDER BY id")
    return web, {r["url"]: r for r in rows}


async def test_follows_links_obeys_robots_and_records_dead_links(pool):
    routes = {
        "https://docs.python.org/3/": page(
            "Python docs",
            "Welcome to the asyncio and json docs",
            [
                "library/json.html",
                "private/secret.html",
                "missing.html",
                "https://example.com/elsewhere",
                "genindex-A.html",
                "#top",
            ],
        ),
        "https://docs.python.org/3/library/json.html": page("json", "JSON encoder and decoder dumps loads"),
    }
    web, urls = await run(pool, routes)
    assert urls["https://docs.python.org/3/"]["state"] == "done"
    assert urls["https://docs.python.org/3/library/json.html"]["state"] == "done"
    assert urls["https://docs.python.org/3/private/secret.html"]["state"] == "skipped"
    assert urls["https://docs.python.org/3/private/secret.html"]["reason"] == "disallowed by robots.txt"
    dead = urls["https://docs.python.org/3/missing.html"]
    assert (dead["state"], dead["http_status"]) == ("failed", 404)
    assert dead["found_on"] == urls["https://docs.python.org/3/"]["id"]  # we know which page links to it
    assert "https://example.com/elsewhere" not in urls and not any("genindex" in u for u in urls)
    fetched = [u for _, u in web.requests]
    assert "https://docs.python.org/3/private/secret.html" not in fetched  # never requested


async def test_politeness_delay_between_requests_to_one_host(pool):
    links = [f"p{i}.html" for i in range(4)]
    routes = {"https://docs.python.org/3/": page("Home", "start page text", links)}
    routes |= {f"https://docs.python.org/3/p{i}.html": page(f"P{i}", f"page number {i} text") for i in range(4)}
    web, _ = await run(pool, routes, min_delay_seconds=0.2)
    times = [t for t, u in web.requests if not u.endswith("robots.txt")]
    gaps = [b - a for a, b in zip(times, times[1:], strict=False)]
    assert len(times) == 5 and min(gaps) >= 0.19


async def test_retry_after_then_success(pool):
    calls = {"n": 0}

    def flaky(_req):
        calls["n"] += 1
        if calls["n"] == 1:
            return httpx.Response(503, headers={"retry-after": "0.3"})
        return httpx.Response(200, headers={"content-type": "text/html"}, text=page("Home", "finally up"))

    web, urls = await run(pool, {"https://docs.python.org/3/": flaky})
    assert urls["https://docs.python.org/3/"]["state"] == "done"
    times = [t for t, u in web.requests if u.endswith("/3/")]
    assert times[1] - times[0] >= 0.29  # waited as asked


async def test_gives_up_after_max_attempts(pool):
    _, urls = await run(pool, {"https://docs.python.org/3/": httpx.Response(500)}, max_attempts=2)
    row = urls["https://docs.python.org/3/"]
    assert row["state"] == "failed" and "gave up after 2 attempts" in row["reason"]


async def test_canonical_redirect_type_and_size(pool):
    routes = {
        "https://docs.python.org/3/": page("Home", "links", ["a.html", "b.html", "c.html", "d.html"]),
        "https://docs.python.org/3/a.html": page("A", "alias page", canonical="https://docs.python.org/3/real.html"),
        "https://docs.python.org/3/real.html": page("Real", "the real page text"),
        "https://docs.python.org/3/b.html": httpx.Response(
            301, headers={"location": "https://docs.python.org/3/moved.html"}
        ),
        "https://docs.python.org/3/moved.html": page("Moved", "moved page text"),
        "https://docs.python.org/3/c.html": httpx.Response(
            200, headers={"content-type": "application/pdf"}, content=b"%PDF"
        ),
        "https://docs.python.org/3/d.html": page("Big", "x " * 5000),
    }
    _, urls = await run(pool, routes, max_bytes=5000)
    assert urls["https://docs.python.org/3/a.html"]["state"] == "duplicate"
    assert urls["https://docs.python.org/3/real.html"]["state"] == "done"
    assert urls["https://docs.python.org/3/b.html"]["reason"] == "redirects to https://docs.python.org/3/moved.html"
    assert urls["https://docs.python.org/3/moved.html"]["state"] == "done"
    assert urls["https://docs.python.org/3/c.html"]["reason"].startswith("not HTML")
    assert urls["https://docs.python.org/3/d.html"]["reason"] == "larger than 5000 bytes"


async def test_page_cap(pool):
    routes = {"https://docs.python.org/3/": page("Home", "home text", [f"p{i}.html" for i in range(10)])}
    routes |= {f"https://docs.python.org/3/p{i}.html": page(f"P{i}", f"distinct text {i} " * 3) for i in range(10)}
    _, urls = await run(pool, routes, max_pages=4)
    assert await pool.fetchval("SELECT count(*) FROM documents") == 4


async def test_unreachable_robots_means_crawl_nothing(pool):
    web, urls = await run(
        pool,
        {"https://docs.python.org/robots.txt": httpx.Response(503), "https://docs.python.org/3/": page("Home", "text")},
    )
    assert urls["https://docs.python.org/3/"]["state"] == "skipped"
    assert all(u.endswith("robots.txt") for _, u in web.requests)


async def test_scope_change_removes_stored_pages(pool, monkeypatch):
    routes = {
        "https://docs.python.org/3/": page("Home", "home page text", ["old.html"]),
        "https://docs.python.org/3/old.html": page("Old", "old page text"),
    }
    await run(pool, routes)
    assert await pool.fetchval("SELECT count(*) FROM documents") == 2
    real = crawl.in_scope
    monkeypatch.setattr(crawl, "in_scope", lambda u: None if u.endswith("old.html") else real(u))
    _, urls = await run(pool, routes)
    assert urls["https://docs.python.org/3/old.html"]["reason"] == "out of scope"
    assert await pool.fetchval("SELECT count(*) FROM documents") == 1
