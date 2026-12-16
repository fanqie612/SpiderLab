"""Run snapshots, state transitions, recovery and derived statistics."""

from collections.abc import Mapping
from dataclasses import asdict
import json
import sqlite3
from typing import Any

from database.connection import Database
from database.frontier import enqueue_siblings
from database.queries import ACTIVE_PLACEHOLDERS, ACTIVE_RUN_STATUSES, NOW, select_page
from database.queries import append_run_log as _append_log
from database.results import insert_pdf_link, insert_records
from database.tasks import ActiveRunError
from database.urls import enqueue_urls
from interfaces import (
    ALLOWED_RUN_TRANSITIONS, DiscoveredUrl, ExtractionRules, FinishReason, LogLevel, Page,
    PageCommit, RunReport, RunStats, RunStatus, Strategy, TaskSnapshot, UrlItem,
)


_STOP_REASONS: Mapping[RunStatus, FinishReason] = {
    "PENDING": "CANCELLED_BEFORE_START",
    "STOPPING": "USER_STOP",
}
_FINISH_REASONS = {
    "COMPLETED": ("QUEUE_EMPTY", "MAX_PAGES"),
    "FAILED": ("FATAL_ERROR",),
    "INTERRUPTED": ("STARTUP_INTERRUPTION",),
}
_EVENTS: dict[str, tuple[LogLevel, str]] = {
    "RUN_STARTED": ("INFO", "运行已开始"),
    "STOP_REQUESTED": ("INFO", "已请求停止"),
    "CANCELLED_BEFORE_START": ("INFO", "运行在启动前取消"),
    "USER_STOP": ("INFO", "运行已停止"),
    "QUEUE_EMPTY": ("INFO", "待处理队列已耗尽"),
    "MAX_PAGES": ("INFO", "已达到页面数量上限"),
    "FATAL_ERROR": ("ERROR", "运行因致命错误结束"),
    "STARTUP_INTERRUPTION": ("WARNING", "启动时恢复上次异常中断的运行"),
}
_UNFINISHED_URL = {
    "INTERRUPTED": ("SKIPPED", "INTERRUPTED"),
    "STOPPED": ("SKIPPED", "STOP_REQUESTED"),
    "FAILED": ("FAILED", "FATAL_ERROR"),
}


def insert_pending_run(
    connection: sqlite3.Connection, snapshot: TaskSnapshot, normalized_seed_url: str
) -> int:
    """Create the run alongside the snapshot reads in the caller's write transaction."""
    active = _active_run_id(connection)
    if active is not None:
        raise ActiveRunError(f"请先结束当前运行 {active}")
    cursor = connection.execute(
        "INSERT INTO task_runs (task_id, config_json) VALUES (?, ?)",
        (snapshot.task_id, json.dumps(asdict(snapshot), ensure_ascii=False)),
    )
    run_id = int(cursor.lastrowid)
    enqueue_urls(
        connection, run_id, (DiscoveredUrl(snapshot.seed_url, normalized_seed_url, 0, None),)
    )
    _append_log(connection, run_id, "INFO", "RUN_CREATED", "已创建运行，等待启动")
    return run_id


def _get_run(connection: sqlite3.Connection, run_id: int) -> sqlite3.Row:
    row = connection.execute("SELECT * FROM task_runs WHERE id = ?", (run_id,)).fetchone()
    if row is None:
        raise LookupError(f"运行 {run_id} 不存在")
    return row


def _active_run_id(connection: sqlite3.Connection) -> int | None:
    row = connection.execute(
        f"SELECT id FROM task_runs WHERE status IN ({ACTIVE_PLACEHOLDERS})", ACTIVE_RUN_STATUSES,
    ).fetchone()
    return row[0] if row is not None else None


