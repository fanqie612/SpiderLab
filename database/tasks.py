"""Persistence for editable task definitions."""

from dataclasses import asdict, fields
import sqlite3

from database.queries import ACTIVE_PLACEHOLDERS, ACTIVE_RUN_STATUSES, NOW, select_page
from interfaces import Page, TaskDraft, TaskRecord


_DRAFT_FIELDS = tuple(field.name for field in fields(TaskDraft))


class ActiveRunError(RuntimeError):
    """The requested operation conflicts with an active run."""


def _to_task(row: sqlite3.Row) -> TaskRecord:
    draft = TaskDraft(**{field: row[field] for field in _DRAFT_FIELDS})
    return TaskRecord(row["id"], draft, row["created_at"], row["updated_at"])


def get_task(connection: sqlite3.Connection, task_id: int) -> TaskRecord:
    row = connection.execute("SELECT * FROM tasks WHERE id = ?", (task_id,)).fetchone()
    if row is None:
        raise LookupError(f"任务 {task_id} 不存在")
    return _to_task(row)


def list_tasks(
    connection: sqlite3.Connection, query: str, limit: int, offset: int
) -> Page[TaskRecord]:
    return select_page(
        connection, "FROM tasks WHERE instr(name, ?) > 0", (query,),
        order_by="id DESC", limit=limit, offset=offset, to_item=_to_task,
    )


def insert_task(connection: sqlite3.Connection, draft: TaskDraft) -> int:
    columns = ", ".join(_DRAFT_FIELDS)
    values = ", ".join(f":{field}" for field in _DRAFT_FIELDS)
    cursor = connection.execute(
        f"INSERT INTO tasks ({columns}) VALUES ({values})", asdict(draft)
    )
    return int(cursor.lastrowid)


def _ensure_editable(connection: sqlite3.Connection, task_id: int) -> None:
    active = connection.execute(
        f"SELECT 1 FROM task_runs WHERE task_id = ? AND status IN ({ACTIVE_PLACEHOLDERS})",
        (task_id, *ACTIVE_RUN_STATUSES),
    ).fetchone()
    if active:
        raise ActiveRunError(f"任务 {task_id} 正在运行，结束后可修改或删除")


def update_task(connection: sqlite3.Connection, task_id: int, draft: TaskDraft) -> None:
    _ensure_editable(connection, task_id)
    assignments = ", ".join(f"{field} = :{field}" for field in _DRAFT_FIELDS)
    cursor = connection.execute(
        f"UPDATE tasks SET {assignments}, updated_at = {NOW} WHERE id = :task_id",
        {**asdict(draft), "task_id": task_id},
    )
    if cursor.rowcount == 0:
        raise LookupError(f"任务 {task_id} 不存在")


def delete_task(connection: sqlite3.Connection, task_id: int) -> None:
    _ensure_editable(connection, task_id)
    cursor = connection.execute("DELETE FROM tasks WHERE id = ?", (task_id,))
    if cursor.rowcount == 0:
        raise LookupError(f"任务 {task_id} 不存在")
