"""SpiderLab core contracts and V1.3-A record types.

Important:
  * Do not import PySide6 in the core modules.
  * Every repository method must use a connection owned by its current thread.
  * Check DESIGN.md before implementing these interfaces.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Generic, Literal, Mapping, Protocol, Sequence, TypeVar

Strategy = Literal["BFS", "DFS"]
AccessMode = Literal["NORMAL", "LOCAL_DEMO"]
RunStatus = Literal[
    "PENDING", "RUNNING", "STOPPING", "STOPPED", "COMPLETED", "FAILED", "INTERRUPTED"
]
FinishReason = Literal[
    "QUEUE_EMPTY", "MAX_PAGES", "USER_STOP", "FATAL_ERROR",
    "STARTUP_INTERRUPTION", "CANCELLED_BEFORE_START"
]
UrlStatus = Literal["QUEUED", "FETCHING", "FETCHED", "FAILED", "SKIPPED"]
TerminalUrlStatus = Literal["FETCHED", "FAILED", "SKIPPED"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR"]
EventType = Literal[
    "RUN_STATUS", "URL_STARTED", "URL_FINISHED", "STATS_UPDATED", "LOG", "RUN_FINISHED"
]

# Application service layer must check all transitions, not just SQL CHECK constraints.
ALLOWED_RUN_TRANSITIONS: Mapping[str, frozenset[str]] = {
    "PENDING": frozenset({"RUNNING", "STOPPED", "FAILED", "INTERRUPTED"}),
    "RUNNING": frozenset({"STOPPING", "COMPLETED", "FAILED", "INTERRUPTED"}),
    "STOPPING": frozenset({"STOPPED", "FAILED", "INTERRUPTED"}),
    "STOPPED": frozenset(),
    "COMPLETED": frozenset(),
    "FAILED": frozenset(),
    "INTERRUPTED": frozenset(),
}


@dataclass(frozen=True, slots=True)
class FieldRule:
    name: str
    selector: str
    attribute: str | None = None


@dataclass(frozen=True, slots=True)
class ExtractionRules:
    title_selector: str | None = None
    author_selector: str | None = None
    summary_selector: str | None = None
    keywords_selector: str | None = None
    published_selector: str | None = None
    fields: tuple[FieldRule, ...] = ()
    record_selector: str | None = None
    page_selector: str | None = None
    link_selector: str | None = None

    @classmethod
    def from_config(cls, config: Mapping[str, Any]) -> "ExtractionRules":
        if not isinstance(config, Mapping):
            raise ValueError("采集规则必须是 JSON 对象")
        options = dict(config)
        definitions = options.pop("fields", ())
        if not isinstance(definitions, (tuple, list)):
            raise ValueError("fields 必须是字段定义列表")
        try:
            return cls(fields=tuple(FieldRule(**item) for item in definitions), **options)
        except TypeError as exc:
            raise ValueError(f"采集规则结构无效（{exc}）") from exc


@dataclass(frozen=True, slots=True)
class TaskDraft:
    """User-edited configuration; intentionally has NO task_id."""
    name: str
    seed_url: str
    strategy: Strategy = "BFS"
    max_depth: int = 3
    max_pages: int = 50
    request_interval_ms: int = 2000
    timeout_ms: int = 10_000
    max_retries: int = 2
    rule_id: int | None = None
    user_agent: str = "SpiderLabBot/1.0 (+course project)"


@dataclass(frozen=True, slots=True)
class TaskRecord:
    id: int
    draft: TaskDraft
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class RuleRecord:
    id: int
    name: str
    rules: ExtractionRules
    created_at: str
    updated_at: str


@dataclass(frozen=True, slots=True)
class TaskSnapshot:
    """Frozen at run creation, persisted as config_json in task_runs."""
    task_id: int
    seed_url: str
    strategy: Strategy
    max_depth: int
    max_pages: int
    request_interval_ms: int
    timeout_ms: int
    max_retries: int
    user_agent: str
    rule_id: int | None
    rules: ExtractionRules
    max_html_bytes: int = 5_000_000


@dataclass(frozen=True, slots=True)
class UrlItem:
    id: int
    run_id: int
    url: str
    normalized_url: str
    depth: int
    discovery_order: int
    parent_url_id: int | None = None
    attempt_count: int = 0


@dataclass(frozen=True, slots=True)
class DiscoveredUrl:
    """Normalized and safety-checked link. Insert order is controlled by FrontierStore."""
    url: str
    normalized_url: str
    depth: int
    parent_url_id: int | None


@dataclass(frozen=True, slots=True)
class RobotsDecision:
    allowed: bool
    reason: str
    crawl_delay_ms: int | None = None


@dataclass(frozen=True, slots=True)
class FetchResult:
    requested_url: str
    status_code: int
    headers: Mapping[str, str]
    body: bytes
    redirect_location: str | None = None
    # A single request, with auto-follow redirects disabled.


@dataclass(frozen=True, slots=True)
class ArticleData:
    source_url: str
    title: str | None = None
    author: str | None = None
    summary: str | None = None
    keywords: tuple[str, ...] = ()
    published_at: str | None = None
    published_raw: str | None = None

    def to_record(self) -> "RecordData":
        return RecordData(self.source_url, "article", {
            "title": self.title, "author": self.author, "summary": self.summary,
            "keywords": list(self.keywords), "published_at": self.published_at,
            "published_raw": self.published_raw,
        })


RecordValue = str | list[str] | None


@dataclass(frozen=True, slots=True)
class RecordData:
    source_url: str
    kind: Literal["article", "custom"]
    fields: Mapping[str, RecordValue]

    def as_article(self) -> ArticleData:
        fields = self.fields
        return ArticleData(
            source_url=self.source_url,
            title=fields.get("title"),
            author=fields.get("author"),
            summary=fields.get("summary"),
            keywords=tuple(fields.get("keywords") or ()),
            published_at=fields.get("published_at"),
            published_raw=fields.get("published_raw"),
        )


@dataclass(frozen=True, slots=True)
class ExtractionResult:
    records: tuple[RecordData, ...]
    html_links: tuple[str, ...]
    pdf_links: tuple[str, ...]
    parse_warnings: tuple[str, ...] = ()
    page_matched: bool = True
    matched_records: int = 0

    @property
    def article(self) -> ArticleData | None:
        return self.records[0].as_article() if self.records and self.records[0].kind == "article" else None


@dataclass(frozen=True, slots=True)
class PageCommit:
    """Single atomic outcome: status + optional content + outgoing links."""
    status: TerminalUrlStatus
    http_status: int | None
    content_type: str | None
    final_url: str | None = None
    normalized_final_url: str | None = None
    error_code: str | None = None
    records: tuple[RecordData, ...] = ()
    pdf_links: tuple[str, ...] = ()
    children: tuple[DiscoveredUrl, ...] = ()
    warnings: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class RunStats:
    discovered: int
    attempted: int
    fetched: int
    failed: int
    skipped: int
    queued: int
    fetching: int
    record_rows: int
    pdf_links: int

    @property
    def article_rows(self) -> int:
        """Compatibility alias used by the V1.2 monitor."""
        return self.record_rows


@dataclass(frozen=True, slots=True)
class RunReport:
    run_id: int
    task_id: int
    status: RunStatus
    stats: RunStats
    finish_reason: FinishReason | None = None
    error_message: str | None = None
    started_at: str | None = None
    ended_at: str | None = None


@dataclass(frozen=True, slots=True)
class CrawlEvent:
    type: EventType
    run_id: int
    message: str = ""
    url: str | None = None
    stats: RunStats | None = None
    event_code: str | None = None
    extra: Mapping[str, Any] = field(default_factory=dict)


T = TypeVar("T")


@dataclass(frozen=True, slots=True)
class Page(Generic[T]):
    items: tuple[T, ...]
    total: int
    limit: int
    offset: int


@dataclass(frozen=True, slots=True)
class ArticleRecord:
    id: int
    run_id: int
    url_id: int
    data: ArticleData


@dataclass(frozen=True, slots=True)
class DataRecord:
    id: int
    run_id: int
    url_id: int
    record_index: int
    data: RecordData


@dataclass(frozen=True, slots=True)
class PdfRecord:
    id: int
    run_id: int
    source_url_id: int
    pdf_url: str


@dataclass(frozen=True, slots=True)
class LogRecord:
    id: int
    run_id: int
    level: LogLevel
    event_code: str
    message: str
    created_at: str
    url_id: int | None = None


class StopToken(Protocol):
    def is_stop_requested(self) -> bool: ...


class EventSink(Protocol):
    def __call__(self, event: CrawlEvent) -> None: ...


class TaskService(Protocol):
    def create_task(self, draft: TaskDraft) -> int: ...
    def get_task(self, task_id: int) -> TaskRecord: ...
    def list_tasks(self, query: str = "", limit: int = 50, offset: int = 0) -> Page[TaskRecord]: ...
    def update_task(self, task_id: int, draft: TaskDraft) -> None:
        """Replace editable configuration, reject edit if task has active run."""
        ...
    def delete_task(self, task_id: int) -> None:
        """Requires GUI confirmation, reject deletion during an active run."""
        ...
    def start_task(self, task_id: int) -> int:
        """Atomically snapshot task+rule, create PENDING run+seed; reject global activity."""
        ...
    def request_stop(self, run_id: int) -> None:
        """PENDING->STOPPED or RUNNING->STOPPING; never terminate QThread forcibly."""
        ...
    def get_run(self, run_id: int) -> RunReport: ...
    def list_runs(self, task_id: int, limit: int = 50, offset: int = 0) -> Page[RunReport]: ...


class ResultService(Protocol):
    def list_records(
        self, run_id: int, keyword: str = "", limit: int = 50, offset: int = 0,
    ) -> Page[DataRecord]: ...

    def export_records_csv(self, run_id: int, target_file: Path, keyword: str = "") -> int: ...

    def list_articles(
        self, run_id: int, keyword: str = "", limit: int = 50, offset: int = 0
    ) -> Page[ArticleRecord]: ...
    def list_pdf_links(self, run_id: int, limit: int = 50, offset: int = 0) -> Page[PdfRecord]: ...
    def list_logs(
        self, run_id: int, level: LogLevel | None = None, limit: int = 100, offset: int = 0
    ) -> Page[LogRecord]: ...
    def export_csv(self, run_id: int, target_file: Path, keyword: str = "") -> int:
        """Export same filtered query; escape formula-like values for spreadsheets."""
        ...


class RuleService(Protocol):
    def create_rule(self, name: str, rules: ExtractionRules) -> int: ...
    def update_rule(self, rule_id: int, name: str, rules: ExtractionRules) -> None: ...
    def list_rules(self, limit: int = 50, offset: int = 0) -> Page[RuleRecord]: ...
    def delete_rule(self, rule_id: int) -> None: ...
    def test_extract_on_html(
        self, html: str, source_url: str, rules: ExtractionRules
    ) -> ExtractionResult:
        """Offline CSS preview; network fetch happens via safeguarded crawler flow."""
        ...


class UrlPolicy(Protocol):
    def normalize(self, raw_url: str, base_url: str | None = None) -> str: ...
    def within_scope(self, url: str, seed_url: str) -> bool: ...
    def is_pdf_url(self, url: str) -> bool: ...


class UrlSafetyGuard(Protocol):
    def validate_public_target(self, url: str) -> None:
        """Apply the configured NORMAL/LOCAL_DEMO mode; reject forbidden destinations centrally."""
        ...


class FrontierStore(Protocol):
    def enqueue_many(
        self, run_id: int, candidates: Sequence[DiscoveredUrl], strategy: Strategy
    ) -> int:
        """Atomic unique insert; reverse sibling insertion for DFS; same-run parent FK."""
        ...
    def claim_next(self, run_id: int, strategy: Strategy) -> UrlItem | None:
        """Atomically QUEUED->FETCHING; BFS earliest, DFS latest discovery_order."""
        ...
    def note_attempt_start(self, item: UrlItem) -> None:
        """Persist attempt_count increment BEFORE each real page HTTP request."""
        ...


class RobotsPolicy(Protocol):
    def check(self, url: str, user_agent: str) -> RobotsDecision:
        """Cache rules per origin; respect RFC9309 and conservative site status handling."""
        ...


class RateLimiter(Protocol):
    def wait(self, origin: str, delay_ms: int, stop_token: StopToken) -> bool:
        """False if cancelled before sending; rate-limit robots fetches and page requests."""
        ...


class Downloader(Protocol):
    def fetch(self, url: str, timeout_ms: int, max_html_bytes: int) -> FetchResult:
        """Single bounded HTTP request, no auto redirects, TLS certificate validation."""
        ...


class HtmlExtractor(Protocol):
    def extract(
        self, response: FetchResult, final_url: str, rules: ExtractionRules
    ) -> ExtractionResult:
        """Return fields and links; absent metadata is None, never fabricated."""
        ...


class RunRepository(Protocol):
    def create_run_with_seed(
        self, snapshot: TaskSnapshot, normalized_seed_url: str
    ) -> int:
        """Atomic: global active check+frozen JSON snapshot+PENDING+queued seed."""
        ...
    def transition(
        self, run_id: int, expected: RunStatus, target: RunStatus,
        finish_reason: FinishReason | None = None, error_message: str | None = None
    ) -> bool:
        """Validate transitions and atomically CAS; terminal requires ended_at+reason."""
        ...
    def commit_page(
        self, run_id: int, item: UrlItem, outcome: PageCommit, strategy: Strategy
    ) -> int:
        """Atomic URL terminal state+records+PDF+discovered children+logs (if needed).

        Check run_id == item.run_id and validate child parents. Deduplicate request
        URLs within a run. Final URLs are trace metadata and may repeat.
        Return the number of newly inserted HTML URL candidates.
        """
        ...
    def append_log(
        self, run_id: int, level: LogLevel, event_code: str, message: str,
        url_id: int | None = None, details: Mapping[str, Any] | None = None
    ) -> None: ...
    def stats(self, run_id: int) -> RunStats:
        """Compute aggregate metrics from crawl_urls and result tables."""
        ...
    def recover_interrupted(self) -> int:
        """Mark stale PENDING/RUNNING/STOPPING as INTERRUPTED on next startup."""
        ...


class CrawlerEngine(Protocol):
    def execute(
        self, run_id: int, snapshot: TaskSnapshot,
        frontier: FrontierStore, storage: RunRepository, robots: RobotsPolicy,
        limiter: RateLimiter, downloader: Downloader, extractor: HtmlExtractor,
        urls: UrlPolicy, safety: UrlSafetyGuard,
        emit: EventSink, stop: StopToken
    ) -> RunReport:
        """Synchronous, injected dependencies, called in worker thread, no Qt import."""
        ...
