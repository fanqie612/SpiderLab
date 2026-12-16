"""RFC 9309 rule matching and per-origin cache."""

from dataclasses import dataclass, field
import math
import re
from time import monotonic
from urllib.parse import urlsplit

from core.http import Downloader, FetchError, follow_redirects
from core.rate_limit import RateLimiter, retry_after_seconds
from core.urls import UrlPolicy, normalize_octets, url_origin
from interfaces import FetchResult, RobotsDecision, StopToken


_CACHE_SECONDS = 24 * 60 * 60
_MAX_ROBOTS_BYTES = 512 * 1024
_PATH_CHARS = "/?:@!&'()+,;=[]"
_PRODUCT = re.compile(r"[A-Za-z_-]+")
_DELAY = re.compile(r"[0-9]+(?:\.[0-9]+)?")
_ESCAPED_OCTET = re.compile(r"%([0-9A-F]{2})")


def _comparison_path(value: str) -> str:
    # Use a single comparison character for each encoded octet. Wildcards must
    # neither split an escape nor confuse an encoded delimiter with a raw one.
    return _ESCAPED_OCTET.sub(
        lambda match: chr(256 + int(match[1], 16)), normalize_octets(value, _PATH_CHARS),
    )


@dataclass(frozen=True, slots=True)
class _Rule:
    pattern: str
    parts: tuple[str, ...]
    anchored: bool
    allow: bool
    length: int

    @classmethod
    def parse(cls, value: str, allow: bool) -> "_Rule":
        parts = tuple(_comparison_path(part) for part in value.removesuffix("$").split("*"))
        return cls(value, parts, value.endswith("$"), allow, sum(map(len, parts)))

    def matches(self, target: str) -> bool:
        first, *rest = self.parts
        if not target.startswith(first):
            return False
        if not rest:
            return not self.anchored or target == first
        end = len(target)
        if self.anchored:
            last = rest.pop()
            if not target.endswith(last):
                return False
            end -= len(last)
        offset = len(first)
        for part in rest:
            if part:
                offset = target.find(part, offset, end)
                if offset < 0:
                    return False
                offset += len(part)
        return offset <= end


@dataclass(slots=True)
class _Group:
    agents: set[str] = field(default_factory=set)
    rules: list[_Rule] = field(default_factory=list)
    delay_ms: int = 0
    saw_rule: bool = False


def _parse(text: str) -> list[_Group]:
    groups: list[_Group] = []
    group = _Group()
    for line in text.splitlines():
        name, separator, value = line.partition("#")[0].partition(":")
        if not separator:
            continue
        name, value = name.strip().lower(), value.strip()
        if name == "user-agent" and value:
            # A named agent starts a group even when its spelling cannot match a product token.
            if group.saw_rule:
                groups.append(group)
                group = _Group()
            if value == "*" or _PRODUCT.fullmatch(value):
                group.agents.add(value.lower())
        elif group.agents and name in ("allow", "disallow"):
            group.saw_rule = True
            if value.startswith(("/", "*")) and not any(char.isspace() for char in value):
                group.rules.append(_Rule.parse(value, name == "allow"))
        elif group.agents and name == "crawl-delay" and _DELAY.fullmatch(value):
            milliseconds = float(value) * 1000
            if math.isfinite(milliseconds):
                group.delay_ms = max(group.delay_ms, math.ceil(milliseconds))
    if group.agents:
        groups.append(group)
    return groups


@dataclass(slots=True)
class _CachedRules:
    expires_at: float
    groups: list[_Group]

    def check(self, url: str, user_agent: str) -> RobotsDecision:
        product = next(iter(user_agent.split(maxsplit=1)), "").partition("/")[0].lower()
        groups = [group for group in self.groups if product in group.agents]
        matched_agent = product if groups else "*"
        if not groups:
            groups = [group for group in self.groups if "*" in group.agents]
        delay = max((group.delay_ms for group in groups), default=0) or None
        parsed = urlsplit(url)
        if parsed.path == "/robots.txt":
            return RobotsDecision(True, "robots.txt", delay)
        path = parsed.path + ("?" + parsed.query if parsed.query else "")
        target = _comparison_path(path)
        match = max(
            (rule for group in groups for rule in group.rules if rule.matches(target)),
            key=lambda rule: (rule.length, rule.allow),
            default=None,
        )
        if match is not None and not match.allow:
            return RobotsDecision(False, f"robots.txt 命中 User-agent: {matched_agent} 的 Disallow: {match.pattern}", delay)
        return RobotsDecision(True, "robots.txt 允许访问", delay)


class RobotsPolicy:
    def __init__(
        self, downloader: Downloader, limiter: RateLimiter, stop: StopToken,
        request_interval_ms: int, timeout_ms: int,
    ) -> None:
        self._downloader = downloader
        self._limiter = limiter
        self._stop = stop
        self._interval = request_interval_ms
        self._timeout = timeout_ms
        self._urls = UrlPolicy()
        self._cache: dict[str, _CachedRules] = {}

    def _read(self, url: str, user_agent: str) -> FetchResult:
        origin = url_origin(url)
        previous = self._cache.get(origin)
        decision = previous.check(url, user_agent) if previous is not None else None
        delay = max(self._interval, (decision.crawl_delay_ms or 0) if decision else 0)

        def wait() -> None:
            if not self._limiter.wait(origin, delay, self._stop):
                raise FetchError("STOP_REQUESTED", "已停止等待 robots.txt 请求")

        response = self._downloader.request(
            url, self._timeout, _MAX_ROBOTS_BYTES, robots=True, before_send=wait,
        )
        if response.status_code in (429, 503):
            self._limiter.defer(origin, retry_after_seconds(response.headers.get("Retry-After", "")))
        return response

    def check(self, url: str, user_agent: str) -> RobotsDecision:
        normalized = self._urls.normalize(url)
        origin = url_origin(normalized)
        cached = self._cache.get(origin)
        if cached is None or cached.expires_at <= monotonic():
            try:
                # Robots redirects keep their own origin rules and never recurse into robots checks.
                response = follow_redirects(
                    origin + "/robots.txt", lambda target: self._read(target, user_agent), self._urls,
                )
                if 200 <= response.status_code < 300:
                    groups = _parse(response.body.decode("utf-8-sig"))
                elif 400 <= response.status_code < 500 and response.status_code not in (401, 403, 429):
                    groups = []
                else:
                    return RobotsDecision(False, f"robots.txt 返回 HTTP {response.status_code}，已拒绝访问")
            except (FetchError, UnicodeError) as exc:
                return RobotsDecision(False, f"无法读取 robots.txt，已拒绝访问（{exc}）")
            cached = _CachedRules(monotonic() + _CACHE_SECONDS, groups)
            self._cache[origin] = cached
        return cached.check(normalized, user_agent)
