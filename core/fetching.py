"""Page request policy for use by the future crawler engine."""

from collections.abc import Callable

from core.http import Downloader, FetchError, follow_redirects
from core.rate_limit import RateLimiter, retry_after_seconds
from core.robots import RobotsPolicy
from core.safety import UrlSafetyGuard
from core.urls import UrlPolicy, url_origin
from interfaces import FetchResult, StopToken, TaskSnapshot


class PageFetcher:
    def __init__(
        self, snapshot: TaskSnapshot, safety: UrlSafetyGuard, stop: StopToken, *,
        robots: RobotsPolicy | None = None, limiter: RateLimiter | None = None,
        downloader: Downloader | None = None, urls: UrlPolicy | None = None,
    ) -> None:
        self._snapshot = snapshot
        self._stop = stop
        self._safety = safety
        self._urls = urls or UrlPolicy()
        self._limiter = limiter or RateLimiter()
        self._downloader = downloader or Downloader(safety, snapshot.user_agent)
        self._robots = robots or RobotsPolicy(
            self._downloader, self._limiter, stop, snapshot.request_interval_ms, snapshot.timeout_ms,
        )

    def _read(self, url: str, before_request: Callable[[], None] | None) -> FetchResult:
        if not self._urls.within_scope(url, self._snapshot.seed_url):
            raise FetchError("SCOPE_OR_IP_BLOCKED", "页面或重定向超出任务主机范围")
        if self._stop.is_stop_requested():
            raise FetchError("STOP_REQUESTED", "已停止页面请求")
        if self._urls.is_pdf_url(url):
            raise FetchError("UNSUPPORTED_CONTENT", "PDF 链接不发起页面请求")

        def wait() -> None:
            decision = self._robots.check(url, self._snapshot.user_agent)
            if self._stop.is_stop_requested():
                raise FetchError("STOP_REQUESTED", "已停止页面请求")
            if not decision.allowed:
                raise FetchError("ROBOTS_DENIED", decision.reason)
            delay = max(self._snapshot.request_interval_ms, decision.crawl_delay_ms or 0)
            if not self._limiter.wait(url_origin(url), delay, self._stop, before_start=before_request):
                raise FetchError("STOP_REQUESTED", "已停止等待页面请求")

        return self._downloader.request(
            url, self._snapshot.timeout_ms, self._snapshot.max_html_bytes,
            before_send=wait, safety=self._safety,
        )

    def fetch(self, url: str, before_request: Callable[[], None] | None = None) -> FetchResult:
        try:
            url = self._urls.normalize(url)
        except ValueError as exc:
            raise FetchError("SCOPE_OR_IP_BLOCKED", "页面地址无效") from exc
        remaining = self._snapshot.max_retries

        def read(target: str) -> FetchResult:
            nonlocal remaining
            while True:
                try:
                    response = self._read(target, before_request)
                except FetchError as exc:
                    error = exc
                else:
                    status = response.status_code
                    if 200 <= status < 300 or response.redirect_location is not None:
                        return response
                    error = FetchError(
                        "RATE_LIMITED" if status == 429 else
                        "HTTP_SERVER_ERROR" if status >= 500 else "HTTP_CLIENT_ERROR",
                        f"页面返回 HTTP {status}", http_status=status, retryable=status in (429, 503),
                    )
                    if error.retryable:
                        retry_after = retry_after_seconds(response.headers.get("Retry-After", ""))
                        if not self._limiter.defer(url_origin(target), retry_after):
                            raise error
                if not error.retryable or not remaining:
                    raise error
                backoff = 2 ** (self._snapshot.max_retries - remaining)
                self._limiter.defer(url_origin(target), backoff)
                remaining -= 1

        return follow_redirects(url, read, self._urls)
