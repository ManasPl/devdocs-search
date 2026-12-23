from pathlib import Path
from urllib.robotparser import RobotFileParser

import pytest

from search.robots import Robots

FIX = Path(__file__).parent / "fixtures"
BOT = "devdocssearchbot"


def real(name: str) -> Robots:
    return Robots.parse((FIX / f"robots-{name}.txt").read_text())


@pytest.mark.parametrize(
    ("site", "url", "ok"),
    [
        ("python", "https://docs.python.org/3/library/asyncio.html", True),
        ("python", "https://docs.python.org/3.8/library/asyncio.html", False),
        ("python", "https://docs.python.org/3.12/library/asyncio.html", True),  # /3.1/ isn't a prefix of /3.12/
        ("python", "https://docs.python.org/dev/library/asyncio.html", False),
        ("postgresql", "https://www.postgresql.org/docs/current/sql-select.html", True),
        ("postgresql", "https://www.postgresql.org/docs/devel/sql-select.html", False),
        ("redis", "https://redis.io/docs/latest/develop/data-types/streams/", True),
        ("redis", "https://redis.io/docs/staging/foo/", False),
        ("redis", "https://redis.io/docs/latest/?s=streams", False),  # Disallow: */?s=
        ("redis", "https://redis.io/template/x", False),  # Disallow: /template/*
        ("fastapi", "https://fastapi.tiangolo.com/tutorial/", True),  # comments only, no rules
    ],
)
def test_real_robots_files(site, url, ok):
    assert real(site).allowed(url, BOT) is ok


def test_stdlib_parser_misreads_wildcards():
    """Why this project has its own parser: urllib treats '*' as a literal character."""
    std = RobotFileParser()
    std.parse((FIX / "robots-redis.txt").read_text().splitlines())
    assert std.can_fetch(BOT, "https://redis.io/docs/latest/?s=streams") is True  # wrong
    assert real("redis").allowed("https://redis.io/docs/latest/?s=streams", BOT) is False  # right


def test_longest_match_and_allow_wins_ties():
    r = Robots.parse("User-agent: *\nDisallow: /docs/\nAllow: /docs/public/\nDisallow: /x\nAllow: /x\n")
    assert not r.allowed("https://a/docs/secret", BOT)
    assert r.allowed("https://a/docs/public/page", BOT)
    assert r.allowed("https://a/x", BOT)  # same length: Allow wins


def test_dollar_anchor_and_star():
    r = Robots.parse("User-agent: *\nDisallow: /*.pdf$\nDisallow: /private*/data\n")
    assert not r.allowed("https://a/files/report.pdf", BOT)
    assert r.allowed("https://a/files/report.pdf?download=1", BOT)  # $ anchors the end
    assert not r.allowed("https://a/private-area/data", BOT)


def test_specific_group_beats_star_and_groups_merge():
    r = Robots.parse(
        "User-agent: *\nDisallow: /\n\n"
        "User-agent: DevDocsSearchBot\nUser-agent: other\nDisallow: /admin\nCrawl-delay: 2\n\n"
        "User-agent: devdocssearchbot\nDisallow: /tmp\n"
    )
    assert r.allowed("https://a/docs", BOT)  # our group applies, not '*'
    assert not r.allowed("https://a/admin", BOT) and not r.allowed("https://a/tmp", BOT)
    assert r.crawl_delay(BOT) == 2
    assert not r.allowed("https://a/docs", "someotherbot")


def test_empty_disallow_and_robots_txt_itself():
    assert Robots.parse("User-agent: *\nDisallow:\n").allowed("https://a/anything", BOT)
    assert Robots.parse("User-agent: *\nDisallow: /\n").allowed("https://a/robots.txt", BOT)


@pytest.mark.parametrize(("status", "ok"), [(200, True), (404, True), (403, True), (500, False), (None, False)])
def test_status_handling(status, ok):
    assert Robots.from_response(status, "User-agent: *\nAllow: /\n").allowed("https://a/page", BOT) is ok
