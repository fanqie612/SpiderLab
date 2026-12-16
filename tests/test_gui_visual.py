"""Run the designer through the real task form and preview work queue."""

from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PySide6.QtCore import QUrl
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox, QPlainTextEdit, QPushButton

from database.connection import Database
from database.runs import RunRepository
from gui_wait import close_window, wait_for
from http_fixture import Reply, html, robots, site
from interfaces import ExtractionRules, FieldRule, TaskDraft
from services.tasks import TaskService
from test_gui_v13b import fill_editor, in_modal, set_input
from ui.task_dialog import TaskDialog
from ui.theme import apply_theme
from ui.visual_rules import prepare
from ui.window import MainWindow
from visual_tools import blocked_navigation, choose_fields, pick_element, read_js


_WEBENGINE = prepare()
_CATALOG = Path(__file__).with_name("fixtures") / "visual_catalog.html"


def load(dialog) -> None:
    dialog.load_button.click()
    wait_for(lambda: dialog.apply.isEnabled() or (dialog.load_button.isEnabled() and dialog.view is None),
             "加载可视化快照")


class VisualDesktopTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])
        cls.app.setQuitOnLastWindowClosed(False)
        apply_theme(cls.app)

    def setUp(self) -> None:
        self.folder = Path(self.enterContext(TemporaryDirectory()))
        self.database = Database(self.folder / "visual.sqlite3")
        self.database.initialize()
        self.tasks = TaskService(self.database)

    def window(self, mode="LOCAL_DEMO"):
        window = MainWindow(self.tasks, self.database.path, mode=mode)
        window.show()
        wait_for(lambda: not window.queries.busy, "打开正式任务列表")
        self.addCleanup(close_window, window)
        return window

    def configure(self, editor, url):
        fill_editor(editor, "设计器测试", url, ExtractionRules())
        editor.mode.setCurrentIndex(1)

    def test_missing_webengine_leaves_manual_task_creation_available(self):
        window = self.window()

        def enter(editor):
            self.configure(editor, "https://example.org/")
            with patch("ui.task_dialog.visual_designer_available", return_value=False):
                editor.visual.click()
            self.assertIn("可继续手动配置", editor._save_error.text())
            set_input(editor, "fieldName", "标题")
            set_input(editor, "fieldCss", "h1")
            editor.save.click()

        in_modal(window.page.new, TaskDialog, enter)
        task = self.tasks.list_tasks().items[0]
        self.assertEqual(self.tasks.get_task_with_rules(task.id)[1].fields, (FieldRule("标题", "h1"),))

    def test_validation_samples_and_full_text_use_existing_extraction(self):
        from core.visual_recommendation import RuleDesigner
        from core.visual_snapshot import Snapshot
        from interfaces import FetchResult
        from ui.visual_rules.results import RuleResults

        text = "长文本核验" * 100
        items = f'<article><h2>{text}</h2><img></article>' * 13
        links = ''.join(f'<a href="/page/{index}">下一页</a>' for index in range(17))
        response = FetchResult("https://example.org/", 200, {}, (items + links).encode())
        rules = ExtractionRules(fields=(FieldRule("全文", "h2"), FieldRule("图片", "img", "alt")),
                                record_selector="article", link_selector="a")
        report = RuleDesigner(Snapshot(response)).verify(rules)
        pane = RuleResults()
        self.addCleanup(pane.close)
        pane.show()
        pane.show_report(report)
        self.assertIn("13 条", pane.summary.text())
        self.assertIn("12 / 13", pane.record_count.text())
        self.assertIn("15 / 17", pane.link_count.text())
        self.assertEqual(pane.statistics.item(1, 1).text(), "0")
        self.assertEqual(pane.statistics.item(1, 2).text(), "0")
        self.assertEqual(pane.records.rowCount(), 12)
        pane.records.selectRow(0)
        in_modal(pane.details, QDialog,
                 lambda dialog: self.assertIn(text, dialog.findChild(QPlainTextEdit).toPlainText()))
        in_modal(pane.raw, QDialog,
                 lambda dialog: self.assertIn(text, dialog.findChild(QPlainTextEdit).toPlainText()))

    @unittest.skipUnless(_WEBENGINE, "需要 requirements-visual.txt")
    def test_isolation_mapping_and_resource_release_in_production_designer(self):
        from ui.visual_rules.dialog import VisualDesigner

        window = self.window()
        document = _CATALOG.read_text(encoding="utf-8").replace(
            "</main>", '<iframe src="/frame-probe"></iframe><a href="/download-probe" download>附件</a></main>',
        )
        with site({"/catalog": html(document)}) as server:
            network = []
            resources = []

            def inspect(dialog):
                load(dialog)
                self.assertTrue(dialog.apply.isEnabled(), dialog.status.text())
                view = dialog.view
                self.assertTrue(view.profile.isOffTheRecord())
                self.assertIsNone(view.document.webChannel())
                self.assertNotIn(view.snapshot.node_id(".relocated"), view.mapped_ids)
                self.assertIn("已禁用选取", dialog.status.text())
                self.assertEqual(read_js(view, """document.querySelectorAll(
                    'script,iframe,form,img,link,base,[href],[src],[download]').length"""), 0)
                self.assertFalse(read_js(view, "document.body.dataset.siteScript || null"))
                downloads = []
                view.profile.downloadRequested.connect(lambda _: downloads.append(True))
                choose_fields(dialog, (("名称", "article h2 a", None), ("图片", "article img", "src")))
                pick = pick_element(dialog, "li.next a")
                self.assertEqual(pick.values["href"], "index-2.html")
                dialog.editor.link_button.click()
                check = dialog.editor.verify()
                self.assertEqual(check.result.records[0].fields, {"名称": "河道水文记录", "图片": "/covers/river.png"})
                self.assertEqual(check.result.html_links, (server.origin + "/edition/index-2.html",))
                pane = dialog.editor.result
                self.assertIn("实际提取 3 条", pane.summary.text())
                self.assertEqual(pane.statistics.item(0, 1).text(), "3")
                self.assertEqual(pane.records.item(0, 0).text(), "河道水文记录")
                self.assertEqual(pane.links.item(0, 1).text(), server.origin + "/edition/index-2.html")
                pick = pick_element(dialog, "a[download]")
                self.assertEqual(pick.values["href"], "/download-probe")
                self.assertEqual(read_js(view, "document.querySelectorAll('[data-sl-similar]').length"),
                                 len(view.mapped_ids.intersection(pick.visible_ids)))
                benign_file = self.folder / "browser-probe.html"
                benign_file.write_text("Local preview probe", encoding="utf-8")
                blocked_navigation(view, QUrl.fromLocalFile(str(benign_file)))
                blocked_navigation(view, QUrl(server.origin + "/browser-probe"))
                self.assertEqual(downloads, [])
                network.extend(server.paths)
                view.profile.destroyed.connect(lambda: resources.append("profile"))
                view.destroyed.connect(lambda: resources.append("view"))
                dialog.reject()

            def enter(editor):
                self.configure(editor, server.origin + "/catalog")
                before = editor.field_editor.rules()
                in_modal(editor.visual, VisualDesigner, inspect)
                self.assertEqual(editor.field_editor.rules(), before)
                self.assertEqual(self.tasks.list_tasks().total, 0)

            in_modal(window.page.new, TaskDialog, enter)
            wait_for(lambda: not window.controller.previewing and len(resources) == 2, "释放预览 WebEngine")
            self.assertEqual(network, ["/robots.txt", "/catalog"])
            self.assertEqual(server.paths, network)

    @unittest.skipUnless(_WEBENGINE, "需要 requirements-visual.txt")
    def test_edit_reads_rules_validates_replacement_and_retains_history(self):
        from ui.visual_rules.dialog import VisualDesigner

        window = self.window()
        document = _CATALOG.read_text(encoding="utf-8")
        with site({"/catalog": html(document)}) as server:
            draft = TaskDraft("保留历史", server.origin + "/catalog", max_pages=1,
                              request_interval_ms=1000, max_retries=0)
            old_rules = ExtractionRules(fields=(FieldRule("旧标题", "h2.title"),), record_selector="article.entry")
            task_id = self.tasks.create_task(draft, rules=old_rules)
            window.controller.start(task_id)
            wait_for(lambda: not window.controller.busy, "原始规则采集结束")
            prior_run = self.tasks.list_runs(task_id).items[0]
            self.assertEqual(prior_run.stats.record_rows, 3)
            window.show_page("tasks")
            wait_for(lambda: not window.queries.busy, "刷新已有任务列表")

            def inspect(dialog):
                self.assertEqual(dialog.editor.rules(), old_rules)
                load(dialog)
                self.assertTrue(dialog.apply.isEnabled(), dialog.status.text())
                pick_element(dialog, "article h2 a")
                dialog.editor.name.setText("旧标题")
                self.assertEqual(dialog.editor.add_button.text(), "更新同名字段")
                dialog.editor.add_button.click()
                self.assertEqual(dialog.editor.table.rowCount(), 1)
                self.assertIn("已更新同名字段", dialog.editor.status.text())
                dialog.editor.page.setText(".never-match")
                self.assertEqual(dialog.editor.verify().result.records, ())
                self.assertIn("仍可发现链接", dialog.editor.result.feedback.text())
                self.assertTrue(dialog.apply.isEnabled())
                dialog.editor.page.clear()
                dialog.editor.table.item(0, 0).setText("新标题")
                dialog.editor.table.item(0, 1).setText("h2[")
                dialog.apply.click()
                self.assertIn("CSS 选择器无效", dialog.editor.result.feedback.text())
                dialog.editor.table.item(0, 1).setText("h2.title")
                in_modal(dialog.apply, QMessageBox,
                         lambda confirm: confirm.button(QMessageBox.StandardButton.No).click())
                self.assertTrue(dialog.isVisible())
                self.assertIsNone(dialog.applied_rules)

                def renderer_failed(confirm):
                    dialog.view.failed.emit("测试预览进程退出")
                    confirm.button(QMessageBox.StandardButton.Yes).click()

                in_modal(dialog.apply, QMessageBox, renderer_failed)
                self.assertTrue(dialog.isVisible())
                self.assertIsNone(dialog.applied_rules)
                load(dialog)
                self.assertTrue(dialog.apply.isEnabled(), dialog.status.text())
                in_modal(dialog.apply, QMessageBox,
                         lambda confirm: confirm.button(QMessageBox.StandardButton.Yes).click())

            def enter(editor):
                before = editor._draft_configuration()
                in_modal(editor.visual, VisualDesigner, inspect)
                self.assertEqual(editor._draft_configuration(), before)
                self.assertEqual(self.tasks.get_task_with_rules(task_id)[1], old_rules)
                self.assertEqual(editor.field_editor.rules()[0].name, "新标题")
                editor.save.click()

            edit = window.page.findChild(QPushButton, "editTask")
            in_modal(edit, TaskDialog, enter)
            saved = self.tasks.get_task_with_rules(task_id)[1]
            self.assertEqual(saved.fields[0].name, "新标题")
            self.assertEqual(RunRepository(self.database).get_snapshot(prior_run.run_id).rules, old_rules)

    @unittest.skipUnless(_WEBENGINE, "需要 requirements-visual.txt")
    def test_stale_urls_scope_failure_and_closing_in_flight(self):
        from ui.visual_rules.dialog import VisualDesigner

        window = self.window()
        document = _CATALOG.read_text(encoding="utf-8")
        routes = {"/robots.txt": robots("User-agent: *\nDisallow: /blocked"),
                  "/catalog": html(document), "/slow": replace(html(document), delay=0.7)}
        with site(routes) as server:
            def inspect(dialog):
                set_input(dialog, "designerUrl", server.origin + "/blocked")
                load(dialog)
                self.assertIn("ROBOTS_DENIED", dialog.status.text())
                self.assertNotIn("/blocked", server.paths)
                set_input(dialog, "designerUrl", server.origin.replace("127.0.0.1", "localhost") + "/catalog")
                load(dialog)
                self.assertIn("SCOPE_OR_IP_BLOCKED", dialog.status.text())
                self.assertNotIn("/catalog", server.paths)

                set_input(dialog, "designerUrl", server.origin + "/slow")
                dialog.load_button.click()
                wait_for(lambda: "/slow" in server.paths, "等待网络进入慢请求")
                set_input(dialog, "designerUrl", server.origin + "/missing")
                wait_for(lambda: not window.controller.previewing, "旧快照取消")
                self.assertIsNone(dialog.view)
                self.assertFalse(dialog.apply.isEnabled())
                load(dialog)
                self.assertIn("HTTP_CLIENT_ERROR", dialog.status.text())
                self.assertIsNone(dialog.view)

                set_input(dialog, "designerUrl", server.origin + "/catalog")
                load(dialog)
                self.assertTrue(dialog.apply.isEnabled(), dialog.status.text())
                self.assertTrue(dialog.view.snapshot.response.requested_url.endswith("/catalog"))
                set_input(dialog, "designerUrl", server.origin + "/slow")
                self.assertFalse(dialog.apply.isEnabled())
                dialog.load_button.click()
                wait_for(lambda: server.paths.count("/slow") == 2, "关闭前确认请求在途")
                dialog.cancel.click()

            def enter(editor):
                self.configure(editor, server.origin + "/catalog")
                in_modal(editor.visual, VisualDesigner, inspect)
                self.assertEqual(editor.field_editor.rules(), (FieldRule("", ""),))

            in_modal(window.page.new, TaskDialog, enter)
            wait_for(lambda: not window.controller.previewing and not window.queries.busy, "后台取消并归还互斥")
            self.assertEqual(self.tasks.list_tasks().total, 0)

    @unittest.skipUnless(_WEBENGINE, "需要 requirements-visual.txt")
    def test_normal_mode_refuses_loopback_and_browser_init_error_is_recoverable(self):
        from ui.visual_rules.dialog import VisualDesigner

        with site({"/catalog": html(_CATALOG.read_text(encoding="utf-8"))}) as server:
            normal = self.window("NORMAL")

            def refused(dialog):
                load(dialog)
                self.assertIn("SCOPE_OR_IP_BLOCKED", dialog.status.text())
                self.assertEqual(server.paths, [])

            def enter_normal(editor):
                self.configure(editor, server.origin + "/catalog")
                in_modal(editor.visual, VisualDesigner, refused)

            in_modal(normal.page.new, TaskDialog, enter_normal)
            local = self.window()

            def broken(dialog):
                with (patch("ui.visual_rules.dialog.SnapshotView", side_effect=RuntimeError("test init")),
                      self.assertLogs("ui.visual_rules.dialog", "ERROR")):
                    load(dialog)
                self.assertFalse(dialog.apply.isEnabled())
                self.assertIn("返回任务表单继续手动配置", dialog.status.text())

            def enter_local(editor):
                self.configure(editor, server.origin + "/catalog")
                in_modal(editor.visual, VisualDesigner, broken)
                editor._load_rules(ExtractionRules(fields=(FieldRule("手动标题", "h1"),)), "手动配置")
                editor.save.click()

            in_modal(local.page.new, TaskDialog, enter_local)
            self.assertEqual(self.tasks.list_tasks().total, 1)
