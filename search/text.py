"""Turning HTML into indexable text: extraction, tokens, fingerprints (KNOWLEDGE.md 5-7)."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from bs4 import BeautifulSoup

from search.config import Site

TOKEN = re.compile(r"[a-z0-9]+")
# Very common English words: present in nearly every page, so they only bloat the index.
STOPWORDS = frozenset(
    "a an and are as at be but by can do for from has have how if in into is it its no not of on or so "
    "such than that the their then there these they this to was we were what when where which while who "
    "will with you your".split()
)


def tokenize(text: str) -> list[str]:
    """Lowercase, split on anything that isn't a letter or digit, drop stopwords. No stemming:
    code identifiers must match exactly (section 7)."""
    return [t for t in TOKEN.findall(text.lower()) if t not in STOPWORDS and len(t) <= 60]


@dataclass
class Page:
    title: str
    text: str
    links: list[str]
    canonical: str | None


def extract(html: str, site: Site, max_chars: int) -> Page:
    soup = BeautifulSoup(html, "lxml")
    canonical = None
    link = soup.find("link", rel="canonical")
    if link and link.get("href"):
        canonical = link["href"]
    links = [a["href"] for a in soup.find_all("a", href=True)]
    main = next((m for sel in site.content if (m := soup.select_one(sel)) is not None), None)
    title, text = "", ""
    if main is not None:
        for sel in site.remove:
            for el in main.select(sel):
                el.decompose()
        heading = main.find(["h1", "h2"])  # PostgreSQL's page headings are h2
        title = heading.get_text(" ", strip=True) if heading else ""
        text = main.get_text(" ", strip=True)
    if not title and soup.title and soup.title.string:
        title = soup.title.string.strip()
        if site.title_strip:
            title = site.title_strip.sub("", title)
    title = re.sub(r"[\s#¶]+$", "", re.sub(r"\s+", " ", title.replace("¶", " "))).strip()
    text = re.sub(r"\s+", " ", text)[:max_chars]
    return Page(title=title, text=text, links=links, canonical=canonical)


def content_hash(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()


def shingles(tokens: list[str], size: int = 3) -> set[str]:
    if len(tokens) < size:
        return {" ".join(tokens)} if tokens else set()
    return {" ".join(tokens[i : i + size]) for i in range(len(tokens) - size + 1)}


def simhash(tokens: list[str]) -> int:
    """64-bit SimHash over the set of word 3-shingles: similar texts get fingerprints that
    differ in few bits. Each distinct shingle counts once; weighting by repeat count let
    boilerplate repeated on two different pages make them look alike (KNOWLEDGE.md 11)."""
    v = [0] * 64
    for sh in shingles(tokens):
        h = int.from_bytes(hashlib.blake2b(sh.encode(), digest_size=8).digest(), "big")
        for bit in range(64):
            v[bit] += 1 if (h >> bit) & 1 else -1
    return sum(1 << bit for bit in range(64) if v[bit] > 0)


def jaccard(a: set[str], b: set[str]) -> float:
    return len(a & b) / len(a | b) if a or b else 1.0


def hamming(a: int, b: int) -> int:
    return (a ^ b).bit_count()


def blocks(fp: int) -> list[int]:
    """Four 16-bit blocks. Fingerprints within 3 bits share at least one block (pigeonhole)."""
    return [(fp >> (16 * i)) & 0xFFFF for i in range(4)]


def to_signed(fp: int) -> int:
    """Postgres BIGINT is signed; store the 64 bits as a signed number."""
    return fp - (1 << 64) if fp >= 1 << 63 else fp


def to_unsigned(v: int) -> int:
    return v + (1 << 64) if v < 0 else v
