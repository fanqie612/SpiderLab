"""Store optional extraction selectors and load them into a run snapshot."""

from dataclasses import asdict
import json
import sqlite3

from core.extraction import validate_selectors
from database.connection import Database
from database.queries import ACTIVE_PLACEHOLDERS, ACTIVE_RUN_STATUSES, NOW, select_page
from database.tasks import ActiveRunError
from interfaces import ExtractionRules, Page, RuleRecord


def _to_rule(row: sqlite3.Row) -> RuleRecord:
    rules = ExtractionRules.from_config(json.loads(row["config_json"]))
    return RuleRecord(row["id"], row["name"], rules, row["created_at"], row["updated_at"])


def get_rule(connection: sqlite3.Connection, rule_id: int) -> RuleRecord:
    row = connection.execute("SELECT * FROM extract_rules WHERE id = ?", (rule_id,)).fetchone()
    if row is None:
        raise LookupError(f"采集规则 {rule_id} 不存在")
    return _to_rule(row)


def insert_rule(connection: sqlite3.Connection, name: str, rules: ExtractionRules) -> int:
    validate_selectors(rules)
    cursor = connection.execute(
        "INSERT INTO extract_rules (name, config_json) VALUES (?, ?)",
        (name, json.dumps(asdict(rules), ensure_ascii=False)),
    )
    return int(cursor.lastrowid)


class RuleRepository:
    def __init__(self, database: Database) -> None:
        self._database = database

    def create_rule(self, name: str, rules: ExtractionRules) -> int:
        with self._database.transaction(write=True) as connection:
            return insert_rule(connection, name, rules)

    def update_rule(self, rule_id: int, name: str, rules: ExtractionRules) -> None:
        validate_selectors(rules)
        with self._database.transaction(write=True) as connection:
            cursor = connection.execute(
                f"UPDATE extract_rules SET name = ?, config_json = ?, updated_at = {NOW} WHERE id = ?",
                (name, json.dumps(asdict(rules), ensure_ascii=False), rule_id),
            )
            if cursor.rowcount == 0:
                raise LookupError(f"采集规则 {rule_id} 不存在")

    def list_rules(self, limit: int = 50, offset: int = 0) -> Page[RuleRecord]:
        with self._database.transaction() as connection:
            return select_page(
                connection, "FROM extract_rules", (),
                order_by="id DESC", limit=limit, offset=offset, to_item=_to_rule,
            )

    def delete_rule(self, rule_id: int) -> None:
        with self._database.transaction(write=True) as connection:
            # Deleting a referenced rule would also edit its tasks via SET NULL.
            active = connection.execute(
                "SELECT tasks.id FROM tasks JOIN task_runs ON task_runs.task_id = tasks.id "
                f"WHERE tasks.rule_id = ? AND task_runs.status IN ({ACTIVE_PLACEHOLDERS})",
                (rule_id, *ACTIVE_RUN_STATUSES),
            ).fetchone()
            if active:
                raise ActiveRunError(f"任务 {active['id']} 正在运行，结束后可删除其采集规则")
            cursor = connection.execute("DELETE FROM extract_rules WHERE id = ?", (rule_id,))
            if cursor.rowcount == 0:
                raise LookupError(f"采集规则 {rule_id} 不存在")
