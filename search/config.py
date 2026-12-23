import os
import re
from dataclasses import dataclass, field
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _env(name: str, default: str) -> str:
    return os.environ.get(name, default)


@dataclass(frozen=True)
class Site:
    """One documentation site: where to start, what's in scope, and where the content is."""

    name: str
    host: str
    start_url: str
    prefixes: tuple[str, ...]  # only paths starting with one of these are crawled
    content: tuple[str, ...]  # CSS selectors for the main content, tried in order
    remove: tuple[str, ...] = ()  # selectors stripped from the content (navigation, ¶ links)
    exclude: re.Pattern | None = None  # paths to skip even inside the prefixes
    title_strip: re.Pattern | None = None  # site decoration removed from <title> fallbacks
    max_pages: int = 1500


# Scopes chosen from each site's robots.txt (checked 2026-12-23) and layout:
#   docs.python.org disallows old versions and /dev: crawl /3/ only.
#   www.postgresql.org disallows /docs/devel/: crawl /docs/current/ only.
#   redis.io allows /docs/latest/ (Content-Signal search=yes). Pages can be several MB, so fewer of them.
#   fastapi.tiangolo.com has no rules; English pages only (translations live under /<lang>/).
SITES = (
    Site(
        "python",
        "docs.python.org",
        "https://docs.python.org/3/",
        ("/3/",),
        ('div[role="main"]',),
        remove=("a.headerlink",),
        exclude=re.compile(r"^/3/(_sources|_static|_images|archives|download)/|genindex"),
        title_strip=re.compile(r"\s+—\s+Python [\d.]+ documentation$"),
    ),
    Site(
        "postgresql",
        "www.postgresql.org",
        "https://www.postgresql.org/docs/current/index.html",
        ("/docs/current/",),
        ("#docContent",),
        remove=(".navheader", ".navfooter", "a.id_link"),
        exclude=re.compile(r"/bookindex\.html$"),  # keyword index: matches everything, answers nothing
        title_strip=re.compile(r"^PostgreSQL: Documentation: \d+: "),
    ),
    Site(
        "redis",
        "redis.io",
        "https://redis.io/docs/latest/",
        ("/docs/latest/",),
        ("section.prose", "main"),  # the docs home page has no section.prose
        title_strip=re.compile(r"\s+\|\s+Docs$"),
        max_pages=800,
    ),
    Site(
        "fastapi",
        "fastapi.tiangolo.com",
        "https://fastapi.tiangolo.com/",
        ("/",),
        ("article",),
        remove=("a.headerlink",),
        exclude=re.compile(r"^/(de|es|fr|hi|ja|ko|pt|ru|tr|uk|zh|zh-hant)/"),  # the site's language switcher
        title_strip=re.compile(r"\s+-\s+FastAPI$"),
        max_pages=800,
    ),
)
SITE_BY_HOST = {s.host: s for s in SITES}


@dataclass(frozen=True)
class Settings:
    database_url: str = field(
        default_factory=lambda: _env("DATABASE_URL", "postgresql://search:search@localhost:5438/search")
    )
    # Generic by default. Add a contact URL here if you run large crawls, e.g. "...; +https://example.com/bot".
    user_agent: str = field(
        default_factory=lambda: _env(
            "CRAWLER_USER_AGENT", "DevDocsSearchBot/0.1 (educational crawler; respects robots.txt)"
        )
    )
    bot_token: str = "devdocssearchbot"  # the name robots.txt groups are matched against
    min_delay_seconds: float = 1.0  # per host, raised by Crawl-delay
    request_timeout: float = 20.0
    max_bytes: int = 10_000_000  # larger responses are abandoned
    max_text_chars: int = 200_000  # text indexed per page
    max_attempts: int = 3
    retry_base_seconds: float = 5.0
    lease_seconds: float = 120.0
    robots_ttl_seconds: float = 86_400.0
    near_dup_bits: int = 3  # SimHash Hamming distance that makes a near-duplicate candidate
    near_dup_jaccard: float = 0.9  # shingle overlap that confirms it
    title_weight: float = 3.0
    k1: float = 1.2
    b: float = 0.75
