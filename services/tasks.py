"""Task configuration and lifecycle entry points."""

from dataclasses import asdict, replace
import sqlite3

from core.extraction import InvalidSelector
from core.urls import normalize_seed_url
from database import tasks
from database.connection import Database
from database.rules import get_rule, insert_rule
from database.runs import RunRepository, insert_pending_run
from interfaces import ExtractionRules, Page, RunReport, RunStatus, TaskDraft, TaskRecord, TaskSnapshot


_LIMITS = {
    "max_depth": (0, 20),
    "max_pages": (1, 10_000),
    "request_interval_ms": (1_000, 600_000),
    "timeout_ms": (1_000, 120_000),
    "max_retries": (0, 5),
}


class TaskValidationError(ValueError):
    def __init__(self, field: str, message: str) -> None:
        super().__init__(message)
        self.field = field


def _validate_seed(url: str) -> str:
    try:
        return normalize_seed_url(url)
    except ValueError as exc:
        raise TaskValidationError("seed_url", str(exc)) from exc


def _validate_draft(draft: TaskDraft) -> tuple[TaskDraft, str]:
    name = draft.name.strip()
    if not 1 <= len(name) <= 120:
        raise TaskValidationError("name", "任务名称须为 1–120 个字符")
    seed_url = _validate_seed(draft.seed_url)
    if draft.strategy not in ("BFS", "DFS"):
        raise TaskValidationError("strategy", "策略必须为 BFS 或 DFS")
    for field, (minimum, maximum) in _LIMITS.items():
        value = getattr(draft, field)
        if type(value) is not int or not minimum <= value <= maximum:
            raise TaskValidationError(field, f"请输入 {minimum}–{maximum} 范围内的整数")
    if not draft.user_agent.strip() or "\r" in draft.user_agent or "\n" in draft.user_agent:
        raise TaskValidationError("user_agent", "User-Agent 不能为空或包含换行")
    return replace(draft, name=name), seed_url


def _task_rules(connection: sqlite3.Connection, rule_id: int | None) -> ExtractionRules:
    if rule_id is None:
        return ExtractionRules()
    if type(rule_id) is not int:
        raise TaskValidationError("rule_id", "采集规则编号必须为整数")
    try:
        return get_rule(connection, rule_id).rules
    except LookupError as exc:
        raise TaskValidationError("rule_id", str(exc)) from exc


def task_snapshot(draft: TaskDraft, rules: ExtractionRules, task_id: int = 0) -> TaskSnapshot:
    config = asdict(draft)
    del config["name"]
    return TaskSnapshot(task_id=task_id, rules=rules, **config)


def preview_snapshot(draft: TaskDraft, rules: ExtractionRules) -> TaskSnapshot:
    draft, seed = _validate_draft(replace(draft, name=draft.name or "规则预览"))
    return task_snapshot(replace(draft, seed_url=seed), rules)


def _with_rules(
    connection: sqlite3.Connection, draft: TaskDraft, rules: ExtractionRules | None,
) -> TaskDraft:
    current = _task_rules(connection, draft.rule_id)
    if rules is None or rules == current:
        return draft
    try:
        # A task edit can change the reference without editing a shared template.
        rule_id = None if rules == ExtractionRules() else insert_rule(connection, draft.name, rules)
    except InvalidSelector as exc:
        raise TaskValidationError(exc.field, str(exc)) from exc
    except ValueError as exc:
        raise TaskValidationError("rule_id", str(exc)) from exc
    return replace(draft, rule_id=rule_id)


class TaskService:
    def __init__(self, database: Database) -> None:
        self._database = database
        self._runs = RunRepository(database)

    def create_task(self, draft: TaskDraft, *, rules: ExtractionRules | None = None) -> int:
        draft, _ = _validate_draft(draft)
        with self._database.transaction(write=True) as connection:
            return tasks.insert_task(connection, _with_rules(connection, draft, rules))

    def get_task(self, task_id: int) -> TaskRecord:
        with self._database.transaction() as connection:
            return tasks.get_task(connection, task_id)

    def get_task_with_rules(self, task_id: int) -> tuple[TaskRecord, ExtractionRules]:
        with self._database.transaction() as connection:
            record = tasks.get_task(connection, task_id)
            return record, _task_rules(connection, record.draft.rule_id)

    def list_tasks(self, query: str = "", limit: int = 50, offset: int = 0) -> Page[TaskRecord]:
        with self._database.transaction() as connection:
            return tasks.list_tasks(connection, query, limit, offset)

    def task_overview(self, task_ids: tuple[int, ...]) -> tuple[dict[int, RunStatus], bool]:
        return self._runs.task_overview(task_ids)

    def history_choices(self, task_id: int) -> tuple[tuple[int, RunStatus, str], ...]:
        return self._runs.history_choices(task_id)

    def update_task(
        self, task_id: int, draft: TaskDraft, *, rules: ExtractionRules | None = None,
    ) -> None:
        draft, _ = _validate_draft(draft)
        with self._database.transaction(write=True) as connection:
            tasks.update_task(connection, task_id, _with_rules(connection, draft, rules))

    def delete_task(self, task_id: int) -> None:
        with self._database.transaction(write=True) as connection:
            tasks.delete_task(connection, task_id)

    def start_task(self, task_id: int) -> int:
        with self._database.transaction(write=True) as connection:
            draft, normalized_seed_url = _validate_draft(tasks.get_task(connection, task_id).draft)
            rules = _task_rules(connection, draft.rule_id)
            snapshot = task_snapshot(draft, rules, task_id)
            return insert_pending_run(connection, snapshot, normalized_seed_url)

    def request_stop(self, run_id: int) -> None:
        self._runs.request_stop(run_id)

    def get_run(self, run_id: int) -> RunReport:
        return self._runs.get_run(run_id)

    def list_runs(self, task_id: int, limit: int = 50, offset: int = 0) -> Page[RunReport]:
        return self._runs.list_runs(task_id, limit, offset)
