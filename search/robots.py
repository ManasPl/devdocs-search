"""robots.txt per RFC 9309 (KNOWLEDGE.md section 2). Python's urllib.robotparser doesn't
support '*' and '$' wildcards, which real sites such as redis.io use."""

from __future__ import annotations

import re
from dataclasses import dataclass, field
from urllib.parse import urlsplit

MAX_BYTES = 500 * 1024  # RFC 9309: parse at least the first 500 KiB


@dataclass
class Rule:
    allow: bool
    pattern: str
    regex: re.Pattern

    @staticmethod
    def make(allow: bool, pattern: str) -> Rule:
        anchored = pattern.endswith("$")
        body = pattern[:-1] if anchored else pattern
        rx = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
        return Rule(allow, pattern, re.compile(rx + ("$" if anchored else "")))


@dataclass
class Group:
    agents: list[str] = field(default_factory=list)
    rules: list[Rule] = field(default_factory=list)
    crawl_delay: float | None = None


class Robots:
    def __init__(self, groups: list[Group], mode: str = "parsed"):
        self.groups = groups
        self.mode = mode  # parsed | allow_all | disallow_all

    @classmethod
    def allow_all(cls) -> Robots:
        return cls([], "allow_all")

    @classmethod
    def disallow_all(cls) -> Robots:
        return cls([], "disallow_all")

    @classmethod
    def from_response(cls, status: int | None, text: str) -> Robots:
        """4xx: no rules, crawl anything. 5xx or no response: assume the site is in trouble
        and crawl nothing until it recovers (RFC 9309 section 2.3.1)."""
        if status is not None and 200 <= status < 300:
            return cls.parse(text)
        if status is not None and 400 <= status < 500:
            return cls.allow_all()
        return cls.disallow_all()

    @classmethod
    def parse(cls, text: str) -> Robots:
        groups: list[Group] = []
        current: Group | None = None
        last_was_agent = False
        for raw in text.encode()[:MAX_BYTES].decode("utf-8", "ignore").splitlines():
            line = raw.split("#", 1)[0].strip()
            if ":" not in line:
                continue
            key, value = (p.strip() for p in line.split(":", 1))
            key = key.lower()
            if key == "user-agent":
                if not last_was_agent:  # a new group starts
                    current = Group()
                    groups.append(current)
                current.agents.append(value.lower())
                last_was_agent = True
                continue
            last_was_agent = False
            if current is None:
                continue  # rules before any user-agent line are ignored
            if key in ("allow", "disallow"):
                if value:  # an empty Disallow means "nothing is disallowed"
                    current.rules.append(Rule.make(key == "allow", value))
            elif key == "crawl-delay":
                try:
                    current.crawl_delay = float(value)
                except ValueError:
                    pass
        return cls(groups)

    def _group_for(self, token: str) -> Group:
        """Groups naming our product token, merged; otherwise the '*' groups, merged."""
        token = token.lower()
        mine = [g for g in self.groups if token in g.agents]
        chosen = mine or [g for g in self.groups if "*" in g.agents]
        merged = Group()
        for g in chosen:
            merged.rules += g.rules
            if g.crawl_delay is not None:
                merged.crawl_delay = max(merged.crawl_delay or 0, g.crawl_delay)
        return merged

    def allowed(self, url: str, token: str) -> bool:
        if self.mode != "parsed":
            return self.mode == "allow_all"
        parts = urlsplit(url)
        path = (parts.path or "/") + (f"?{parts.query}" if parts.query else "")
        if path == "/robots.txt":
            return True
        best: Rule | None = None
        for r in self._group_for(token).rules:
            if r.regex.match(path):
                # Longest pattern wins; on a tie, Allow wins.
                if (
                    best is None
                    or len(r.pattern) > len(best.pattern)
                    or (len(r.pattern) == len(best.pattern) and r.allow and not best.allow)
                ):
                    best = r
        return best is None or best.allow

    def crawl_delay(self, token: str) -> float | None:
        return None if self.mode != "parsed" else self._group_for(token).crawl_delay
