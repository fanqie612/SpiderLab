"""Windows Qt workflow tests against the real SQLite and loopback HTTP stack."""

from contextlib import ExitStack
import csv
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QFileDialog, QLineEdit, QPlainTextEdit, QPushButton

from database.connection import Database
from database.runs import RunRepository
from database.session import DatabaseInUseError, application_session
from gui_wait import close_window, wait_for
from http_fixture import Reply, article_site, html, robots, site
from interfaces import RunReport, RunStats, TaskDraft
from services.results import ResultService
from services.tasks import TaskService
from ui.__main__ import _open_database
from ui.data import ArticleDialog
from ui.monitor import _finish_message
from ui.task_dialog import TaskDialog
from ui.theme import apply_theme
from ui.window import MainWindow
from test_gui_v13b import in_modal


def click(widget) -> None:
    QTest.mouseClick(widget, Qt.MouseButton.LeftButton)
    QApplication.processEvents()


def task_action(window: MainWindow, key: str, row: int = 0) -> QPushButton:
    action = window.page.table.cellWidget(row, 5).findChild(QPushButton, key)
    if action is None or not action.isEnabled():
        raise AssertionError(f"任务操作不可用 {key}")
    return action


def create_from_gui(window: MainWindow, name: str, seed: str, *, interval: int = 1000, css: bool = False) -> None:
    errors = []

    def fill_dialog() -> None:
        dialog = QApplication.activeModalWidget()
        try:
            if not isinstance(dialog, TaskDialog):
                raise AssertionError("未打开任务表单")
            values = {"name": name, "seed_url": seed, "max_pages": "10", "request_interval_ms": str(interval)}
            if css:
                dialog.advanced.setChecked(True)
                values["author_selector"] = ".display-author"
            for field, value in values.items():
                dialog.findChild(QLineEdit, field).setText(value)
            dialog.save.click()
            if dialog.isVisible():
                raise AssertionError("任务表单未保存")
        except Exception as error:
            errors.append(error)
            if dialog is not None:
                dialog.reject()

    QTimer.singleShot(0, fill_dialog)
    click(window.page.new)
    if errors:
        raise errors[0]


def workflow_routes():
    routes = article_site()
    routes["/A"] = html('<a href="B">B</a><a href="./B#dup">B</a><a href="C">C</a>'
                        '<a href="/secret/page">Forbidden</a>')
    return routes


class WorkflowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_theme(cls.app)

    def setUp(self) -> None:
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = Database(self.folder / "workflow.sqlite3")
        self.db.initialize()
        self.tasks = TaskService(self.db)
        self.results = ResultService(self.db)

    def show_window(self) -> MainWindow:
        window = MainWindow(self.tasks, self.db.path, visual_test=True, mode="LOCAL_DEMO")
        window.show()
        QTest.qWait(45)
        self.addCleanup(close_window, window)
        return window

    def test_complete_gui_crawl_history_article_pdf_and_filtered_export(self) -> None:
        window = self.show_window()
        with site(workflow_routes()) as server:
            create_from_gui(window, "公开资料图谱", server.origin + "/A", css=True)
            task_id = self.tasks.list_tasks().items[0].id
            reports = []
            window.controller.finished.connect(reports.append)
            click(task_action(window, "startTask"))
            wait_for(lambda: window.monitor.report and window.monitor.report.status == "RUNNING", "运行中")
            wait_for(lambda: window.monitor.metrics["attempted"].text() != "0", "实时尝试数量")
            self.assertFalse(window.page.table.cellWidget(0, 5).findChild(QPushButton, "startTask").isEnabled())
            wait_for(lambda: reports, "正常结束")
            report = reports[0]
            self.assertEqual(report.finish_reason, "QUEUE_EMPTY")
            self.assertEqual(report.stats, RunStats(7, 6, 6, 0, 1, 0, 0, 2, 1))
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/B", "/C", "/D", "/E", "/F"])

        click(window.nav["tasks"])
        click(task_action(window, "taskHistory"))
        wait_for(lambda: window.monitor.report and window.monitor.report.finish_reason == "QUEUE_EMPTY", "历史运行")
        self.assertEqual(window.monitor.metrics["budget"].text(), "6 / 10")
        self.assertEqual(window.monitor.report.run_id, report.run_id)
        click(window.monitor.results_button)
        wait_for(lambda: window.data.articles.rowCount() == 2, "两条文章")
        window.data.keyword.setText("城市")
        window.data.before.setText("2026-11-22")
        window.data.keyword.returnPressed.emit()
        wait_for(lambda: window.data.articles.rowCount() == 1, "筛选")
        self.assertEqual(window.data.articles.item(0, 1).text(), "课程编辑组")
        window.data.articles.selectRow(0)
        details = []

        def close_details():
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, ArticleDialog):
                details.append(dialog.findChild(QPlainTextEdit).toPlainText())
            if dialog is not None:
                dialog.reject()

        QTimer.singleShot(0, close_details)
        click(window.data.details)
        self.assertEqual(details, ["记录本地教学站点中的城市观测样例。"])
        target = self.folder / "筛选.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "CSV")):
            click(window.data.export)
        wait_for(lambda: "已导出 1" in window.data.feedback.text(), "CSV 导出")
        with target.open(encoding="utf-8-sig", newline="") as handle:
            self.assertEqual([row["title"] for row in csv.DictReader(handle)], ["城市观测笔记"])
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(self.db.path), "CSV")):
            click(window.data.export)
        wait_for(lambda: "导出失败" in window.data.feedback.text(), "导出失败提示")
        window.data.tabs.setCurrentIndex(1)
        wait_for(lambda: window.data.pdfs.rowCount() == 1, "独立 PDF 列表")
        self.assertIn("map.PDF", window.data.pdfs.item(0, 0).text())
        close_window(window)
        reopened = Database(self.db.path)
        reopened.initialize()
        self.assertEqual(TaskService(reopened).get_run(report.run_id).stats.article_rows, 2)
        restart = self.show_window()
        restart.show_page("data", task_id, report.run_id)
        wait_for(lambda: restart.data.articles.rowCount() == 2, "重启查询结果")

    def test_zero_results_after_robots_denial_explains_skipped_seed(self) -> None:
        window = self.show_window()
        with site({"/robots.txt": robots("User-agent: *\nDisallow: /private")}) as server:
            create_from_gui(window, "跳过的种子", server.origin + "/private")
            click(task_action(window, "startTask"))
            wait_for(lambda: window.monitor.report and window.monitor.report.status == "COMPLETED", "队列耗尽")
            self.assertEqual(window.monitor.report.finish_reason, "QUEUE_EMPTY")
            self.assertIn("未发送页面请求，已跳过 1 个网址", window.monitor.reason.text())
            self.assertEqual(server.paths, ["/robots.txt"])
            logs = self.results.list_logs(window.monitor.report.run_id).items
            self.assertTrue(any(log.event_code == "ROBOTS_DENIED" and "Disallow: /private" in log.message for log in logs))
            click(window.monitor.results_button)
            wait_for(lambda: "运行详情" in window.data.pager.note.text(), "无文章时显示日志位置")

    def test_page_limit_summary_distinguishes_failures_empty_extraction_and_pdf_results(self) -> None:
        for stats, detail in (
            (RunStats(1, 1, 0, 1, 0, 0, 0, 0, 0), "已尝试 1 个页面，成功抓取 0 页。原因见下方运行日志。"),
            (RunStats(1, 1, 1, 0, 0, 0, 0, 0, 0), "已抓取 1 页，未提取到文章或 PDF 链接。"),
            (RunStats(1, 1, 1, 0, 0, 0, 0, 0, 1), ""),
        ):
            with self.subTest(stats=stats):
                message = _finish_message(RunReport(1, 1, "COMPLETED", stats, finish_reason="MAX_PAGES"))
                self.assertEqual(message, "已达到最大抓取页数。" + detail)

    def test_stop_while_waiting_preserves_committed_rows_and_ui_responsiveness(self) -> None:
        slow = "/slow?source=" + "local-fixture" * 45
        routes = {"/A": html(f'<title>已保存</title><a href="{slow}">slow</a><a href="/later">later</a>'),
                  slow: Reply(body=b"<title>Slow</title>", delay=1.7), "/later": html("later")}
        window = self.show_window()
        with site(routes) as server:
            create_from_gui(window, "停止验证", server.origin + "/A")
            reports = []
            window.controller.finished.connect(reports.append)
            click(task_action(window, "startTask"))
            wait_for(lambda: slow in server.paths, "慢页面已请求")
            run_id = window.controller.run_id
            window.resize(760, 532)
            QApplication.processEvents()
            self.assertIn(server.origin + slow, window.monitor.current.accessibleName())
            self.assertLess(len(window.monitor.current.text()), len(slow))
            click(window.nav["settings"])
            self.assertTrue(window.settings.isVisible())
            click(window.nav["runs"])
            wait_for(lambda: window.monitor.stop.isEnabled(), "停止可用")
            click(window.monitor.stop)
            wait_for(lambda: self.tasks.get_run(run_id).status == "STOPPING", "持久化停止中")
            self.assertFalse(window.monitor.stop.isEnabled())
            wait_for(lambda: reports, "已停止终态")
            self.assertEqual(server.paths, ["/robots.txt", "/A", slow])
        self.assertEqual(reports[0].finish_reason, "USER_STOP")
        self.assertEqual([r.data.title for r in self.results.list_articles(run_id).items], ["已保存"])

    def test_cancel_immediately_after_pending_creation_does_not_request_http(self) -> None:
        window = self.show_window()
        with site(workflow_routes()) as server:
            create_from_gui(window, "启动前取消", server.origin + "/A")
            reports = []
            window.controller.opened.connect(lambda _task, _run: window.controller.request_stop())
            window.controller.finished.connect(reports.append)
            click(task_action(window, "startTask"))
            wait_for(lambda: reports, "启动前停止")
            self.assertEqual(reports[0].finish_reason, "CANCELLED_BEFORE_START")
            self.assertEqual(server.paths, [])

    def test_close_waits_for_worker_and_database_cleanup(self) -> None:
        window = self.show_window()
        routes = {"/A": html('<title>保留结果</title><a href="slow">slow</a>'), "/slow": Reply(delay=1.3)}
        with site(routes) as server:
            create_from_gui(window, "安全关闭", server.origin + "/A")
            click(task_action(window, "startTask"))
            wait_for(lambda: "/slow" in server.paths, "关闭前正在请求")
            run_id = window.controller.run_id
            window.close()
            self.assertTrue(window.isVisible())
            wait_for(lambda: not window.isVisible(), "运行结束后关闭")
            self.assertFalse(window.controller.busy)
            self.assertFalse(window.queries.busy)
            self.assertEqual(server.paths, ["/robots.txt", "/A", "/slow"])
        self.assertEqual(self.tasks.get_run(run_id).finish_reason, "USER_STOP")
        self.assertEqual(self.results.list_articles(run_id).total, 1)

    def test_startup_recovery_lock_and_paginated_long_logs(self) -> None:
        task = self.tasks.create_task(TaskDraft("恢复检查", "http://example.org"))
        older = self.tasks.start_task(task)
        self.tasks.request_stop(older)
        run = self.tasks.start_task(task)
        with application_session(self.db.path):
            with self.assertRaises(DatabaseInUseError), application_session(self.db.path):
                self.fail("同一数据库被两次占有")
            self.assertEqual(self.tasks.get_run(run).status, "PENDING")
        with ExitStack() as session:
            self.assertIsNotNone(_open_database(self.db.path, session))
            self.assertEqual(self.tasks.get_run(run).finish_reason, "STARTUP_INTERRUPTION")
        for index in range(62):
            RunRepository(self.db).append_log(run, "INFO", "TEST_PAGE", f"{index} " + "长中文日志" * 60)
        window = self.show_window()
        window.resize(720, 480)
        click(task_action(window, "taskHistory"))
        wait_for(lambda: window.monitor.log_table.rowCount() == 50, "日志第一页")
        self.assertEqual(window.monitor.badge.text(), "已中断")
        self.assertTrue(window.monitor.pager.next.isEnabled())
        click(window.monitor.pager.next)
        wait_for(lambda: window.monitor.log_table.rowCount() == 14, "日志第二页")
        self.assertIn("长中文日志" * 60, window.monitor.log_table.item(0, 3).toolTip())
        window.monitor.log_table.selectRow(0)
        in_modal(window.monitor.log_details, QDialog,
                 lambda dialog: self.assertTrue(
                     "TEST_PAGE" in (value := dialog.findChild(QPlainTextEdit).toPlainText())
                     and "长中文日志" * 60 in value
                 ))
        self.assertLessEqual(window.monitor.log_table.horizontalHeader().length(), window.monitor.log_table.viewport().width())
        self.assertEqual(window.monitor.picker.run.count(), 2)
        window.monitor.picker.run.setCurrentIndex(window.monitor.picker.run.findData(older))
        wait_for(lambda: window.monitor.report and window.monitor.report.run_id == older, "打开较早的运行")
        self.assertIn("启动前取消", window.monitor.reason.text())


if __name__ == "__main__":
    unittest.main()
