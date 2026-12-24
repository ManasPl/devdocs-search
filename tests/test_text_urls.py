import random

import pytest

from search.config import SITE_BY_HOST
from search.text import blocks, extract, hamming, simhash, to_signed, to_unsigned, tokenize
from search.urls import in_scope, normalize


@pytest.mark.parametrize(
    ("raw", "want"),
    [
        ("HTTPS://Docs.Python.org:443/3/library/#top", "https://docs.python.org/3/library/"),
        ("https://docs.python.org/3/library/./x/../", "https://docs.python.org/3/library/"),
        ("https://a.org/p?b=2&a=1", "https://a.org/p?a=1&b=2"),
        ("https://a.org", "https://a.org/"),
        ("http://a.org:8080/x", "http://a.org:8080/x"),
        ("mailto:someone@example.com", None),
        ("javascript:void(0)", None),
    ],
)
def test_normalize(raw, want):
    assert normalize(raw) == want


def test_relative_links():
    assert (
        normalize("../tutorial/index.html", "https://docs.python.org/3/library/asyncio.html")
        == "https://docs.python.org/3/tutorial/index.html"
    )
    assert normalize("#section", "https://a.org/page") == "https://a.org/page"


@pytest.mark.parametrize(
    ("url", "site"),
    [
        ("https://docs.python.org/3/library/json.html", "python"),
        ("https://docs.python.org/3/_sources/library/json.rst.txt", None),
        ("https://docs.python.org/3/genindex-A.html", None),
        ("https://docs.python.org/2/library/json.html", None),
        ("https://www.postgresql.org/docs/current/sql-select.html", "postgresql"),
        ("https://www.postgresql.org/docs/16/sql-select.html", None),
        ("https://www.postgresql.org/docs/current/bookindex.html", None),
        ("https://redis.io/docs/latest/commands/xadd/", "redis"),
        ("https://fastapi.tiangolo.com/tutorial/body/", "fastapi"),
        ("https://fastapi.tiangolo.com/de/tutorial/body/", None),
        ("https://fastapi.tiangolo.com/hi/tutorial/body/", None),
        ("https://fastapi.tiangolo.com/img/logo.png", None),
        ("http://fastapi.tiangolo.com/tutorial/", None),
        ("https://example.com/", None),
    ],
)
def test_scope(url, site):
    got = in_scope(url)
    assert (got.name if got else None) == site


def test_tokenize_splits_identifiers_and_drops_stopwords():
    assert tokenize("The SKIP_LOCKED option of asyncio.gather() is 2x faster") == [
        "skip",
        "locked",
        "option",
        "asyncio",
        "gather",
        "2x",
        "faster",
    ]


def test_extract_keeps_main_content_only():
    html = """<html><head><title>SELECT - Docs</title>
      <link rel="canonical" href="https://www.postgresql.org/docs/current/sql-select.html"></head>
      <body><nav>Home Download Menu</nav><div id="docContent">
        <div class="navheader">Prev Up Next</div><h1>SELECT</h1><p>FOR UPDATE SKIP LOCKED skips rows.</p>
        <a href="sql-insert.html">INSERT</a><div class="navfooter">Prev Next</div></div></body></html>"""
    page = extract(html, SITE_BY_HOST["www.postgresql.org"], 10_000)
    assert page.title == "SELECT"
    assert page.text == "SELECT FOR UPDATE SKIP LOCKED skips rows. INSERT"
    assert "Prev" not in page.text and "Menu" not in page.text
    assert page.canonical == "https://www.postgresql.org/docs/current/sql-select.html"
    assert page.links == ["sql-insert.html"]


def test_extract_strips_pilcrows():
    html = '<div role="main"><h1>json<a class="headerlink" href="#x">¶</a></h1><p>dumps</p></div>'
    assert extract(html, SITE_BY_HOST["docs.python.org"], 1000).title == "json"


def test_simhash_similar_texts_are_close_and_different_texts_far():
    rng = random.Random(1)
    vocab = [f"w{i}" for i in range(300)]
    words = [rng.choice(vocab) for _ in range(1500)]  # about the size of a short docs page
    edited = words[:700] + ["changed"] + words[701:]  # one word replaced
    other = [rng.choice(vocab) for _ in range(1500)]
    a, b, c = simhash(words), simhash(edited), simhash(other)
    assert hamming(a, b) <= 3
    assert hamming(a, c) > 10


def test_pigeonhole_blocks_and_signed_storage():
    a = 0xFFFF_0000_1234_ABCD
    b = a ^ 0b111  # 3 bits differ, all in the lowest block
    assert sum(x == y for x, y in zip(blocks(a), blocks(b), strict=True)) == 3
    assert to_unsigned(to_signed(a)) == a and to_signed(a) < 0


def test_title_falls_back_to_cleaned_page_title_and_selector_fallbacks():
    pg = "<title>PostgreSQL: Documentation: 19: Legal Notice</title><div id='docContent'><p>Copyright</p></div>"
    assert extract(pg, SITE_BY_HOST["www.postgresql.org"], 1000).title == "Legal Notice"
    pg2 = "<div id='docContent'><h2>1. What Is PostgreSQL? <a class='id_link' href='#x'>#</a></h2></div>"
    assert extract(pg2, SITE_BY_HOST["www.postgresql.org"], 1000).title == "1. What Is PostgreSQL?"
    redis_home = (
        "<title>Welcome | Docs</title><main><h1>Welcome to Redis Docs</h1><a href='/docs/latest/x/'>x</a></main>"
    )
    page = extract(redis_home, SITE_BY_HOST["redis.io"], 1000)
    assert page.title == "Welcome to Redis Docs" and page.text  # found through the 'main' fallback


def test_repeated_boilerplate_does_not_make_different_pages_look_alike():
    """Found in the real crawl: two FastAPI reference pages that share their repeated
    parameter tables but only ~38% of their text came out 1 bit apart when SimHash counted
    repeats. Counting each shingle once keeps them far apart."""
    boiler = "type default description optional value parameter ".split()
    a = boiler * 300 + [f"router{i}" for i in range(400)]
    b = boiler * 300 + [f"app{i}" for i in range(400)]
    assert hamming(simhash(a), simhash(b)) > 3
