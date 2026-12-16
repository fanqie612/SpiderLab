"""Windows workflow checks for custom rules, preview, data and upgrades."""

from contextlib import ExitStack, closing
import csv
from dataclasses import replace
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QTimer
from PySide6.QtWidgets import QApplication, QFileDialog, QInputDialog, QLineEdit, QMessageBox, QPlainTextEdit, QWidget

from database.connection import Database
from database.session import DatabaseInUseError, application_session
from gui_wait import close_window, wait_for
from http_fixture import Reply, html, robots, site
from interfaces import ExtractionRules, FieldRule, TaskDraft
from services.results import ResultService
from services.tasks import TaskService, preview_snapshot
from ui.__main__ import _open_database
from ui.data import RecordDialog
from ui.database_upgrade import upgrade_copy
from ui.rule_preview import RulePreview
from ui.task_dialog import TaskDialog
from ui.theme import apply_theme
from ui.window import MainWindow


def in_modal(button, dialog_type, action) -> None:
    errors = []

    def interact() -> None:
        dialog = QApplication.activeModalWidget()
        try:
            if not isinstance(dialog, dialog_type):
                raise AssertionError(f"未打开 {dialog_type.__name__}")
            action(dialog)
        except Exception as error:
            errors.append(error)
        finally:
            if dialog and dialog.isVisible():
                dialog.reject()

    QTimer.singleShot(0, interact)
    button.click()
    if errors:
        raise errors[0]


def set_input(parent, name, value) -> None:
    parent.findChild(QLineEdit, name).setText(str(value))


def fill_editor(
    editor: TaskDialog, name: str, seed: str, rules: ExtractionRules, *, pages: int = 2, interval: int = 1000,
) -> None:
    for key, value in (
        ("name", name), ("seed_url", seed), ("max_pages", pages), ("request_interval_ms", interval),
        ("timeout_ms", 8000), ("max_retries", 0),
    ):
        set_input(editor, key, value)
    if rules.fields:
        editor.mode.setCurrentIndex(1)
        for _ in rules.fields[1:]:
            editor.field_editor.add.click()
        for row, spec in zip(editor.field_editor.findChildren(QWidget, "customField"), rules.fields, strict=True):
            row.name.setText(spec.name)
            row.selector.setText(spec.selector)
            if spec.attribute is not None:
                row.kind.setCurrentIndex(1)
                row.attribute.setText(spec.attribute)
    for key in ("title_selector", "author_selector", "summary_selector", "keywords_selector", "published_selector"):
        if value := getattr(rules, key):
            editor.advanced.setChecked(True)
            set_input(editor, key, value)
    for key in ("record_selector", "page_selector", "link_selector"):
        if value := getattr(rules, key):
            editor.professional.setChecked(True)
            set_input(editor, key, value)


