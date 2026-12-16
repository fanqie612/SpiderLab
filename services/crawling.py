"""Bind each execution to its stored snapshot and one set of worker dependencies."""

from dataclasses import replace

from core.engine import CrawlerEngine
from core.extraction import HtmlExtractor, validate_selectors
from core.fetching import PageFetcher
from core.http import Downloader, FetchError
from core.rate_limit import RateLimiter
from core.robots import RobotsPolicy
from core.safety import UrlSafetyGuard
from core.urls import UrlPolicy
from core.visual_snapshot import MAX_SNAPSHOT_BYTES, Snapshot
from database.connection import Database
from database.frontier import FrontierStore
from database.runs import RunRepository
from database.tasks import ActiveRunError
from interfaces import AccessMode, CrawlEvent, EventSink, ExtractionResult, FetchResult, RunReport, StopToken, TaskSnapshot


class _RunStop:
    def __init__(self, runs: RunRepository, run_id: int, caller: StopToken | None) -> None:
        self._runs = runs
        self._run_id = run_id
        self._caller = caller

    def is_stop_requested(self) -> bool:
        if self._caller is not None and self._caller.is_stop_requested():
            return True
        return self._runs.get_status(self._run_id) not in ("PENDING", "RUNNING")


def _discard_event(event: CrawlEvent) -> None:
    pass


class CrawlService:
    def __init__(self, database: Database, mode: AccessMode = "NORMAL") -> None:
        self._runs = RunRepository(database)
        self._frontier = FrontierStore(database)
        self._safety = UrlSafetyGuard(mode)
        self._limiter = RateLimiter()

    def preview(
        self, snapshot: TaskSnapshot, url: str, stop: StopToken,
    ) -> tuple[str, ExtractionResult]:
        response = self._preview_response(snapshot, url, stop)
        return response.requested_url, HtmlExtractor().extract(response, response.requested_url, snapshot.rules)

    def design_snapshot(self, snapshot: TaskSnapshot, url: str, stop: StopToken) -> Snapshot:
        snapshot = replace(snapshot, max_html_bytes=min(snapshot.max_html_bytes, MAX_SNAPSHOT_BYTES))
        return Snapshot(self._preview_response(snapshot, url, stop))

    def _preview_response(self, snapshot: TaskSnapshot, url: str, stop: StopToken) -> FetchResult:
        if self._runs.task_overview(())[1]:
            raise ActiveRunError("请在活动采集结束后再预览。")
        validate_selectors(snapshot.rules)
        response = PageFetcher(snapshot, self._safety, stop, limiter=self._limiter).fetch(url)
        if stop.is_stop_requested():
            raise FetchError("STOP_REQUESTED", "预览已取消。")
        return response

    def execute(
        self, run_id: int, *, emit: EventSink = _discard_event, stop: StopToken | None = None,
    ) -> RunReport:
        snapshot = self._runs.get_snapshot(run_id)
        token = _RunStop(self._runs, run_id, stop)
        urls = UrlPolicy()
        downloader = Downloader(self._safety, snapshot.user_agent)
        robots = RobotsPolicy(
            downloader, self._limiter, token, snapshot.request_interval_ms, snapshot.timeout_ms,
        )
        return CrawlerEngine().execute(
            run_id, snapshot, self._frontier, self._runs, robots, self._limiter, downloader,
            HtmlExtractor(urls), urls, self._safety, emit, token,
        )
