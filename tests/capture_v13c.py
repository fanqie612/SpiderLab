"""Capture the Windows template, zero-match, detail and historical result flows."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capture_v13b import capture, export_from_gui
from database.connection import Database
from gui_wait import close_window, wait_for
from http_fixture import html, site
from interfaces import ExtractionRules, FieldRule
from services.tasks import TaskService
from test_gui_v13b import in_modal, set_input
from ui.data import RecordDialog
from ui.rule_preview import RulePreview
from ui.task_dialog import TaskDialog
from ui.theme import apply_theme
from ui.window import MainWindow


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    title = "城市观测档案与方法说明 " * 20
    listing = (
        f'<main><article class="item"><h2>{title}</h2><a class="details" href="/report">查看</a></article>'
        '<article class="item"><h2>水位观测样例</h2><a class="details" href="/water">查看</a></article></main>'
    )
    with TemporaryDirectory() as location, site({"/list": html(listing), "/empty": html("<main>空列表</main>")}) as server:
        database = Database(Path(location) / "v13c-visual.sqlite3")
        database.initialize()
        tasks = TaskService(database)
        window = MainWindow(tasks, database.path, visual_test=True, mode="LOCAL_DEMO")
        window.show()

        def preview(dialog: RulePreview) -> None:
            set_input(dialog, "previewUrl", server.origin + "/empty")
            dialog.run.click()
            wait_for(lambda: "重复记录容器未匹配" in dialog.status.text(), "零匹配提示")
            capture(dialog, out / "zero-match.png")
            set_input(dialog, "previewUrl", server.origin + "/list")
            dialog.run.click()
            wait_for(lambda: dialog.table.rowCount() == 2, "预览两条")
            errors = []

            def screenshot_detail() -> None:
                detail = QApplication.activeModalWidget()
                try:
                    if not isinstance(detail, RecordDialog):
                        raise AssertionError("未打开记录详情")
                    capture(detail, out / "preview-detail.png")
                except Exception as error:
                    errors.append(error)
                finally:
                    if detail is not None:
                        detail.reject()

            QTimer.singleShot(0, screenshot_detail)
            dialog.table.cellDoubleClicked.emit(0, 0)
            if errors:
                raise errors[0]

        def edit(editor: TaskDialog) -> None:
            set_input(editor, "name", "城市观测列表")
            set_input(editor, "seed_url", server.origin + "/list")
            set_input(editor, "max_pages", 1)
            set_input(editor, "request_interval_ms", 1000)
            example = next(action for action in editor.templates.menu().actions() if action.text() == "示例 · 列表多条记录")
            example.trigger()
            editor.resize(690, min(860, editor.screen().availableGeometry().height() - 50))
            capture(editor, out / "template-form.png")
            in_modal(editor.preview, RulePreview, preview)
            editor.save.click()
            if editor.isVisible():
                raise AssertionError(editor._save_error.text())

        try:
            in_modal(window.page.new, TaskDialog, edit)
            task = tasks.list_tasks().items[0]
            reports = []
            window.controller.finished.connect(reports.append)
            window.controller.start(task.id)
            wait_for(lambda: bool(reports), "运行完成")
            report = reports[0]
            if report.stats.record_rows != 2:
                raise AssertionError("正式采集与预览不同")
            tasks.update_task(task.id, task.draft, rules=ExtractionRules(fields=(FieldRule("后续规则", "h3"),)))
            window.resize(755, 545)
            window.show_page("data", task.id, report.run_id)
            wait_for(lambda: window.data.articles.rowCount() == 2, "历史结果")
            header = [window.data.articles.horizontalHeaderItem(i).text() for i in range(3)]
            if header != ["名称", "详情链接", "来源网址"]:
                raise AssertionError(header)
            capture(window, out / "history-compact.png")
            count = export_from_gui(window.data, Path(location) / "history.csv")
            if count != 2:
                raise AssertionError(count)
            print(f"历史运行 {report.run_id}，采集 {report.stats.record_rows} 条，CSV {count} 行，原列 {header}")
        finally:
            close_window(window)


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "evidence" / "v1.3-c")
