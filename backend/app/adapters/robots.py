"""robots.txt for catalog fetches.

A missing or unreadable file allows the fetch. Crawl-delay is taken from the
matching user-agent group (the longest token contained in our agent, else
`*`). Requests to one host stay at least `MIN_REQUEST_GAP_SEC` apart, and a
published crawl-delay can only make that gap longer.
"""

import asyncio
import re
import time
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx

USER_AGENT = "board-game-tracker/1.0"
MIN_REQUEST_GAP_SEC = 2.0

_last_at: dict[str, float] = {}


class PathDisallowed(Exception):
    """robots.txt disallows this path."""


@dataclass(frozen=True)
class _Rule:
    allow: bool
    pattern: str


@dataclass(frozen=True)
class _Group:
    agents: tuple[str, ...]
    rules: tuple[_Rule, ...]
    crawl_delay: float | None


@dataclass(frozen=True)
class RobotsRules:
    groups: tuple[_Group, ...] = ()

    def _group(self, user_agent: str) -> _Group | None:
        ua = user_agent.lower()
        star = None
        best = None
        best_len = -1
        for group in self.groups:
            for agent in group.agents:
                token = agent.lower().strip()
                if token == "*":
                    star = group
                elif token and token in ua and len(token) > best_len:
                    best = group
                    best_len = len(token)
        return best or star

    def crawl_delay(self, user_agent: str = USER_AGENT) -> float | None:
        group = self._group(user_agent)
        return None if group is None else group.crawl_delay

    def allowed(self, path: str, user_agent: str = USER_AGENT) -> bool:
        group = self._group(user_agent)
        if group is None:
            return True
        path = path or "/"
        if not path.startswith("/"):
            path = "/" + path
        best_len = -1
        decision = True
        for rule in group.rules:
            if _pattern_matches(rule.pattern, path):
                length = len(rule.pattern)
                if length > best_len or (length == best_len and rule.allow):
                    best_len = length
                    decision = rule.allow
        return decision


ALLOW_ALL = RobotsRules()


def _pattern_matches(pattern: str, path: str) -> bool:
    """Prefix match, with `*` and a trailing `$` from the robots spec."""
    if not pattern:
        return False
    anchored = pattern.endswith("$")
    body = pattern[:-1] if anchored else pattern
    expr = "".join(".*" if ch == "*" else re.escape(ch) for ch in body)
    expr = f"^{expr}$" if anchored else f"^{expr}"
    return re.match(expr, path) is not None


def parse_robots(text: str) -> RobotsRules:
    """User-agent groups. An empty Disallow is ignored (it allows everything)."""
    groups: list[_Group] = []
    agents: list[str] = []
    rules: list[_Rule] = []
    delay: float | None = None
    started = False

    def flush() -> None:
        nonlocal agents, rules, delay, started
        if agents:
            groups.append(_Group(tuple(agents), tuple(rules), delay))
        agents, rules, delay, started = [], [], None, False

    for raw in text.splitlines():
        line = raw.split("#", 1)[0].strip()
        if not line or ":" not in line:
            continue
        key, value = line.split(":", 1)
        key, value = key.strip().lower(), value.strip()
        if key == "user-agent":
            if started:
                flush()
            agents.append(value or "*")
            continue
        if key not in ("allow", "disallow", "crawl-delay"):
            continue
        started = True
        if not agents:
            agents.append("*")
        if key == "crawl-delay":
            try:
                delay = float(value)
            except ValueError:
                continue
        elif value:
            rules.append(_Rule(allow=key == "allow", pattern=value))
    flush()
    return RobotsRules(tuple(groups))


def effective_gap(*values: float | None) -> float:
    """The wait between requests: never under the minimum, longer when asked."""
    gap = MIN_REQUEST_GAP_SEC
    for value in values:
        try:
            number = float(value)  # type: ignore[arg-type]
        except (TypeError, ValueError):
            continue
        if number > gap:
            gap = number
    return gap


async def pace(host: str, gap: float) -> None:
    """Wait out the gap since the last request to `host`. The first is immediate."""
    if not host or gap <= 0:
        return
    now = time.monotonic()
    previous = _last_at.get(host)
    if previous is not None:
        wait = previous + gap - now
        if wait > 0:
            await asyncio.sleep(wait)
            now = time.monotonic()
    _last_at[host] = now


def reset_pace() -> None:
    _last_at.clear()


async def load_robots(
    client: httpx.AsyncClient, base_url: str, user_agent: str = USER_AGENT
) -> RobotsRules:
    """Fetch `/robots.txt`. Anything but a real robots file allows the crawl."""
    url = f"{base_url.rstrip('/')}/robots.txt"
    try:
        response = await client.get(url, headers={"User-Agent": user_agent})
    except Exception:
        return ALLOW_ALL
    if response.status_code != 200:
        return ALLOW_ALL
    text = response.text.lstrip()
    if text[:1] == "<" or text.lower().startswith("<!doctype"):
        return ALLOW_ALL
    return parse_robots(response.text)


async def before_request(url: str, rules: RobotsRules, gap: float) -> None:
    """Raise when `url` is disallowed, otherwise honour the per-host gap."""
    path = urlsplit(url).path or "/"
    if not rules.allowed(path):
        raise PathDisallowed(path)
    await pace(urlsplit(url).hostname or "", gap)