def _transition(
    connection: sqlite3.Connection, run_id: int, expected: RunStatus, target: RunStatus,
    finish_reason: FinishReason | None, error_message: str | None = None,
) -> bool:
    if target not in ALLOWED_RUN_TRANSITIONS.get(expected, ()):
        raise ValueError(f"不允许的运行状态转换 {expected} → {target}")
    allowed_reasons = (
        (_STOP_REASONS[expected],) if target == "STOPPED"
        else _FINISH_REASONS.get(target, (None,))
    )
    if finish_reason not in allowed_reasons:
        raise ValueError(f"状态转换 {expected} → {target} 的结束原因无效")

    cursor = connection.execute(
        f"UPDATE task_runs SET status = :target, finish_reason = :reason, "
        f"started_at = CASE WHEN :target = 'RUNNING' THEN COALESCE(started_at, {NOW}) ELSE started_at END, "
        f"ended_at = CASE WHEN :reason IS NOT NULL THEN {NOW} ELSE NULL END, last_error = :error "
        "WHERE id = :id AND status = :expected",
        {"target": target, "reason": finish_reason, "error": error_message, "id": run_id, "expected": expected},
    )
    if cursor.rowcount == 0:
        return False
    if target in _UNFINISHED_URL:
        url_status, url_code = _UNFINISHED_URL[target]
        connection.execute(
            f"UPDATE crawl_urls SET status = ?, error_code = ?, processed_at = {NOW} "
            "WHERE run_id = ? AND status = 'FETCHING'",
            (url_status, url_code, run_id),
        )
    code = finish_reason or ("RUN_STARTED" if target == "RUNNING" else "STOP_REQUESTED")
    level, message = _EVENTS[code]
    details = {"from": expected, "to": target}
    if error_message:
        details["error"] = error_message
    _append_log(connection, run_id, level, code, message, details=details)
    return True


def _stats(connection: sqlite3.Connection, run_id: int) -> RunStats:
    row = connection.execute(
        """
        SELECT COUNT(*) AS discovered,
               COALESCE(SUM(attempt_count > 0), 0) AS attempted,
               COALESCE(SUM(status = 'FETCHED'), 0) AS fetched,
               COALESCE(SUM(status = 'FAILED'), 0) AS failed,
               COALESCE(SUM(status = 'SKIPPED'), 0) AS skipped,
               COALESCE(SUM(status = 'QUEUED'), 0) AS queued,
               COALESCE(SUM(status = 'FETCHING'), 0) AS fetching,
               (SELECT COUNT(*) FROM records WHERE run_id = :run_id) AS record_rows,
               (SELECT COUNT(*) FROM pdf_links WHERE run_id = :run_id) AS pdf_links
        FROM crawl_urls WHERE run_id = :run_id
        """,
        {"run_id": run_id},
    ).fetchone()
    return RunStats(**dict(row))


def _to_report(connection: sqlite3.Connection, row: sqlite3.Row) -> RunReport:
    return RunReport(
        row["id"], row["task_id"], row["status"], _stats(connection, row["id"]),
        row["finish_reason"], row["last_error"], row["started_at"], row["ended_at"],
    )


def _to_snapshot(row: sqlite3.Row) -> TaskSnapshot:
    config = json.loads(row["config_json"])
    rules = ExtractionRules.from_config(config.pop("rules"))
    return TaskSnapshot(rules=rules, **config)


class RunRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def create_run_with_seed(self, snapshot: TaskSnapshot, normalized_seed_url: str) -> int:
        with self._database.transaction(write=True) as connection:
            return insert_pending_run(connection, snapshot, normalized_seed_url)

    def transition(
        self, run_id: int, expected: RunStatus, target: RunStatus,
        finish_reason: FinishReason | None = None, error_message: str | None = None,
    ) -> bool:
        with self._database.transaction(write=True) as connection:
            return _transition(connection, run_id, expected, target, finish_reason, error_message)

    def request_stop(self, run_id: int) -> None:
        with self._database.transaction(write=True) as connection:
            status = _get_run(connection, run_id)["status"]
            if status == "PENDING":
                _transition(connection, run_id, status, "STOPPED", _STOP_REASONS[status])
            elif status == "RUNNING":
                _transition(connection, run_id, status, "STOPPING", None)

    def recover_interrupted(self) -> int:
        """Call once at application startup, before starting new work."""
        with self._database.transaction(write=True) as connection:
            rows = connection.execute(
                f"SELECT id, status FROM task_runs WHERE status IN ({ACTIVE_PLACEHOLDERS})",
                ACTIVE_RUN_STATUSES,
            ).fetchall()
            for row in rows:
                _transition(connection, row["id"], row["status"], "INTERRUPTED", "STARTUP_INTERRUPTION")
            return len(rows)

    def append_log(
        self, run_id: int, level: LogLevel, event_code: str, message: str,
        url_id: int | None = None, details: Mapping[str, Any] | None = None,
    ) -> None:
        with self._database.transaction(write=True) as connection:
            _append_log(connection, run_id, level, event_code, message, url_id, details)

    def commit_page(
        self, run_id: int, item: UrlItem, outcome: PageCommit, strategy: Strategy,
    ) -> int:
        if item.run_id != run_id or any(child.parent_url_id != item.id for child in outcome.children):
            raise ValueError("页面与子 URL 必须归属同一次运行及当前父页面")
        if outcome.status != "FETCHED" and (outcome.records or outcome.pdf_links or outcome.children):
            raise ValueError("只有成功处理的页面可以保存结果与子 URL")
        with self._database.transaction(write=True) as connection:
            cursor = connection.execute(
                f"""
                UPDATE crawl_urls
                SET status = :status, http_status = :http_status, content_type = :content_type,
                    final_url = :final_url, normalized_final_url = :normalized_final_url,
                    error_code = :error_code, processed_at = {NOW}
                WHERE id = :url_id AND run_id = :run_id
                  AND (status = 'FETCHING' OR (status = 'QUEUED' AND :status = 'SKIPPED'))
                  AND EXISTS (
                    SELECT 1 FROM task_runs WHERE id = :run_id AND status IN ('RUNNING', 'STOPPING')
                  )
                """,
                {
                    "status": outcome.status, "http_status": outcome.http_status,
                    "content_type": outcome.content_type, "final_url": outcome.final_url,
                    "normalized_final_url": outcome.normalized_final_url, "error_code": outcome.error_code,
                    "url_id": item.id, "run_id": run_id,
                },
            )
            if cursor.rowcount != 1:
                raise ValueError("页面已处理或运行已结束")
            if outcome.records:
                insert_records(connection, run_id, item.id, outcome.records)
            for pdf in outcome.pdf_links:
                insert_pdf_link(connection, run_id, item.id, pdf, pdf)
            discovered = enqueue_siblings(connection, run_id, outcome.children, strategy)
            if outcome.status == "FETCHED":
                code, level, message = "PAGE_FETCHED", "INFO", "页面处理成功"
            else:
                code = outcome.error_code or outcome.status
                level = "ERROR" if outcome.status == "FAILED" else "WARNING"
                message = outcome.warnings[0] if outcome.warnings else "页面未能完成处理"
            _append_log(connection, run_id, level, code, message, item.id, {
                "status": outcome.status, "http_status": outcome.http_status,
                "new_urls": discovered, "records": len(outcome.records),
            })
            if outcome.status == "FETCHED" and outcome.warnings:
                _append_log(
                    connection, run_id, "WARNING", "METADATA_MISSING",
                    "；".join(outcome.warnings)[:2048], item.id,
                )
            return discovered

    def get_status(self, run_id: int) -> RunStatus:
        with self._database.transaction() as connection:
            row = connection.execute("SELECT status FROM task_runs WHERE id = ?", (run_id,)).fetchone()
            if row is None:
                raise LookupError(f"运行 {run_id} 不存在")
            return row["status"]

    def task_overview(self, task_ids: tuple[int, ...]) -> tuple[dict[int, RunStatus], bool]:
        with self._database.transaction() as connection:
            active = _active_run_id(connection) is not None
            if not task_ids:
                return {}, active
            places = ", ".join("?" for _ in task_ids)
            rows = connection.execute(
                f"""SELECT task.id, (SELECT status FROM task_runs WHERE task_id = task.id
                    ORDER BY id DESC LIMIT 1) AS latest FROM tasks AS task WHERE task.id IN ({places})""",
                task_ids,
            )
            statuses = {row["id"]: row["latest"] for row in rows if row["latest"] is not None}
            return statuses, active

    def history_choices(self, task_id: int) -> tuple[tuple[int, RunStatus, str], ...]:
        with self._database.transaction() as connection:
            return tuple(
                (row["id"], row["status"], row["created_at"]) for row in connection.execute(
                    "SELECT id, status, created_at FROM task_runs WHERE task_id = ? ORDER BY id DESC",
                    (task_id,),
                )
            )

    def get_snapshot(self, run_id: int) -> TaskSnapshot:
        with self._database.transaction() as connection:
            return _to_snapshot(_get_run(connection, run_id))

    def stats(self, run_id: int) -> RunStats:
        with self._database.transaction() as connection:
            return _stats(connection, run_id)

    def get_run(self, run_id: int) -> RunReport:
        with self._database.transaction() as connection:
            return _to_report(connection, _get_run(connection, run_id))

    def list_runs(self, task_id: int, limit: int = 50, offset: int = 0) -> Page[RunReport]:
        with self._database.transaction() as connection:
            return select_page(
                connection, "FROM task_runs WHERE task_id = ?", (task_id,),
                order_by="id DESC", limit=limit, offset=offset,
                to_item=lambda row: _to_report(connection, row),
            )
