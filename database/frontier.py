"""SQLite-backed BFS/DFS operations. Each claim or attempt is its own write."""

from collections.abc import Sequence
import sqlite3

from database.connection import Database
from database.queries import NOW, PAGE_REQUEST_STARTED, append_run_log
from database.urls import enqueue_urls
from interfaces import DiscoveredUrl, Strategy, UrlItem


_SORT = {"BFS": "ASC", "DFS": "DESC"}
_MAX_DISCOVERED = 20_000


def enqueue_siblings(
    connection: sqlite3.Connection, run_id: int, candidates: Sequence[DiscoveredUrl], strategy: Strategy,
) -> int:
    if strategy not in _SORT:
        raise ValueError("未知的 URL 调度策略")
    unique: dict[str, DiscoveredUrl] = {}
    for candidate in candidates:
        unique.setdefault(candidate.normalized_url, candidate)
    return enqueue_urls(
        connection, run_id, tuple(unique.values()), max_total=_MAX_DISCOVERED, reverse=strategy == "DFS",
    )


class FrontierStore:
    def __init__(self, database: Database) -> None:
        self._database = database

    def enqueue_many(self, run_id: int, candidates: Sequence[DiscoveredUrl], strategy: Strategy) -> int:
        with self._database.transaction(write=True) as connection:
            return enqueue_siblings(connection, run_id, candidates, strategy)

    def claim_next(self, run_id: int, strategy: Strategy) -> UrlItem | None:
        direction = _SORT[strategy]
        with self._database.transaction(write=True) as connection:
            row = connection.execute(
                "UPDATE crawl_urls SET status = 'FETCHING' WHERE id = ("
                "SELECT crawl_urls.id FROM crawl_urls JOIN task_runs ON task_runs.id = crawl_urls.run_id "
                "WHERE run_id = ? AND crawl_urls.status = 'QUEUED' AND task_runs.status = 'RUNNING' "
                f"ORDER BY discovery_order {direction} LIMIT 1) "
                "RETURNING id, run_id, url, normalized_url, depth, discovery_order, parent_url_id, attempt_count",
                (run_id,),
            ).fetchone()
            return None if row is None else UrlItem(**dict(row))

    def note_attempt_start(self, item: UrlItem) -> None:
        with self._database.transaction(write=True) as connection:
            row = connection.execute(
                f"UPDATE crawl_urls SET attempt_count = attempt_count + 1, started_at = COALESCE(started_at, {NOW}) "
                "WHERE id = ? AND run_id = ? AND status = 'FETCHING' "
                "AND EXISTS (SELECT 1 FROM task_runs WHERE id = ? AND status = 'RUNNING') RETURNING attempt_count",
                (item.id, item.run_id, item.run_id),
            ).fetchone()
            if row is None:
                raise ValueError("只有运行中正在处理的 URL 可记录请求尝试")
            if row["attempt_count"] == 1:
                append_run_log(connection, item.run_id, "INFO", PAGE_REQUEST_STARTED, "开始首次页面请求", item.id)
