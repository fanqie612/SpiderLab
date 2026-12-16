"""Capture V1.4-C on the six-URL fixture and the visual catalog."""

from dataclasses import asdict
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.parse import urlsplit

from PySide6.QtCore import Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QPushButton, QScrollArea

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capture_v13b import capture
from capture_v14b3 import CATALOG, LOCAL_FIELDS
from database.connection import Database
from gui_wait import close_window, wait_for
from http_fixture import article_site, html, site
from interfaces import ExtractionRules, TaskDraft
from services.tasks import TaskService
from test_analysis import start_experiment_run, visit_paths
from test_gui_v13b import fill_editor, in_modal
from ui.task_dialog import TaskDialog
from ui.theme import apply_theme
from ui.visual_rules import prepare
from ui.window import MainWindow
from visual_tools import choose_fields, pick_element, read_js


def main(out: Path) -> None:
    assert prepare()
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    out.mkdir(parents=True, exist_ok=True)
    routes = article_site()
    routes["/catalog"] = html(CATALOG.read_text(encoding="utf-8"))
    with TemporaryDirectory() as folder, site(routes) as server:
        database = Database(Path(folder) / "visual-acceptance.sqlite3")
        database.initialize()
        tasks = TaskService(database)
        runs = {}
        log = {}
        for strategy, paths in (("BFS", ("/A", "/B", "/C", "/D", "/E", "/F")),
                                ("DFS", ("/A", "/B", "/D", "/E", "/C", "/F"))):
            offset = len(server.paths)
            run = start_experiment_run(tasks, database, server.origin, strategy)
            requests = server.paths[offset:]
            assert tuple(requests) == ("/robots.txt", *paths) and visit_paths(run) == paths
            stats = run.report.stats
            assert (stats.fetched, stats.failed, stats.skipped, stats.record_rows, stats.pdf_links) == (6, 0, 0, 2, 1)
            runs[strategy] = run
            log[strategy] = {
                "http_paths": requests, "visit_paths": paths, "report": asdict(run.report),
                "seconds": run.seconds,
                "root_child_discovery": {urlsplit(node.url).path: node.discovery_order
                                         for node in run.nodes if node.depth == 1},
            }

        window = MainWindow(tasks, database.path, mode="LOCAL_DEMO", visual_test=True)
        window.resize(1140, 650)
        window.show()
        try:
            visit_count = len(server.paths)
            bfs, dfs = runs.values()
            window.show_page("runs", bfs.report.task_id, bfs.report.run_id)
            wait_for(lambda: window.monitor.analysis_button.isEnabled(), "运行详情可用")
            capture(window, out / "run-details.png")
            window.monitor.log_table.selectRow(1)
            in_modal(window.monitor.log_details, QDialog, lambda details: capture(details, out / "log-details.png"))
            seed = bfs.snapshot.seed_url
            window.monitor.copy.click()
            assert app.clipboard().text() == seed
            window.monitor.analysis_button.click()
            dialog = window.analysis
            tree = dialog.tree
            wait_for(lambda: tree.run is not None, "发现树")
            capture(dialog, out / "analysis-tree.png")
            tree.zoom.setValue(120)
            assert tree.canvas.transform().m11() == 1.2
            root = tree._items[bfs.nodes[0].id]
            tree.canvas.ensureVisible(root)
            pos = tree.canvas.mapFromScene(root.sceneBoundingRect().center())
            QTest.mouseClick(tree.canvas.viewport(), Qt.MouseButton.LeftButton, pos=pos)
            assert "深度  0" in tree.details.toPlainText()
            tree.step.setValue(3)
            assert "访问序号  #3" in tree.details.toPlainText() and server.origin + "/C" in tree.details.toPlainText()
            capture(dialog, out / "analysis-replay.png")
            dialog.tabs.setCurrentIndex(1)
            comparison = dialog.comparison
            wait_for(lambda: comparison.picker.task.findData(dfs.report.task_id) != -1, "比较任务选择")
            comparison.picker.task.setCurrentIndex(comparison.picker.task.findData(dfs.report.task_id))
            wait_for(lambda: comparison.sequence.rowCount() == 6, "加载六网址访问序列")
            assert "采集配置一致" in comparison.note.text()
            capture(dialog, out / "analysis-comparison.png")
            mismatch = tasks.create_task(TaskDraft("差异提示验收", server.origin + "/A", max_depth=1))
            stopped = tasks.start_task(mismatch)
            tasks.request_stop(stopped)
            comparison.picker.load(mismatch, stopped)
            wait_for(lambda: "最大深度" in comparison.note.text(), "配置差异")
            dialog.reject()
            log["analysis"] = {"extra_http_requests": len(server.paths) - visit_count,
                               "zoom": 120, "replay_step": 3, "replay_path": "/C",
                               "node_details_and_configuration_difference_checked": True}
            assert len(server.paths) == visit_count

            window.show_page("data", bfs.report.task_id, bfs.report.run_id)
            wait_for(lambda: window.data.articles.rowCount() == 2, "真实结果")
            capture(window, out / "data-center.png")
            window.show_page("settings")
            next(btn for btn in window.settings.findChildren(QPushButton) if btn.text() == "复制路径").click()
            assert app.clipboard().text() == str(database.path)
            capture(window, out / "settings.png")

            from ui.visual_rules.dialog import VisualDesigner

            def inspect_designer(designer):
                designer.load_button.click()
                wait_for(lambda: designer.apply.isEnabled(), "本地快照")
                choose_fields(designer, LOCAL_FIELDS)
                capture(designer, out / "designer.png")
                pick_element(designer, "li.next a")
                designer.editor.link_button.click()
                result = designer.editor.result
                assert result.records.rowCount() == 3 and result.records.item(2, 1).text() == "—"
                assert result.links.item(0, 1).text() == server.origin + "/edition/index-2.html"
                capture(designer, out / "validation.png")
                result.tabs.setCurrentIndex(1)
                capture(designer, out / "validation-links.png")
                result.tabs.setCurrentIndex(0)
                designer.resize(705, 476)
                wait_for(lambda: abs(read_js(designer.view, "innerWidth") - designer.view.width()) < 3,
                         "窄窗布局已就绪")
                scroll = result.findChild(QScrollArea).verticalScrollBar()
                scroll.setValue(scroll.maximum())
                capture(designer, out / "validation-narrow.png")
                designer.apply.click()

            def new(editor):
                fill_editor(editor, "资料目录", server.origin + "/catalog", ExtractionRules(), pages=1)
                editor.mode.setCurrentIndex(1)
                editor.scroll.ensureWidgetVisible(editor.visual, 0, 15)
                capture(editor, out / "new-task.png")
                in_modal(editor.visual, VisualDesigner, inspect_designer)
                assert editor.field_editor.rules()[1].name == "年份"
                editor.save.click()

            window.show_page("tasks")
            in_modal(window.page.new, TaskDialog, new)
            chosen = tasks.list_tasks("资料目录").items[0]
            def edit(editor):
                assert editor.field_editor.rules()[1].name == "年份"
                editor.scroll.verticalScrollBar().setValue(editor.scroll.verticalScrollBar().maximum())
                capture(editor, out / "edit-task.png")
            edit_button = next(b for b in window.page.table.findChildren(QPushButton, "editTask")
                               if b.accessibleName() == "编辑任务 资料目录")
            in_modal(edit_button, TaskDialog, edit)
            assert tasks.get_task(chosen.id).draft.name == "资料目录"
            log["review"] = {"visual_field_rows": 3, "data_center_rows": 2,
                             "database_path_copied": True, "dpi": window.devicePixelRatioF()}
        finally:
            close_window(window)
        with database.transaction() as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not connection.execute("PRAGMA foreign_key_check").fetchall()
    (out / "six-url-acceptance.json").write_text(json.dumps(log, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "evidence" / "v1.4-c")
