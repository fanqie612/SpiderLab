"""Shared SQL parameters and pagination for the repositories."""

from collections.abc import Mapping
import json
import sqlite3
from typing import Any, Callable, TypeVar

from interfaces import ALLOWED_RUN_TRANSITIONS, LogLevel, Page


ACTIVE_RUN_STATUSES = tuple(
    status for status, targets in ALLOWED_RUN_TRANSITIONS.items() if targets
)
ACTIVE_PLACEHOLDERS = ", ".join("?" for _ in ACTIVE_RUN_STATUSES)
NOW = "strftime('%Y-%m-%dT%H:%M:%fZ','now')"
T = TypeVar("T")
PAGE_REQUEST_STARTED = "PAGE_REQUEST_STARTED"


def append_run_log(
    connection: sqlite3.Connection, run_id: int, level: LogLevel, event_code: str,
    message: str, url_id: int | None = None, details: Mapping[str, Any] | None = None,
) -> None:
    connection.execute(
        "INSERT INTO run_logs (run_id, url_id, level, event_code, message, details_json) "
        "VALUES (?, ?, ?, ?, ?, ?)",
        (run_id, url_id, level, event_code, message, json.dumps(dict(details or {}), ensure_ascii=False)),
    )


def select_page(
    connection: sqlite3.Connection,
    from_where: str,
    params: tuple,
    *,
    order_by: str,
    limit: int,
    offset: int,
    to_item: Callable[[sqlite3.Row], T],
) -> Page[T]:
    if type(limit) is not int or type(offset) is not int or limit <= 0 or offset < 0:
        raise ValueError("分页要求 limit 为正整数，offset 为非负整数")
    total = connection.execute(f"SELECT COUNT(*) {from_where}", params).fetchone()[0]
    rows = connection.execute(
        f"SELECT * {from_where} ORDER BY {order_by} LIMIT ? OFFSET ?",
        (*params, limit, offset),
    ).fetchall()
    return Page(tuple(map(to_item, rows)), total, limit, offset)
