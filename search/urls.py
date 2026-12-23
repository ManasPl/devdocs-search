"""URL normalisation and scope (KNOWLEDGE.md section 4)."""

import posixpath
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit, urlunsplit

from search.config import SITE_BY_HOST, Site

DEFAULT_PORTS = {"http": 80, "https": 443}
SKIP_EXT = (
    ".pdf",
    ".zip",
    ".gz",
    ".tar",
    ".png",
    ".jpg",
    ".jpeg",
    ".gif",
    ".svg",
    ".webp",
    ".ico",
    ".css",
    ".js",
    ".json",
    ".xml",
    ".txt",
    ".epub",
    ".mp4",
    ".woff",
    ".woff2",
)


def normalize(url: str, base: str | None = None) -> str | None:
    """One standard form per page: lowercase scheme and host, no default port, no fragment,
    dot segments resolved, query parameters sorted. None for non-web links."""
    if base:
        url = urljoin(base, url)
    try:
        p = urlsplit(url.strip())
    except ValueError:
        return None
    scheme = p.scheme.lower()
    if scheme not in ("http", "https") or not p.hostname:
        return None
    host = p.hostname.lower().rstrip(".")
    port = f":{p.port}" if p.port and p.port != DEFAULT_PORTS[scheme] else ""
    path = p.path or "/"
    trailing = path.endswith("/")
    path = posixpath.normpath(path)
    if path.startswith("//"):
        path = "/" + path.lstrip("/")
    if trailing and path != "/":
        path += "/"
    query = urlencode(sorted(parse_qsl(p.query, keep_blank_values=True)))
    return urlunsplit((scheme, host + port, path, query, ""))


def site_for(url: str) -> Site | None:
    return SITE_BY_HOST.get(urlsplit(url).hostname or "")


def in_scope(url: str) -> Site | None:
    """The site this URL belongs to, if it's inside that site's crawl scope."""
    site = site_for(url)
    if site is None or not url.startswith("https://"):
        return None
    path = urlsplit(url).path
    if not path.startswith(site.prefixes) or path.lower().endswith(SKIP_EXT):
        return None
    if site.exclude and site.exclude.search(path):
        return None
    return site
