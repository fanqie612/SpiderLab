"""Exercise M1 with the real SQLite repositories and task service."""

from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
import unittest

from database.connection import Database, DatabaseVersionError
from database.results import ResultRepository, insert_pdf_link, insert_records
from database.rules import RuleRepository
from database.runs import RunRepository
from database.tasks import ActiveRunError
from database.urls import enqueue_urls
from interfaces import ArticleData, DiscoveredUrl, ExtractionRules, RunStats, TaskDraft
from services.tasks import TaskService, TaskValidationError


SEED = "https://example.org/article"
STATES = ("PENDING", "RUNNING", "STOPPING", "STOPPED", "COMPLETED", "FAILED", "INTERRUPTED")
LEGAL = {
    ("PENDING", "RUNNING"): (None,),
    ("PENDING", "STOPPED"): ("CANCELLED_BEFORE_START",),
    ("PENDING", "FAILED"): ("FATAL_ERROR",),
    ("PENDING", "INTERRUPTED"): ("STARTUP_INTERRUPTION",),
    ("RUNNING", "STOPPING"): (None,),
    ("RUNNING", "COMPLETED"): ("QUEUE_EMPTY", "MAX_PAGES"),
    ("RUNNING", "FAILED"): ("FATAL_ERROR",),
    ("RUNNING", "INTERRUPTED"): ("STARTUP_INTERRUPTION",),
    ("STOPPING", "STOPPED"): ("USER_STOP",),
    ("STOPPING", "FAILED"): ("FATAL_ERROR",),
    ("STOPPING", "INTERRUPTED"): ("STARTUP_INTERRUPTION",),
}


