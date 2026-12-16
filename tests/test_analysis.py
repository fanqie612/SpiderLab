"""Verified visit order, historical evidence and native Qt analysis."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from urllib.parse import urlsplit

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from database.analysis import AnalysisRepository, differing_settings
from database.connection import Database
from database.frontier import FrontierStore
from database.runs import RunRepository, _to_snapshot
from gui_wait import close_window, wait_for
from http_fixture import Reply, article_site, html, site
from interfaces import DiscoveredUrl, PageCommit, TaskDraft
from services.crawling import CrawlService
from services.tasks import TaskService
from ui.analysis_tree import DiscoveryTree, _positions
from ui.theme import apply_theme
from ui.window import MainWindow


EXPECTED = {
    "BFS": ("/A", "/B", "/C", "/D", "/E", "/gone", "/F"),
    "DFS": ("/A", "/B", "/D", "/E", "/gone", "/C", "/F"),
}


def comparison_routes():
    routes = article_site()
    routes["/A"] = html('<a href="/B">B</a><a href="/C">C</a><a href="/secret/page">Forbidden</a>')
    routes["/B"] = replace(routes["/B"], body=routes["/B"].body + b'<a href="/gone">404</a>')
    routes["/gone"] = Reply(404)
    return routes


def visit_paths(run):
    return tuple(urlsplit(node.url).path for node in run.visits)


def start_experiment_run(tasks, database, origin, strategy):
    task = tasks.create_task(TaskDraft(
        f"{strategy} 对比实验", origin + "/A", strategy=strategy, max_depth=3,
        max_pages=12, request_interval_ms=1000, max_retries=0,
    ))
    report = CrawlService(database, "LOCAL_DEMO").execute(tasks.start_task(task))
    return AnalysisRepository(database).get_run(report.run_id)


class AnalysisTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_theme(cls.app)

    def setUp(self) -> None:
        folder = Path(self.enterContext(TemporaryDirectory()))
        self.database = Database(folder / "analysis.sqlite3")
        self.database.initialize()
        self.tasks = TaskService(self.database)
        self.repository = AnalysisRepository(self.database)
        self.runs = RunRepository(self.database)
        self.frontier = FrontierStore(self.database)

    def test_actual_bfs_dfs_order_and_qt_analysis_never_refetches(self) -> None:
        with site(comparison_routes()) as server:
            experiments = {}
            for strategy, paths in EXPECTED.items():
                offset = len(server.paths)
                run = start_experiment_run(self.tasks, self.database, server.origin, strategy)
                experiments[strategy] = run
                self.assertEqual(tuple(server.paths[offset:]), ("/robots.txt", *paths))
                self.assertEqual(visit_paths(run), paths)
                self.assertEqual(run.report.finish_reason, "QUEUE_EMPTY")
                self.assertEqual(run.evidence, "requests")
                self.assertEqual(run.unknown_visits, 0)
                self.assertEqual(run.depth_counts, ((0, 1, 1), (1, 3, 2), (2, 4, 4)))
                self.assertEqual((run.report.stats.fetched, run.report.stats.failed, run.report.stats.record_rows),
                                 (6, 1, 2))
            bfs, dfs = experiments.values()
            root_children = lambda candidate: {
                node.url: node.discovery_order for node in candidate.nodes if node.depth == 1
            }
            self.assertNotEqual(root_children(bfs), root_children(dfs))
            for run in (bfs, dfs):
                sibling_positions = {
                    pos.node.url: pos.point.y() for pos in _positions(run.nodes) if pos.node.depth == 1
                }
                self.assertEqual(sorted(sibling_positions, key=sibling_positions.get), sorted(sibling_positions))
            self.assertEqual(differing_settings(bfs.snapshot, dfs.snapshot), ())
            self.assertEqual(differing_settings(bfs.snapshot, replace(dfs.snapshot, max_depth=1)), ("最大深度",))
            total_requests = tuple(server.paths)
            window = MainWindow(self.tasks, self.database.path, visual_test=True, mode="LOCAL_DEMO")
            window.show()
            self.addCleanup(close_window, window)
            window.show_page("runs", bfs.report.task_id, bfs.report.run_id)
            wait_for(lambda: window.monitor.analysis_button.isEnabled(), "访问分析入口")
            window.monitor.analysis_button.click()
            dialog = window.analysis
            wait_for(lambda: dialog.tree.run is not None and dialog.tree.run.report.run_id == bfs.report.run_id,
                     "显示真实历史关系树")
            dialog.tree.zoom.setValue(120)
            self.assertAlmostEqual(dialog.tree.canvas.transform().m11(), 1.2)
            root_item = dialog.tree._items[bfs.nodes[0].id]
            dialog.tree.canvas.ensureVisible(root_item)
            target = dialog.tree.canvas.mapFromScene(root_item.sceneBoundingRect().center())
            QTest.mouseClick(dialog.tree.canvas.viewport(), Qt.MouseButton.LeftButton, pos=target)
            self.assertIn("深度  0", dialog.tree.details.toPlainText())
            for _ in range(3):
                dialog.tree.next.click()
            self.assertIn(server.origin + "/C", dialog.tree.details.toPlainText())
            self.assertIn("访问序号  #3", dialog.tree.details.toPlainText())
            self.assertIn("发现入队号  2", dialog.tree.details.toPlainText())

            dialog.tabs.setCurrentIndex(1)
            comparison = dialog.comparison
            wait_for(lambda: comparison.picker.task.findData(dfs.report.task_id) >= 0, "对比下拉列表")
            comparison.picker.task.setCurrentIndex(comparison.picker.task.findData(dfs.report.task_id))
            wait_for(lambda: comparison.sequence.rowCount() == len(EXPECTED["DFS"]), "对比序列")
            self.assertIn("采集配置一致", comparison.note.text())
            self.assertEqual(comparison.sequence.item(2, 1).text(), server.origin + "/C")
            self.assertEqual(comparison.sequence.item(2, 2).text(), server.origin + "/D")
            self.assertEqual(comparison.metrics.item(1, 1).text(), "6 / 1 / 1")
            self.assertEqual(comparison.depths.item(1, 1).text(), "3 / 2")
            task = self.tasks.create_task(TaskDraft("配置不同", server.origin + "/A", strategy="DFS", max_depth=1))
            cancelled = self.tasks.start_task(task)
            self.tasks.request_stop(cancelled)
            comparison.picker.load(task, cancelled)
            wait_for(lambda: "配置不一致" in comparison.note.text(), "对比配置差异")
            self.assertIn("最大深度", comparison.note.text())
            self.assertEqual(tuple(server.paths), total_requests)
            dialog.reject()

    def test_interrupted_and_legacy_orders_use_logs_even_with_equal_timestamps(self) -> None:
        origin = "https://example.org"
        task = self.tasks.create_task(TaskDraft("历史运行", origin + "/"))
        run_id = self.tasks.start_task(task)
        with self.assertRaisesRegex(ValueError, "运行结束"):
            self.repository.get_run(run_id)
        self.runs.transition(run_id, "PENDING", "RUNNING")
        root = self.frontier.claim_next(run_id, "BFS")
        self.frontier.note_attempt_start(root)
        self.frontier.note_attempt_start(root)
        branch = tuple(DiscoveredUrl(origin + path, origin + path, 1, root.id) for path in ("/left", "/right"))
        self.runs.commit_page(run_id, root, PageCommit("FETCHED", 200, "text/html", children=branch), "DFS")
        left = self.frontier.claim_next(run_id, "DFS")
        self.frontier.note_attempt_start(left)
        self.runs.commit_page(run_id, left, PageCommit("FAILED", 404, None, error_code="HTTP_CLIENT_ERROR"), "DFS")
        right = self.frontier.claim_next(run_id, "DFS")
        self.frontier.note_attempt_start(right)
        self.runs.recover_interrupted()
        self.runs.append_log(run_id, "INFO", "COMMENT", "附注不提供顺序证据", right.id)
        with self.database.transaction(write=True) as connection:
            connection.execute("UPDATE crawl_urls SET started_at='2026-12-01T00:00:00Z' WHERE run_id=?", (run_id,))
            connection.execute("UPDATE run_logs SET created_at='2026-12-01T00:00:00Z' WHERE run_id=?", (run_id,))
        actual = self.repository.get_run(run_id)
        self.assertEqual(visit_paths(actual), ("/", "/left", "/right"))
        self.assertEqual([node.discovery_order for node in actual.visits], [0, 2, 1])
        self.assertEqual(actual.visits[0].attempt_count, 2)
        self.assertEqual(actual.unknown_visits, 0)
        self.assertEqual(actual.visits[2].status, "SKIPPED")
        with self.database.transaction(write=True) as connection:
            self.assertEqual(connection.execute(
                "SELECT COUNT(*) FROM run_logs WHERE run_id=? AND event_code='PAGE_REQUEST_STARTED'", (run_id,),
            ).fetchone()[0], 3)
            connection.execute("DELETE FROM run_logs WHERE run_id=? AND event_code='PAGE_REQUEST_STARTED'", (run_id,))
        legacy = self.repository.get_run(run_id)
        self.assertEqual(legacy.evidence, "legacy")
        self.assertEqual(visit_paths(legacy), ("/", "/left"))
        self.assertEqual(legacy.unknown_visits, 1)
        graph = DiscoveryTree()
        graph.set_run(legacy)
        self.assertIn("只表示相对次序", graph.hint.text())
        self.assertEqual(graph.step.maximum(), 2)

    def test_large_discovery_set_is_bounded_and_no_attempt_means_no_replay(self) -> None:
        origin = "https://example.org/"
        run_id = self.tasks.start_task(self.tasks.create_task(TaskDraft("仅发现", origin)))
        with self.database.transaction() as connection:
            root_id = connection.execute("SELECT id FROM crawl_urls WHERE run_id=?", (run_id,)).fetchone()[0]
        self.frontier.enqueue_many(run_id, tuple(
            DiscoveredUrl(origin + str(i), origin + str(i), 1, root_id) for i in range(175)
        ), "BFS")
        self.tasks.request_stop(run_id)
        run = self.repository.get_run(run_id)
        graph = DiscoveryTree()
        graph.set_run(run)
        self.assertEqual(len(run.nodes), 176)
        self.assertEqual(len(graph._items), 160)
        self.assertIn("160 / 176", graph.hint.text())
        self.assertFalse(graph.next.isEnabled())
        self.assertEqual(run.visits, ())

        followup = self.tasks.start_task(run.report.task_id)
        self.runs.transition(followup, "PENDING", "RUNNING")
        seed = self.frontier.claim_next(followup, "DFS")
        self.frontier.note_attempt_start(seed)
        children = tuple(DiscoveredUrl(origin + str(i), origin + str(i), 1, seed.id) for i in range(175))
        self.runs.commit_page(followup, seed, PageCommit("FETCHED", 200, "text/html", children=children), "DFS")
        outside = self.frontier.claim_next(followup, "DFS")
        self.frontier.note_attempt_start(outside)
        self.runs.recover_interrupted()
        graph.set_run(self.repository.get_run(followup))
        self.assertNotIn(outside.id, graph._items)
        graph.step.setValue(2)
        self.assertIn("超出绘图范围", graph.replay_label.text())
        self.assertIn(outside.normalized_url, graph.details.toPlainText())

    def test_history_read_remains_consistent_when_task_is_deleted(self) -> None:
        task = self.tasks.create_task(TaskDraft("历史快照一致性", "https://example.org/"))
        run_id = self.tasks.start_task(task)
        self.runs.transition(run_id, "PENDING", "RUNNING")
        item = self.frontier.claim_next(run_id, "BFS")
        self.frontier.note_attempt_start(item)
        self.runs.commit_page(run_id, item, PageCommit("FETCHED", 200, "text/html"), "BFS")
        self.runs.transition(run_id, "RUNNING", "COMPLETED", "QUEUE_EMPTY")

        def delete_after_snapshot(row):
            snapshot = _to_snapshot(row)
            self.tasks.delete_task(task)
            return snapshot

        with patch("database.analysis._to_snapshot", side_effect=delete_after_snapshot):
            history = self.repository.get_run(run_id)
        self.assertEqual(history.report.stats.discovered, len(history.nodes))
        self.assertEqual(visit_paths(history), ("/",))
        self.assertEqual(history.unknown_visits, 0)
        with self.assertRaises(LookupError):
            self.repository.get_run(run_id)
