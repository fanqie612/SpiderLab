"""Synchronous crawl orchestration using the existing network and storage components."""

import logging
from typing import Protocol

from core.extraction import InvalidSelector, validate_selectors
from core.fetching import PageFetcher
from core.http import Downloader, FetchError
from core.rate_limit import RateLimiter
from core.safety import UrlSafetyGuard
from interfaces import (
    CrawlEvent, DiscoveredUrl, EventSink, FinishReason, FrontierStore, HtmlExtractor,
    PageCommit, RobotsPolicy, RunReport, RunRepository, StopToken, TaskSnapshot, UrlItem,
    UrlPolicy,
)


_LOGGER = logging.getLogger(__name__)
_SKIP_CODES = frozenset({
    "ROBOTS_DENIED", "SCOPE_OR_IP_BLOCKED", "UNSUPPORTED_CONTENT", "BODY_TOO_LARGE",
    "STOP_REQUESTED",
})


class _RunStorage(RunRepository, Protocol):
    def get_run(self, run_id: int) -> RunReport: ...
    def request_stop(self, run_id: int) -> None: ...


def _notify(emit: EventSink, event: CrawlEvent) -> None:
    try:
        emit(event)
    except Exception:
        _LOGGER.exception("事件接收失败，运行和持久化数据仍由引擎管理")


def _failed_page(error: FetchError) -> PageCommit:
    status = "SKIPPED" if error.code in _SKIP_CODES else "FAILED"
    return PageCommit(status, error.http_status, None, error_code=error.code, warnings=(str(error),))


def _handle_page(
    item: UrlItem, snapshot: TaskSnapshot, fetcher: PageFetcher, frontier: FrontierStore,
    extractor: HtmlExtractor, urls: UrlPolicy, stop: StopToken,
) -> PageCommit:
    def before_request() -> None:
        if stop.is_stop_requested():
            raise FetchError("STOP_REQUESTED", "已停止页面请求")
        try:
            frontier.note_attempt_start(item)
        except ValueError:
            if stop.is_stop_requested():
                raise FetchError("STOP_REQUESTED", "已停止页面请求") from None
            raise

    try:
        response = fetcher.fetch(item.normalized_url, before_request=before_request)
        if stop.is_stop_requested():
            raise FetchError("STOP_REQUESTED", "停止时结束了当前页面")
        extracted = extractor.extract(response, response.requested_url, snapshot.rules)
    except FetchError as exc:
        return _failed_page(exc)

    if stop.is_stop_requested():
        return _failed_page(FetchError("STOP_REQUESTED", "停止时结束了当前页面"))
    children = ()
    if item.depth < snapshot.max_depth:
        children = tuple(
            DiscoveredUrl(url, url, item.depth + 1, item.id)
            for url in extracted.html_links if urls.within_scope(url, snapshot.seed_url)
        )
    return PageCommit(
        "FETCHED", response.status_code, response.headers.get("Content-Type"),
        final_url=response.requested_url, normalized_final_url=response.requested_url,
        records=extracted.records, pdf_links=extracted.pdf_links, children=children,
        warnings=extracted.parse_warnings,
    )


class CrawlerEngine:
    def execute(
        self, run_id: int, snapshot: TaskSnapshot,
        frontier: FrontierStore, storage: _RunStorage, robots: RobotsPolicy,
        limiter: RateLimiter, downloader: Downloader, extractor: HtmlExtractor,
        urls: UrlPolicy, safety: UrlSafetyGuard, emit: EventSink, stop: StopToken,
    ) -> RunReport:
        if stop.is_stop_requested():
            storage.request_stop(run_id)
        if not storage.transition(run_id, "PENDING", "RUNNING"):
            report = storage.get_run(run_id)
            if report.finish_reason is not None:
                self._finish_event(report, emit)
            return report

        _notify(emit, CrawlEvent("RUN_STATUS", run_id, "运行已开始", extra={"status": "RUNNING"}))
        try:
            validate_selectors(snapshot.rules)
            fetcher = PageFetcher(
                snapshot, safety, stop, robots=robots, limiter=limiter, downloader=downloader, urls=urls,
            )
            reason = self._crawl(run_id, snapshot, frontier, storage, fetcher, extractor, urls, emit, stop)
            if reason is None or stop.is_stop_requested() or not storage.transition(
                run_id, "RUNNING", "COMPLETED", reason,
            ):
                storage.request_stop(run_id)
                if storage.get_run(run_id).status == "STOPPING":
                    _notify(emit, CrawlEvent("RUN_STATUS", run_id, "正在停止", extra={"status": "STOPPING"}))
                    storage.transition(run_id, "STOPPING", "STOPPED", "USER_STOP")
        except Exception as exc:
            detail = str(exc) if isinstance(exc, InvalidSelector) else getattr(
                exc, "sqlite_errorname", type(exc).__name__,
            )
            message = f"运行无法继续（{detail}）"
            if not storage.transition(run_id, "RUNNING", "FAILED", "FATAL_ERROR", message):
                storage.transition(run_id, "STOPPING", "FAILED", "FATAL_ERROR", message)
        report = storage.get_run(run_id)
        self._finish_event(report, emit)
        return report

    @staticmethod
    def _crawl(
        run_id: int, snapshot: TaskSnapshot, frontier: FrontierStore, storage: _RunStorage,
        fetcher: PageFetcher, extractor: HtmlExtractor, urls: UrlPolicy, emit: EventSink, stop: StopToken,
    ) -> FinishReason | None:
        stats = storage.stats(run_id)
        while not stop.is_stop_requested():
            if stats.attempted >= snapshot.max_pages:
                return "MAX_PAGES"
            item = frontier.claim_next(run_id, snapshot.strategy)
            if item is None:
                return "QUEUE_EMPTY"

            _notify(emit, CrawlEvent("URL_STARTED", run_id, url=item.normalized_url, extra={"url_id": item.id}))
            outcome = _handle_page(item, snapshot, fetcher, frontier, extractor, urls, stop)
            added = storage.commit_page(run_id, item, outcome, snapshot.strategy)
            stats = storage.stats(run_id)
            _notify(emit, CrawlEvent(
                "URL_FINISHED", run_id, url=item.normalized_url, stats=stats,
                event_code=outcome.error_code or "PAGE_FETCHED",
                extra={"url_id": item.id, "status": outcome.status, "new_urls": added},
            ))
            for warning in outcome.warnings:
                _notify(emit, CrawlEvent(
                    "LOG", run_id, warning, item.normalized_url,
                    event_code=outcome.error_code or "METADATA_MISSING",
                ))
            _notify(emit, CrawlEvent("STATS_UPDATED", run_id, stats=stats))
            if outcome.error_code == "STOP_REQUESTED":
                break
        return None

    @staticmethod
    def _finish_event(report: RunReport, emit: EventSink) -> None:
        _notify(emit, CrawlEvent(
            "RUN_FINISHED", report.run_id, report.error_message or "",
            stats=report.stats, event_code=report.finish_reason, extra={"status": report.status},
        ))