class M1Tests(unittest.TestCase):
    def setUp(self) -> None:
        self.directory = self.enterContext(TemporaryDirectory())
        self.db = Database(Path(self.directory) / "任务 #1.sqlite3")
        self.db.initialize()
        self.tasks = TaskService(self.db)
        self.runs = RunRepository(self.db)
        self.rules = RuleRepository(self.db)
        self.results = ResultRepository(self.db)
        self.draft = TaskDraft(" 中文任务 ", SEED + "#top")

    def rows(self, sql: str, params: tuple = ()) -> list[sqlite3.Row]:
        with self.db.transaction() as connection:
            return connection.execute(sql, params).fetchall()

    def new_run(self) -> int:
        return self.tasks.start_task(self.tasks.create_task(self.draft))

    def seed_id(self, run_id: int) -> int:
        return self.rows("SELECT id FROM crawl_urls WHERE run_id=? AND depth=0", (run_id,))[0][0]

    def test_initialize_reopen_and_connection_settings(self) -> None:
        task = self.tasks.create_task(self.draft)
        self.db.initialize()
        self.assertEqual(TaskService(self.db).get_task(task).draft.name, "中文任务")
        self.assertEqual(self.rows("PRAGMA user_version")[0][0], 3)
        self.assertEqual(self.rows("PRAGMA journal_mode")[0][0], "wal")
        self.assertEqual(self.rows("PRAGMA foreign_keys")[0][0], 1)
        self.assertEqual(self.rows("PRAGMA busy_timeout")[0][0], 5000)
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])

    def test_existing_legacy_database_is_untouched(self) -> None:
        path = Path(self.directory) / "legacy.db"
        connection = sqlite3.connect(path)
        with connection:
            connection.executescript(
                "CREATE TABLE legacy (name TEXT); INSERT INTO legacy VALUES ('keep');"
                "PRAGMA user_version = 1;"
            )
        connection.close()
        original = path.read_bytes()
        with self.assertRaises(DatabaseVersionError):
            Database(path).initialize()
        self.assertEqual(path.read_bytes(), original)

    def test_corrupt_database_is_untouched(self) -> None:
        path = Path(self.directory) / "corrupt.db"
        path.write_bytes(b"invalid database")
        with self.assertRaises(sqlite3.DatabaseError):
            Database(path).initialize()
        self.assertEqual(path.read_bytes(), b"invalid database")

    def test_task_validation_identifies_invalid_field(self) -> None:
        invalid = (
            ("name", "\t "), ("name", "字" * 121), ("seed_url", "file:///a"),
            ("seed_url", "https://u:p@example.org/"), ("seed_url", "https://"),
            ("seed_url", "https://example.org:99999"), ("seed_url", "https://example.org/a b"),
            ("seed_url", "https://[::1]garbage/"), ("seed_url", "https://prefix[::1]/"),
            ("strategy", "walk"), ("max_depth", -1), ("max_pages", 10_001),
            ("request_interval_ms", 999), ("timeout_ms", 120_001), ("max_retries", 6),
            ("max_depth", 0.5), ("max_pages", True), ("rule_id", 999),
        )
        for field, value in invalid:
            with self.subTest(field=field, value=value):
                with self.assertRaises(TaskValidationError) as raised:
                    self.tasks.create_task(replace(self.draft, **{field: value}))
                self.assertEqual(raised.exception.field, field)
        self.assertEqual(self.tasks.list_tasks().total, 0)

    def test_task_search_pagination_and_missing_task(self) -> None:
        first = self.tasks.create_task(replace(self.draft, name="甲%任务"))
        second = self.tasks.create_task(replace(self.draft, name="乙%任务"))
        self.tasks.create_task(replace(self.draft, name="丙任务"))
        page = self.tasks.list_tasks("%", limit=1, offset=1)
        self.assertEqual((page.total, page.limit, page.offset), (2, 1, 1))
        self.assertEqual([task.id for task in page.items], [first])
        self.tasks.update_task(second, replace(self.draft, name="更新"))
        self.assertEqual(self.tasks.get_task(second).draft.name, "更新")
        self.tasks.delete_task(second)
        with self.assertRaises(LookupError):
            self.tasks.get_task(second)
        with self.assertRaises(ValueError):
            self.tasks.list_tasks(limit=0)

    def test_start_validates_task_from_existing_database(self) -> None:
        with self.db.transaction(write=True) as connection:
            task = connection.execute(
                "INSERT INTO tasks (name, seed_url, max_depth) VALUES (?, ?, ?)",
                ("Existing task", SEED, 0.5),
            ).lastrowid
        with self.assertRaises(TaskValidationError) as raised:
            self.tasks.start_task(task)
        self.assertEqual(raised.exception.field, "max_depth")
        self.assertEqual(self.tasks.list_runs(task).total, 0)

    def test_run_snapshots_keep_then_current_task_and_rule(self) -> None:
        rule = self.rules.create_rule("默认选择器", ExtractionRules(title_selector="h1"))
        draft = replace(self.draft, rule_id=rule, max_pages=10)
        task = self.tasks.create_task(draft)
        first = self.tasks.start_task(task)
        self.rules.update_rule(rule, "更新后的选择器", ExtractionRules(title_selector="h2"))
        with self.assertRaises(ActiveRunError):
            self.rules.delete_rule(rule)
        self.tasks.request_stop(first)
        self.tasks.update_task(task, replace(draft, max_pages=20, strategy="DFS"))
        second = self.tasks.start_task(task)
        self.tasks.request_stop(second)
        self.rules.delete_rule(rule)
        self.assertIsNone(self.tasks.get_task(task).draft.rule_id)
        self.assertEqual(self.rules.list_rules().total, 0)
        old, new = [
            json.loads(row[0])
            for row in self.rows("SELECT config_json FROM task_runs ORDER BY id")
        ]
        self.assertEqual((old["max_pages"], old["strategy"], old["rules"]["title_selector"]), (10, "BFS", "h1"))
        self.assertEqual((new["max_pages"], new["strategy"], new["rules"]["title_selector"]), (20, "DFS", "h2"))
        self.assertEqual((old["rule_id"], new["rule_id"]), (rule, rule))
        seed = self.rows(
            "SELECT url, normalized_url, status, depth, discovery_order, parent_url_id "
            "FROM crawl_urls WHERE run_id = ?", (first,),
        )[0]
        self.assertEqual(tuple(seed), (SEED + "#top", SEED, "QUEUED", 0, 0, None))
        self.assertEqual(self.tasks.list_runs(task, limit=1).items[0].run_id, second)
        self.assertEqual(self.tasks.list_runs(task, offset=2).total, 2)

    def test_active_task_cannot_be_edited_or_deleted(self) -> None:
        task = self.tasks.create_task(self.draft)
        run = self.tasks.start_task(task)
        try:
            for expected, target in (("PENDING", "RUNNING"), ("RUNNING", "STOPPING")):
                self.assertEqual(self.tasks.get_run(run).status, expected)
                with self.assertRaises(ActiveRunError):
                    self.tasks.update_task(task, replace(self.draft, name="替换"))
                with self.assertRaises(ActiveRunError):
                    self.tasks.delete_task(task)
                self.assertTrue(self.runs.transition(run, expected, target))
            with self.assertRaises(ActiveRunError):
                self.tasks.delete_task(task)
        finally:
            self.runs.transition(run, "STOPPING", "STOPPED", "USER_STOP")
        self.assertEqual(self.tasks.get_task(task).draft.name, "中文任务")

    def test_two_threads_can_only_start_one_run(self) -> None:
        first, second = (self.tasks.create_task(self.draft) for _ in range(2))
        ready = Barrier(2, timeout=10)

        def attempt(task: int) -> int | None:
            ready.wait()
            try:
                return self.tasks.start_task(task)
            except ActiveRunError:
                return None

        with ThreadPoolExecutor(max_workers=2) as workers:
            started = [run_id for run_id in workers.map(attempt, (first, second)) if run_id is not None]
        self.assertEqual(len(started), 1)
        self.assertEqual(len(self.rows("SELECT id FROM task_runs")), 1)
        self.assertEqual(self.tasks.get_run(started[0]).stats.queued, 1)
        self.assertEqual(self.results.list_logs(started[0]).total, 1)

    def test_rejected_seed_rolls_back_whole_start(self) -> None:
        task = self.tasks.create_task(self.draft)
        with self.db.transaction(write=True) as connection:
            connection.execute(
                "CREATE TRIGGER reject_seed BEFORE INSERT ON crawl_urls "
                "BEGIN SELECT RAISE(ABORT, 'injected seed write failure'); END;"
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected seed write failure"):
            self.tasks.start_task(task)
        self.assertEqual(self.tasks.list_runs(task).total, 0)
        self.assertEqual(self.rows("SELECT * FROM crawl_urls"), [])
        self.assertEqual(self.rows("SELECT * FROM run_logs"), [])
        with self.db.transaction(write=True) as connection:
            connection.execute("DROP TRIGGER reject_seed")
        self.assertEqual(self.tasks.get_run(self.tasks.start_task(task)).status, "PENDING")

    def test_all_allowed_state_and_reason_pairs(self) -> None:
        for (source, target), reasons in LEGAL.items():
            for reason in reasons:
                with self.subTest(source=source, target=target, reason=reason):
                    run = self.new_run()
                    if source in ("RUNNING", "STOPPING"):
                        self.runs.transition(run, "PENDING", "RUNNING")
                    if source == "STOPPING":
                        self.tasks.request_stop(run)
                    error = "持久化故障" if target == "FAILED" else None
                    self.assertTrue(self.runs.transition(run, source, target, reason, error))
                    report = self.tasks.get_run(run)
                    self.assertEqual((report.status, report.finish_reason, report.error_message), (target, reason, error))
                    self.assertEqual(report.started_at is not None, source != "PENDING" or target == "RUNNING")
                    self.assertEqual(report.ended_at is not None, reason is not None)
                    self.assertFalse(self.runs.transition(run, source, target, reason, error))
                    if reason is None:
                        self.tasks.request_stop(run)
                        self.runs.transition(run, "STOPPING", "STOPPED", "USER_STOP")

    def test_disallowed_state_pairs_and_wrong_reasons(self) -> None:
        run = self.new_run()
        for source in STATES:
            for target in STATES:
                if (source, target) not in LEGAL:
                    with self.subTest(source=source, target=target), self.assertRaises(ValueError):
                        self.runs.transition(run, source, target)
        for (source, target), reasons in LEGAL.items():
            for wrong in {None, "QUEUE_EMPTY", "USER_STOP"} - set(reasons):
                with self.subTest(source=source, target=target, reason=wrong), self.assertRaises(ValueError):
                    self.runs.transition(run, source, target, wrong)
        self.assertEqual(self.tasks.get_run(run).status, "PENDING")
        self.assertEqual(self.results.list_logs(run).total, 1)

    def test_stop_is_idempotent_before_and_after_start(self) -> None:
        run = self.new_run()
        self.tasks.request_stop(run)
        self.tasks.request_stop(run)
        self.assertFalse(self.runs.transition(run, "PENDING", "RUNNING"))
        report = self.tasks.get_run(run)
        self.assertEqual(report.finish_reason, "CANCELLED_BEFORE_START")
        self.assertIsNone(report.started_at)
        self.assertEqual(report.stats.attempted, 0)
        self.assertEqual(self.results.list_logs(run).total, 2)
        running = self.new_run()
        self.runs.transition(running, "PENDING", "RUNNING")
        self.tasks.request_stop(running)
        self.tasks.request_stop(running)
        self.assertEqual(self.tasks.get_run(running).status, "STOPPING")
        self.runs.transition(running, "STOPPING", "STOPPED", "USER_STOP")
        self.assertEqual(
            [log.event_code for log in self.results.list_logs(running).items],
            ["USER_STOP", "STOP_REQUESTED", "RUN_STARTED", "RUN_CREATED"],
        )

    def test_startup_recovers_all_active_states_and_in_flight_url(self) -> None:
        for status in ("PENDING", "RUNNING", "STOPPING"):
            with self.subTest(status=status):
                run = self.new_run()
                seed = self.seed_id(run)
                if status != "PENDING":
                    self.runs.transition(run, "PENDING", "RUNNING")
                    with self.db.transaction(write=True) as connection:
                        connection.execute("UPDATE crawl_urls SET status='FETCHING' WHERE id=?", (seed,))
                if status == "STOPPING":
                    self.tasks.request_stop(run)
                restarted = Database(self.db.path)
                restarted.initialize()
                repository = RunRepository(restarted)
                self.assertEqual(repository.recover_interrupted(), 1)
                self.assertEqual(repository.recover_interrupted(), 0)
                report = repository.get_run(run)
                self.assertEqual((report.status, report.finish_reason), ("INTERRUPTED", "STARTUP_INTERRUPTION"))
                self.assertIsNotNone(report.ended_at)
                url = self.rows("SELECT status, error_code, processed_at FROM crawl_urls WHERE id=?", (seed,))[0]
                if status == "PENDING":
                    self.assertEqual(tuple(url), ("QUEUED", None, None))
                else:
                    self.assertEqual(tuple(url)[:2], ("SKIPPED", "INTERRUPTED"))
                    self.assertIsNotNone(url["processed_at"])
                self.assertEqual(self.results.list_logs(run, "WARNING").items[0].event_code, "STARTUP_INTERRUPTION")

    def test_url_dedup_and_cross_run_parent_rollback(self) -> None:
        old = self.new_run()
        self.tasks.request_stop(old)
        new = self.new_run()
        new_seed = self.seed_id(new)
        child = DiscoveredUrl(SEED + "/child", SEED + "/child", 1, new_seed)
        with self.db.transaction(write=True) as connection:
            self.assertEqual(enqueue_urls(connection, new, (child, child)), 1)
        invalid = replace(child, parent_url_id=self.seed_id(old))
        with self.assertRaises(sqlite3.IntegrityError), self.db.transaction(write=True) as connection:
            enqueue_urls(connection, old, (replace(child, parent_url_id=self.seed_id(old)),))
            enqueue_urls(connection, new, (replace(invalid, normalized_url=SEED + "/another"),))
        self.assertEqual(self.runs.stats(old).discovered, 1)
        self.assertEqual(
            [tuple(row) for row in self.rows(
                "SELECT discovery_order, parent_url_id FROM crawl_urls WHERE run_id=? ORDER BY discovery_order",
                (new,),
            )],
            [(0, None), (1, new_seed)],
        )

    def test_failed_recovery_log_rolls_back_run_and_url_updates(self) -> None:
        run = self.new_run()
        self.runs.transition(run, "PENDING", "RUNNING")
        with self.db.transaction(write=True) as connection:
            connection.execute("UPDATE crawl_urls SET status='FETCHING' WHERE run_id=?", (run,))
            connection.execute(
                "CREATE TRIGGER reject_recovery_log BEFORE INSERT ON run_logs "
                "WHEN NEW.event_code = 'STARTUP_INTERRUPTION' "
                "BEGIN SELECT RAISE(ABORT, 'injected log write failure'); END;"
            )
        with self.assertRaisesRegex(sqlite3.IntegrityError, "injected log write failure"):
            self.runs.recover_interrupted()
        report = self.tasks.get_run(run)
        self.assertEqual((report.status, report.stats.fetching), ("RUNNING", 1))
        self.assertIsNone(report.ended_at)
        self.assertEqual(self.results.list_logs(run).total, 2)
        with self.db.transaction(write=True) as connection:
            connection.execute("DROP TRIGGER reject_recovery_log")
        self.assertEqual(self.runs.recover_interrupted(), 1)

    def test_results_logs_aggregate_and_cascade(self) -> None:
        run = self.new_run()
        task = self.tasks.get_run(run).task_id
        seed = self.seed_id(run)
        article = ArticleData(SEED, title="中文%标题", keywords=("示例",), published_raw="去年")
        with self.db.transaction(write=True) as connection:
            connection.execute("UPDATE crawl_urls SET status='FETCHED', attempt_count=2 WHERE id=?", (seed,))
            insert_records(connection, run, seed, (article.to_record(),))
            insert_pdf_link(connection, run, seed, SEED + ".pdf", SEED + ".pdf")
            insert_pdf_link(connection, run, seed, SEED + ".pdf#p1", SEED + ".pdf")
        self.runs.append_log(run, "WARNING", "METADATA_MISSING", "文章缺少作者", seed, {"field": "author"})
        self.assertEqual(self.runs.stats(run), RunStats(1, 1, 1, 0, 0, 0, 0, 1, 1))
        self.assertEqual(self.results.list_articles(run, "%").items[0].data, article)
        self.assertEqual(self.results.list_articles(run, "未知").total, 0)
        self.assertEqual(self.results.list_pdf_links(run).items[0].source_url_id, seed)
        self.assertEqual(self.results.list_logs(run, "WARNING").items[0].message, "文章缺少作者")
        self.tasks.request_stop(run)
        self.tasks.delete_task(task)
        self.assertEqual(self.runs.stats(run), RunStats(0, 0, 0, 0, 0, 0, 0, 0, 0))
        self.assertEqual(self.results.list_logs(run).total, 0)
        self.assertEqual(self.tasks.list_runs(task).total, 0)
        self.assertEqual(self.rows("PRAGMA foreign_key_check"), [])

    def test_repository_rejects_cross_run_results_and_log(self) -> None:
        old = self.new_run()
        self.tasks.request_stop(old)
        new = self.new_run()
        seed = self.seed_id(old)
        with self.assertRaises(sqlite3.IntegrityError), self.db.transaction(write=True) as connection:
            insert_records(connection, new, seed, (ArticleData(SEED).to_record(),))
        with self.assertRaises(sqlite3.IntegrityError), self.db.transaction(write=True) as connection:
            insert_pdf_link(connection, new, seed, SEED + ".pdf", SEED + ".pdf")
        with self.assertRaises(sqlite3.IntegrityError):
            self.runs.append_log(new, "INFO", "TEST", "拒绝跨运行关联", seed)
        self.assertEqual(self.results.list_articles(new).total, 0)
        self.assertEqual(self.results.list_pdf_links(new).total, 0)
        self.assertEqual(self.results.list_logs(new).total, 1)


if __name__ == "__main__":
    unittest.main()
