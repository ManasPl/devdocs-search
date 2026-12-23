"""Search quality and speed on the crawled index (KNOWLEDGE.md section 10).

  python -m eval.run            # prints a table and writes docs/eval-results.md

The expected pages in eval/queries.json were written before looking at any results.
Hit@3: share of queries with an expected page in the top 3.
MRR: mean of 1/rank of the first expected page (0 if it isn't in the top 10).
"""

import asyncio
import json
import statistics
from pathlib import Path

from search import engine
from search.config import Settings
from search.db import create_pool

ROOT = Path(__file__).resolve().parent.parent


async def main() -> None:
    s = Settings()
    queries = json.loads((ROOT / "eval" / "queries.json").read_text())
    pool = await create_pool(s.database_url)
    rows, times = [], []
    async with pool.acquire() as c:
        stats = await c.fetchrow(
            "SELECT (SELECT count(*) FROM documents) d, (SELECT count(*) FROM terms) t, "
            "(SELECT count(*) FROM postings) p"
        )
        for q in queries:
            await engine.search(c, s, q["q"])  # warm-up, so timings show steady state
            hits, ms = await engine.search(c, s, q["q"])
            times.append(ms)
            urls = [h.url for h in hits]
            rank = next((i + 1 for i, u in enumerate(urls) if u in q["want"]), None)
            rows.append((q["q"], rank, urls[0] if urls else "-"))
    await pool.close()

    hit3 = sum(1 for _, r, _ in rows if r and r <= 3) / len(rows)
    mrr = sum(1 / r for _, r, _ in rows if r) / len(rows)
    p50 = statistics.median(times)
    p95 = sorted(times)[max(0, round(0.95 * len(times)) - 1)]
    lines = [
        "# Search quality and speed",
        "",
        f"Index: {stats['d']:,} documents, {stats['t']:,} distinct terms, {stats['p']:,} postings.",
        "",
        f"**Hit@3 {hit3:.0%}** · **MRR {mrr:.2f}** · query time p50 {p50:.0f} ms, p95 {p95:.0f} ms "
        f"({len(rows)} queries, local Postgres)",
        "",
        "| Query | Rank of expected page | Top result |",
        "| --- | --- | --- |",
    ]
    lines += [f"| {q} | {r or 'not in top 10'} | {top} |" for q, r, top in rows]
    out = "\n".join(lines) + "\n"
    (ROOT / "docs").mkdir(exist_ok=True)
    (ROOT / "docs" / "eval-results.md").write_text(out)
    print(out)


if __name__ == "__main__":
    asyncio.run(main())
