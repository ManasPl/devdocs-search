import asyncio
import os
from dataclasses import replace

import asyncpg
import pytest

from search.config import Settings
from search.db import create_pool, migrate

ADMIN = os.environ.get("TEST_ADMIN_DATABASE_URL", "postgresql://search:search@localhost:5438/search")
TEST_DB = os.environ.get("TEST_DATABASE_URL", "postgresql://search:search@localhost:5438/search_test")


def pytest_sessionstart(session):
    async def prepare():
        admin = await asyncpg.connect(ADMIN)
        if not await admin.fetchval("SELECT 1 FROM pg_database WHERE datname = 'search_test'"):
            await admin.execute("CREATE DATABASE search_test")
        await admin.close()
        pool = await create_pool(TEST_DB)
        await migrate(pool)
        await pool.close()

    asyncio.run(prepare())


def settings(**over) -> Settings:
    return replace(Settings(database_url=TEST_DB, min_delay_seconds=0.05, retry_base_seconds=0.01), **over)


@pytest.fixture
async def pool():
    p = await create_pool(TEST_DB, max_size=10)
    await p.execute("TRUNCATE postings, terms, simhash_blocks, documents, urls, sites RESTART IDENTITY CASCADE")
    yield p
    await p.close()
