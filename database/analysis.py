"""Read stored discovery edges and page visit evidence for terminal runs."""

from collections import Counter
from dataclasses import dataclass
from datetime import datetime
from typing import Literal

from database.connection import Database
from database.queries import PAGE_REQUEST_STARTED
from database.runs import _get_run, _to_report, _to_snapshot
from interfaces import RunReport, TaskSnapshot


@dataclass(frozen=True, slots=True)
class AnalysisNode:
    id: int
    parent_url_id: int | None
    url: str
    final_url: str | None
    depth: int
    discovery_order: int
    status: str
    attempt_count: int
    http_status: int | None
    error_code: str | None


@dataclass(frozen=True, slots=True)
class AnalysisRun:
    report: RunReport
    snapshot: TaskSnapshot
    nodes: tuple[AnalysisNode, ...]
    visits: tuple[AnalysisNode, ...]
    evidence: Literal["requests", "legacy"] | None
    depth_counts: tuple[tuple[int, int, int], ...]

    @property
    def unknown_visits(self) -> int:
        return self.report.stats.attempted - len(self.visits)

    @property
    def seconds(self) -> float | None:
        if self.report.started_at is None or self.report.ended_at is None:
            return None
        return (datetime.fromisoformat(self.report.ended_at) - datetime.fromisoformat(self.report.started_at)).total_seconds()


class AnalysisRepository:
    def __init__(self, database: Database) -> None:
        self._database = database
    def get_run(self, run_id: int) -> AnalysisRun:
        with self._database.transaction() as connection:
            row = _get_run(connection, run_id)
            if row["ended_at"] is None:
                raise ValueError("运行结束后可进行历史访问分析。")
            report = _to_report(connection, row)
            snapshot = _to_snapshot(row)
            nodes = tuple(AnalysisNode(**dict(row)) for row in connection.execute(
                """SELECT id, parent_url_id, normalized_url AS url, final_url, depth, discovery_order,
                          status, attempt_count, http_status, error_code
                   FROM crawl_urls WHERE run_id = ? ORDER BY discovery_order""", (run_id,),
            ))
            events = connection.execute(
                """SELECT url_id, event_code FROM run_logs
                   WHERE run_id = ? AND url_id IS NOT NULL AND (
                        event_code = ? OR (
                            json_extract(details_json, '$.status') IN ('FETCHED','FAILED','SKIPPED')
                            AND json_type(details_json, '$.new_urls') = 'integer'
                            AND json_type(details_json, '$.http_status') IS NOT NULL
                        )
                   ) ORDER BY id""", (run_id, PAGE_REQUEST_STARTED),
            ).fetchall()
        attempted = {node.id: node for node in nodes if node.attempt_count > 0}
        requests = [url_id for url_id, code in events if code == PAGE_REQUEST_STARTED and url_id in attempted]
        # The historical engine handled and committed each page before starting the next.
        # Without a page commit entry an old attempt has no proven order.
        ordered = requests or [url_id for url_id, code in events if code != PAGE_REQUEST_STARTED and url_id in attempted]
        visits = tuple(attempted[url_id] for url_id in dict.fromkeys(ordered))
        evidence = "requests" if requests else "legacy" if visits else None
        discovered = Counter(node.depth for node in nodes)
        dispatched = Counter(node.depth for node in attempted.values())
        depths = tuple((depth, discovered[depth], dispatched[depth]) for depth in sorted(discovered))
        return AnalysisRun(report, snapshot, nodes, visits, evidence, depths)


_COMPARE_FIELDS = (
    ("seed_url", "起始网址"), ("max_depth", "最大深度"), ("max_pages", "最大抓取页数"),
    ("request_interval_ms", "请求间隔"), ("timeout_ms", "超时"), ("max_retries", "重试次数"),
    ("user_agent", "User-Agent"), ("rules", "采集规则"), ("max_html_bytes", "响应大小上限"),
)


def differing_settings(first: TaskSnapshot, second: TaskSnapshot) -> tuple[str, ...]:
    return tuple(label for field, label in _COMPARE_FIELDS if getattr(first, field) != getattr(second, field))
