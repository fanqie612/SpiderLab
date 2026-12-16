"""Qt interactions backed by a fresh SQLite database per test."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from PySide6.QtCore import QTimer, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QComboBox, QLabel, QLineEdit, QPushButton

from database.connection import Database
from database.runs import RunRepository
from gui_wait import close_window, wait_for
from interfaces import ExtractionRules, FieldRule, TaskDraft
from services.tasks import TaskService
from ui.task_dialog import DeleteDialog, TaskDialog
from ui.tasks import ElidedLabel
from ui.theme import PAPER, apply_theme
from ui.window import MainWindow


class TaskGuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_theme(cls.app)

    def setUp(self) -> None:
        directory = Path(self.enterContext(TemporaryDirectory()))
        self.db = Database(directory / "gui-test.sqlite3")
        self.db.initialize()
        self.tasks = TaskService(self.db)
        self.draft = TaskDraft("公开文章", "https://example.org/articles/")

    def window(self) -> MainWindow:
        window = MainWindow(self.tasks, self.db.path)
        self.addCleanup(close_window, window)
        window.show()
        self.app.processEvents()
        return window

    def editor(self, window: MainWindow, task_id: int | None = None) -> TaskDialog:
        editor = TaskDialog(self.tasks, window, task_id)
        self.addCleanup(editor.close)
        editor.show()
        self.app.processEvents()
        return editor

    def fill(self, editor: TaskDialog, key: str, value: str) -> None:
        editor.findChild(QLineEdit, key).setText(value)

    def click(self, control: QPushButton) -> None:
        QTest.mouseClick(control, Qt.MouseButton.LeftButton)
        self.app.processEvents()

    def test_empty_page_and_create_task_with_field_and_css_errors(self) -> None:
        window = self.window()
        self.assertEqual(window.page.empty_title.text(), "还没有采集任务")
        self.assertTrue(window.page.empty_action.isVisible())
        self.assertFalse(window.page.table.isVisible())
        editor = self.editor(window)
        self.assertEqual(editor.scroll.viewport().palette().window().color().name().upper(), PAPER)
        self.fill(editor, "name", "公开文章")
        self.fill(editor, "seed_url", "ftp://example.org/articles")
        self.click(editor.save)
        self.assertTrue(editor.findChild(QLabel, "error_seed_url").isVisible())
        self.assertEqual(self.tasks.list_tasks().total, 0)
        self.fill(editor, "seed_url", self.draft.seed_url)
        self.fill(editor, "max_pages", "10001")
        self.click(editor.save)
        self.assertTrue(editor.findChild(QLabel, "error_max_pages").isVisible())
        self.fill(editor, "max_pages", "27")
        editor.findChild(QComboBox, "strategy").setCurrentIndex(1)
        self.click(editor.advanced)
        self.fill(editor, "title_selector", "h1[")
        self.click(editor.save)
        self.assertTrue(editor.findChild(QLabel, "error_title_selector").isVisible())
        self.assertEqual(self.tasks.list_tasks().total, 0)
        self.fill(editor, "title_selector", "h1")
        self.click(editor.save)
        self.assertFalse(editor.isVisible())
        saved = self.tasks.list_tasks().items[0]
        self.assertEqual(saved.draft.max_pages, 27)
        self.assertEqual(saved.draft.strategy, "DFS")
        reopened = Database(self.db.path)
        reopened.initialize()
        self.assertEqual(TaskService(reopened).get_task_with_rules(saved.id)[1].title_selector, "h1")
        window.page.refresh()
        self.assertTrue(window.page.table.isVisible())
        self.assertEqual(window.page.table.rowCount(), 1)

    def test_edit_preserves_shared_template_and_historical_snapshot(self) -> None:
        first = self.tasks.create_task(self.draft, rules=ExtractionRules(author_selector=".old"))
        shared = self.tasks.create_task(replace(self.tasks.get_task(first).draft, name="独立任务"))
        run = self.tasks.start_task(first)
        self.tasks.request_stop(run)
        window = self.window()
        editor = self.editor(window, first)
        self.assertEqual(editor.findChild(QLineEdit, "author_selector").text(), ".old")
        self.fill(editor, "name", "更新后的公开文章")
        self.fill(editor, "author_selector", ".new")
        self.click(editor.save)
        self.assertEqual(self.tasks.get_task(first).draft.name, "更新后的公开文章")
        self.assertEqual(self.tasks.get_task_with_rules(first)[1].author_selector, ".new")
        self.assertEqual(self.tasks.get_task_with_rules(shared)[1].author_selector, ".old")
        self.assertEqual(RunRepository(self.db).get_snapshot(run).rules.author_selector, ".old")

    def test_edit_task_settings_preserves_custom_rules(self) -> None:
        rules = ExtractionRules(fields=(FieldRule("名称", "h2"),), record_selector=".item")
        task = self.tasks.create_task(self.draft, rules=rules)
        editor = self.editor(self.window(), task)
        self.fill(editor, "name", "改名后的任务")
        self.click(editor.save)
        saved, saved_rules = self.tasks.get_task_with_rules(task)
        self.assertEqual(saved.draft.name, "改名后的任务")
        self.assertEqual(saved_rules, rules)

    def test_delete_requires_confirmation_and_then_cleans_history(self) -> None:
        other = self.tasks.create_task(replace(self.draft, name="保留的另一个任务"))
        other_run = self.tasks.start_task(other)
        self.tasks.request_stop(other_run)
        task = self.tasks.create_task(self.draft)
        run = self.tasks.start_task(task)
        self.tasks.request_stop(run)
        window = self.window()
        shown = []

        def reject_dialog() -> None:
            active = self.app.activeModalWidget()
            shown.append(isinstance(active, DeleteDialog))
            active.reject()

        QTimer.singleShot(0, reject_dialog)
        self.click(window.page.table.findChild(QPushButton, "deleteTask"))
        self.assertEqual(shown, [True])
        self.assertEqual(self.tasks.list_tasks().total, 2)

        def accept_dialog() -> None:
            active = self.app.activeModalWidget()
            shown.append(isinstance(active, DeleteDialog))
            active.findChild(QPushButton, "confirmDelete").click()

        QTimer.singleShot(0, accept_dialog)
        self.click(window.page.table.findChild(QPushButton, "deleteTask"))
        wait_for(lambda: not window.queries.busy, "删除事务已经结束")
        self.assertEqual(shown, [True, True])
        self.assertEqual(self.tasks.list_tasks().total, 1)
        self.assertEqual(self.tasks.get_run(other_run).task_id, other)
        with self.assertRaises(LookupError):
            self.tasks.get_run(run)

    def test_active_task_lock_rolls_back_a_stale_editor_rule(self) -> None:
        task = self.tasks.create_task(self.draft)
        window = self.window()
        editor = self.editor(window, task)
        self.tasks.start_task(task)
        self.click(editor.advanced)
        self.fill(editor, "title_selector", "h1")
        self.click(editor.save)
        self.assertTrue(editor.isVisible())
        self.assertIsNone(self.tasks.get_task(task).draft.rule_id)
        self.assertIn("正在运行", editor.findChild(QLabel, "saveError").text())
        with self.db.transaction() as connection:
            self.assertEqual(connection.execute("SELECT COUNT(*) FROM extract_rules").fetchone()[0], 0)
        editor.reject()
        window.page.refresh()
        actions = window.page.table.cellWidget(0, 5)
        self.assertFalse(actions.findChild(QPushButton, "editTask").isEnabled())
        self.assertFalse(actions.findChild(QPushButton, "deleteTask").isEnabled())

    def test_search_pagination_and_compact_layout_keep_actions_visible(self) -> None:
        for index in range(12):
            self.tasks.create_task(replace(self.draft, name=f"任务 {index}"))
        long_name = "专题资料" * 24
        long_url = "https://example.org/" + "long-segment/" * 32
        self.tasks.create_task(TaskDraft(long_name, long_url))
        window = self.window()
        page = window.page
        self.assertEqual(page.table.rowCount(), 12)
        self.click(page.next)
        self.assertEqual(page.table.rowCount(), 1)
        self.assertTrue(page.previous.isEnabled())
        page.search.setText("专题")
        page.search.returnPressed.emit()
        for size in ((1140, 650), (960, 545), (680, 480)):
            window.resize(*size)
            self.app.processEvents()
            self.assertEqual(page.table.rowCount(), 1)
            viewport = page.table.viewport()
            cell = page.table.cellWidget(0, 5)
            self.assertLessEqual(page.table.horizontalHeader().length(), viewport.width())
            for key in ("startTask", "taskHistory", "editTask", "deleteTask"):
                with self.subTest(size=size, action=key):
                    control = cell.findChild(QPushButton, key)
                    self.assertTrue(control.isEnabled())
                    self.assertEqual(control.visibleRegion().boundingRect(), control.rect())
                    self.assertGreaterEqual(control.width(), control.sizeHint().width())
                    hit = control.mapTo(viewport, control.rect().center())
                    self.assertIs(viewport.childAt(hit), control)
        self.assertTrue(page.table.isColumnHidden(4))
        display = page.table.cellWidget(0, 0).findChild(ElidedLabel)
        self.assertNotEqual(display.text(), long_name)
        self.assertEqual(display.accessibleName(), long_name)
        self.assertIn(long_url, page.table.item(0, 0).toolTip())
        page.search.setText("无结果的关键字")
        page.search.returnPressed.emit()
        self.assertEqual(page.empty_title.text(), "未找到匹配的任务")


if __name__ == "__main__":
    unittest.main()
