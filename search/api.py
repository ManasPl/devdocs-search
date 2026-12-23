"""Search API and page.

uvicorn search.api:app --port 8003     # page on http://localhost:8003
"""

from contextlib import asynccontextmanager
from dataclasses import asdict
from pathlib import Path

from fastapi import FastAPI, HTTPException, Query, Request
from fastapi.responses import FileResponse

from search import engine
from search.config import Settings
from search.db import create_pool, migrate

PAGE = Path(__file__).parent / "static" / "index.html"


def create_app(settings: Settings | None = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.pool = await create_pool(settings.database_url)
        await migrate(app.state.pool)
        yield
        await app.state.pool.close()

    app = FastAPI(title="DevDocs Search", lifespan=lifespan)

    @app.get("/", include_in_schema=False)
    async def page():
        return FileResponse(PAGE)

    @app.get("/api/search")
    async def search(
        request: Request,
        q: str = Query(..., min_length=1, max_length=200),
        site: str | None = None,
        limit: int = Query(10, ge=1, le=50),
    ):
        async with request.app.state.pool.acquire() as conn:
            site_id = None
            if site:
                site_id = await conn.fetchval("SELECT id FROM sites WHERE name = $1", site)
                if site_id is None:
                    raise HTTPException(404, f"unknown site {site!r}")
            hits, ms = await engine.search(conn, settings, q, limit, site_id)
        return {"query": q, "took_ms": round(ms, 1), "results": [asdict(h) for h in hits]}

    @app.get("/api/stats")
    async def stats(request: Request):
        p = request.app.state.pool
        sites = await p.fetch(
            """SELECT s.name, s.host,
                      count(*) FILTER (WHERE u.state = 'done') AS indexed,
                      count(*) FILTER (WHERE u.state = 'duplicate') AS duplicates,
                      count(*) FILTER (WHERE u.state = 'failed') AS failed,
                      count(*) FILTER (WHERE u.state = 'skipped') AS skipped,
                      count(*) FILTER (WHERE u.state IN ('queued', 'fetching')) AS waiting
               FROM sites s LEFT JOIN urls u ON u.site_id = s.id GROUP BY s.id ORDER BY s.name"""
        )
        index = await p.fetchrow(
            """SELECT (SELECT count(*) FROM documents) AS documents, (SELECT count(*) FROM terms) AS terms,
                      (SELECT count(*) FROM postings) AS postings"""
        )
        return {"sites": [dict(r) for r in sites], **dict(index)}

    @app.get("/api/dead-links")
    async def dead_links(request: Request, limit: int = Query(50, ge=1, le=500)):
        """Links that returned 404/410, with the page that linked to them."""
        rows = await request.app.state.pool.fetch(
            """SELECT u.url, u.http_status, f.url AS found_on FROM urls u LEFT JOIN urls f ON f.id = u.found_on
               WHERE u.state = 'failed' AND u.http_status IN (404, 410) ORDER BY u.id LIMIT $1""",
            limit,
        )
        return [dict(r) for r in rows]

    @app.get("/health")
    async def health(request: Request):
        await request.app.state.pool.fetchval("SELECT 1")
        return {"ok": True}

    return app


app = create_app()