class V13DesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_theme(cls.app)

    def setUp(self) -> None:
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.db = Database(self.folder / "gui-v3.db")
        self.db.initialize()
        self.tasks = TaskService(self.db)

    def window(self) -> MainWindow:
        window = MainWindow(self.tasks, self.db.path, mode="LOCAL_DEMO", visual_test=True)
        window.show()
        wait_for(lambda: not window.queries.busy, "启动数据库列表")
        self.addCleanup(close_window, window)
        return window

    def test_templates_fill_only_rules_and_copy_without_sharing_edits(self) -> None:
        rules = ExtractionRules(fields=(FieldRule("已有字段", ".label"),), record_selector=".entry")
        source = self.tasks.create_task(TaskDraft("模板来源", "https://example.org/source"), rules=rules)
        window = self.window()

        def edit(editor: TaskDialog) -> None:
            set_input(editor, "name", "独立任务")
            set_input(editor, "seed_url", "https://example.org/target")
            set_input(editor, "request_interval_ms", 3500)
            actions = {item.text(): item for item in editor.templates.menu().actions()}
            actions["示例 · 列表多条记录"].trigger()
            self.assertEqual(editor.field_editor.rules()[1].attribute, "href")
            self.assertEqual(editor.findChild(QLineEdit, "record_selector").text(), ".item")
            saved_json = self.folder / "existing.json"
            saved_json.write_text('{"title_selector":"h1","page_selector":"["}', encoding="utf-8")
            with patch.object(QFileDialog, "getOpenFileName", return_value=(str(saved_json), "")):
                actions["载入 JSON 文件"].trigger()
                self.assertIn("页面收录条件", editor._save_error.text())
                self.assertTrue(editor.mode.currentData())
                saved_json.write_text('{"title_selector":".headline"}', encoding="utf-8")
                actions["载入 JSON 文件"].trigger()
                self.assertFalse(editor.mode.currentData())
                self.assertEqual(editor.findChild(QLineEdit, "title_selector").text(), ".headline")
            with patch.object(QInputDialog, "getItem", return_value=(f"模板来源 · #{source}", True)):
                actions["从已有任务复制"].trigger()
            self.assertEqual(editor.field_editor.rules(), rules.fields)
            editor.save.click()
            self.assertFalse(editor.isVisible())

        in_modal(window.page.new, TaskDialog, edit)
        target = self.tasks.list_tasks("独立任务").items[0]
        self.assertEqual((target.draft.seed_url, target.draft.request_interval_ms), ("https://example.org/target", 3500))
        self.assertNotEqual(target.draft.rule_id, self.tasks.get_task(source).draft.rule_id)
        self.tasks.update_task(source, self.tasks.get_task(source).draft, rules=ExtractionRules(title_selector="h2"))
        self.assertEqual(self.tasks.get_task_with_rules(target.id)[1], rules)

    def test_custom_preview_paginated_snapshot_details_and_filtered_csv(self) -> None:
        rules = ExtractionRules(
            fields=(FieldRule("名称", "h2"), FieldRule("编号", ":scope", "data-id")),
            record_selector=".entry", page_selector="main", link_selector="a.next",
        )
        entries = "".join(f'<article class="entry" data-id="id{i}"><h2>条目 {i:02}</h2></article>' for i in range(28))
        page = html(f'<main>{entries}<article class="entry"></article><a class="next" href="/p.pdf">PDF</a></main>')
        routes = {
            "/list": page, "/try": Reply(body=page.body, delay=0.3),
            "/robots.txt": robots("User-agent: *\nDisallow: /secret"),
        }
        window = self.window()
        previewed = []
        with site(routes) as server:
            def preview(dialog: RulePreview) -> None:
                set_input(dialog, "previewUrl", server.origin + "/try")
                dialog.run.click()
                ticks = []
                QTimer.singleShot(15, lambda: ticks.append(window.controller.previewing))
                with self.assertRaisesRegex(RuntimeError, "仍在结束"):
                    window.controller.preview(dialog._snapshot, server.origin + "/try")
                window.controller.start(1)
                wait_for(lambda: not window.controller.previewing, "预览完成")
                self.assertEqual(ticks, [True])
                self.assertIn("候选 29 · 提取 28", dialog.status.text())
                self.assertEqual(dialog.table.item(0, 1).text(), "id0")
                previewed.extend(record.fields for record in dialog._rows)
                self.assertEqual(self.tasks.list_tasks().total, 0)
                self.assertFalse(window.controller.busy)
                self.assertEqual(server.paths, ["/robots.txt", "/try"])

            def edit(editor: TaskDialog) -> None:
                fill_editor(editor, "多条项目", server.origin + "/list", rules)
                editor.field_editor.add.click()
                row = editor.field_editor.findChildren(QWidget, "customField")[-1]
                row.remove.click()
                in_modal(editor.preview, RulePreview, preview)
                editor.save.click()
                self.assertFalse(editor.isVisible())

            in_modal(window.page.new, TaskDialog, edit)
            task = self.tasks.list_tasks().items[0]
            self.assertEqual(self.tasks.get_task_with_rules(task.id)[1], rules)
            reports = []
            window.controller.finished.connect(reports.append)
            window.controller.start(task.id)
            wait_for(lambda: bool(reports), "采集结束")
            report = reports[0]
            self.assertEqual(report.stats.record_rows, 28)
            self.assertEqual(report.stats.pdf_links, 1)
            stored = ResultService(self.db).list_records(report.run_id).items
            self.assertEqual([record.data.fields for record in stored], previewed)
            self.assertEqual(server.paths, ["/robots.txt", "/try", "/robots.txt", "/list"])
            self.assertGreaterEqual(server.visits[2].time - server.visits[1].time, 0.98)
        self.tasks.update_task(task.id, task.draft, rules=ExtractionRules(fields=(FieldRule("新列", "h3"),)))
        window.show_page("data", task.id, report.run_id)
        data = window.data
        wait_for(lambda: data.articles.rowCount() == 25, "历史首屏")
        self.assertEqual([data.articles.horizontalHeaderItem(i).text() for i in range(3)], ["名称", "编号", "来源网址"])
        self.assertFalse(data.after.isVisible())
        data.pager.next.click()
        wait_for(lambda: data.articles.rowCount() == 3, "第二页")
        self.assertEqual(data.articles.item(0, 1).text(), "id25")
        data.keyword.setText("id27")
        self.assertFalse(data.export.isEnabled())
        data.keyword.returnPressed.emit()
        wait_for(lambda: data.articles.rowCount() == 1, "按编号过滤")
        data.articles.selectRow(0)
        in_modal(data.details, RecordDialog, lambda detail: self.assertIn(
            "编号\nid27", detail.findChild(QPlainTextEdit).toPlainText(),
        ))
        output = self.folder / "filtered.csv"
        with patch.object(QFileDialog, "getSaveFileName", return_value=(str(output), "")):
            data.export.click()
            wait_for(lambda: output.is_file() and not data._exporting, "导出")
        with output.open(encoding="utf-8-sig", newline="") as file:
            self.assertEqual(list(csv.reader(file)), [["名称", "编号", "source_url"],
                             ["条目 27", "id27", server.origin + "/list"]])
        data.tabs.setCurrentIndex(1)
        wait_for(lambda: data.pdfs.rowCount() == 1, "PDF")

    def test_preview_distinguishes_zero_matches_from_invalid_selector(self) -> None:
        window = self.window()
        rules = ExtractionRules(fields=(FieldRule("名称", "h2"),), record_selector=".entry")
        with site({"/list": html('<main><div class="entry"><p>无标题字段</p></div></main>')}) as server:
            for changed, text in (
                (dict(link_selector="["), "链接发现选择器的 CSS 选择器无效"),
                (dict(page_selector=".missing"), "页面未命中收录条件。候选 0 · 提取 0"),
                (dict(record_selector=".missing"), "重复记录容器未匹配。候选 0 · 提取 0"),
                ({}, "已找到候选，字段均未提取到值。候选 1 · 提取 0"),
            ):
                with self.subTest(text=text):
                    draft = TaskDraft("", server.origin + "/list", request_interval_ms=1000)
                    snapshot = preview_snapshot(draft, replace(rules, **changed))
                    preview = RulePreview(window.controller, snapshot, window)
                    preview.show()
                    try:
                        preview.run.click()
                        wait_for(lambda: preview.run.isEnabled(), "预览反馈")
                        self.assertIn(text, preview.status.text())
                        self.assertEqual(preview.table.rowCount(), 0)
                        if changed.get("link_selector"):
                            self.assertEqual(server.paths, [])
                    finally:
                        preview.close()
            self.assertEqual(server.paths, ["/robots.txt", "/list"] * 3)

    def test_preview_respects_robots_scope_and_active_run(self) -> None:
        window = self.window()
        with site({"/robots.txt": robots("User-agent: *\nDisallow: /secret")}) as server:
            snapshot = preview_snapshot(TaskDraft("", server.origin + "/ok"), ExtractionRules())
            dialog = RulePreview(window.controller, snapshot, window)
            dialog.show()
            self.addCleanup(dialog.close)
            for url, code in (
                (server.origin + "/secret", "ROBOTS_DENIED"),
                ("http://localhost:43561/secret", "SCOPE_OR_IP_BLOCKED"),
            ):
                set_input(dialog, "previewUrl", url)
                dialog.run.click()
                wait_for(lambda: code in dialog.status.text(), code)
            self.assertEqual(server.paths, ["/robots.txt"])
            with self.db.transaction() as con:
                self.assertEqual(con.execute("SELECT COUNT(*) FROM task_runs").fetchone()[0], 0)
            task = self.tasks.create_task(TaskDraft("活动", server.origin + "/ok"))
            active = self.tasks.start_task(task)
            set_input(dialog, "previewUrl", server.origin + "/ok")
            dialog.run.click()
            wait_for(lambda: "活动采集" in dialog.status.text(), "活动期间预览受阻")
            self.assertEqual(server.paths, ["/robots.txt"])
            self.tasks.request_stop(active)

    def test_startup_upgrade_confirms_backups_and_opens_verified_copy(self) -> None:
        source, target = self.folder / "legacy.db", self.folder / "upgraded.db"
        with closing(sqlite3.connect(source)) as old:
            old.executescript(Path(__file__).with_name("schema_v2.sql").read_text(encoding="utf-8-sig"))
            old.execute("INSERT INTO tasks(name,seed_url) VALUES ('历史任务','https://example.org/')")
            old.commit()
        before = source.read_bytes()
        prompts = []
        timer = QTimer(interval=30)

        def confirm() -> None:
            dialog = self.app.activeModalWidget()
            if isinstance(dialog, QMessageBox):
                buttons = [item for item in dialog.buttons() if item.text() == "备份并升级"]
                if buttons:
                    prompts.append(dialog.informativeText())
                    buttons[0].click()

        timer.timeout.connect(confirm)
        timer.start()
        deadline = QTimer(singleShot=True, interval=8000)
        deadline.timeout.connect(lambda: self.app.activeModalWidget() and self.app.activeModalWidget().reject())
        deadline.start()
        with ExitStack() as owner, patch.object(QFileDialog, "getSaveFileName", return_value=(str(target), "")):
            try:
                migrated = _open_database(source, owner)
            finally:
                timer.stop()
                deadline.stop()
        self.assertEqual(migrated.path, target)
        self.assertEqual(len(prompts), 2)
        self.assertIn(str(target) + ".v2-backup", prompts[1])
        self.assertEqual(TaskService(migrated).list_tasks().items[0].draft.name, "历史任务")
        backup = target.with_name(target.name + ".v2-backup")
        self.assertEqual(source.read_bytes(), before)
        with backup.open("rb") as file:
            self.assertTrue(file.read(16).startswith(b"SQLite format 3"))
        with closing(sqlite3.connect(backup)) as old:
            self.assertEqual(old.execute("PRAGMA user_version").fetchone()[0], 2)
        failed_backup, failed_target = self.folder / "failed-backup.db", self.folder / "failed-v3.db"
        with self.assertRaises(FileExistsError):
            upgrade_copy(source, backup, failed_target)
        with application_session(source), self.assertRaises(DatabaseInUseError):
            upgrade_copy(source, failed_backup, failed_target)
        with patch("ui.database_upgrade.migrate_v2_copy", side_effect=sqlite3.IntegrityError("fixture")):
            with self.assertRaises(sqlite3.IntegrityError):
                upgrade_copy(source, failed_backup, failed_target)
        self.assertTrue(failed_backup.is_file())
        self.assertFalse(failed_target.exists())
        self.assertEqual(source.read_bytes(), before)
