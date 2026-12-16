"""Exercise the desktop GUI on the two public sandboxes and a local article fixture."""

import csv
from dataclasses import asdict
import json
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory

from PySide6.QtCore import QTimer, Qt, qVersion
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QFileDialog, QLineEdit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database.connection import Database
from gui_wait import close_window, wait_for
from http_fixture import article_site, site
from interfaces import ExtractionRules, FieldRule
from services.results import ResultService
from services.tasks import TaskService
from test_gui_v13b import fill_editor, in_modal, set_input
from ui.rule_preview import RulePreview
from ui.task_dialog import TaskDialog
from ui.theme import apply_theme
from ui.window import MainWindow


def capture(window, path: Path) -> None:
    QTest.qWait(90)
    shot = window.grab()
    if not window.isVisible() or shot.isNull() or not shot.save(str(path)):
        raise RuntimeError(f"无法截图 {path.name}")
    print(f"CAPTURE {path.name} {shot.width()}x{shot.height()} DPR {window.devicePixelRatioF()}", flush=True)


def export_from_gui(data, path: Path) -> int:
    errors = []

    def choose() -> None:
        dialog = QApplication.activeModalWidget()
        try:
            if not isinstance(dialog, QFileDialog):
                raise AssertionError("未显示 CSV 文件对话框")
            dialog.setDirectory(str(path.parent))
            field = dialog.findChild(QLineEdit, "fileNameEdit")
            field.setText(path.name)
            dialog.accept()
        except Exception as error:
            errors.append(error)
            if dialog is not None:
                dialog.reject()

    QTimer.singleShot(0, choose)
    data.export.click()
    if errors:
        raise errors[0]
    wait_for(lambda: path.is_file() and not data._exporting, "导出 CSV")
    with path.open(encoding="utf-8-sig", newline="") as file:
        return len(list(csv.reader(file))) - 1


def run_case(window, db, out, key, name, seed, preview_url, rules, pages, expected):
    def inspect_preview(dialog: RulePreview) -> None:
        set_input(dialog, "previewUrl", preview_url)
        dialog.run.click()
        wait_for(lambda: dialog.run.isEnabled(), f"{key} 预览", timeout=28)
        print(f"PREVIEW {key} {dialog.status.text()}", flush=True)
        if dialog.table.rowCount() == 0:
            raise AssertionError(f"{key} 预览无数据：{dialog.status.text()}")
        if key == "books":
            capture(dialog, out / "rule-preview.png")

    def enter(editor: TaskDialog) -> None:
        fill_editor(editor, name, seed, rules, pages=pages, interval=2000)
        if key == "books":
            editor.resize(715, min(875, editor.screen().availableGeometry().height() - 50))
            editor.scroll.ensureWidgetVisible(editor.field_editor, 0, 30)
            capture(editor, out / "custom-task.png")
            bar = editor.scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
            capture(editor, out / "professional-rules.png")
        in_modal(editor.preview, RulePreview, inspect_preview)
        editor.save.click()
        if editor.isVisible():
            raise AssertionError(editor._save_error.text())

    window.show_page("tasks")
    in_modal(window.page.new, TaskDialog, enter)
    tasks = TaskService(db)
    task = tasks.list_tasks(name).items[0]
    reports = []
    window.controller.finished.connect(reports.append)
    try:
        window.controller.start(task.id)
        wait_for(lambda: bool(reports), f"{key} 采集完成", timeout=35)
    finally:
        window.controller.finished.disconnect(reports.append)
    report = reports[0]
    print(f"REPORT {key} {json.dumps(asdict(report), ensure_ascii=False)}", flush=True)
    results = ResultService(db)
    if report.stats.record_rows != expected or report.stats.fetched != pages:
        print("LOGS", [(entry.event_code, entry.message) for entry in results.list_logs(report.run_id).items])
        raise AssertionError(f"{key} 采集结果不符")

    window.show_page("data", task.id, report.run_id)
    data = window.data
    wait_for(lambda: data.articles.rowCount() == min(expected, 25), f"{key} 历史结果")
    if key == "books":
        capture(window, out / "books-data.png")
        window.resize(770, 545)
        capture(window, out / "compact-data.png")
        window.resize(1170, 730)
    elif key == "quotes":
        capture(window, out / "quotes-data.png")
    else:
        capture(window, out / "article-data.png")
        data.tabs.setCurrentIndex(1)
        wait_for(lambda: data.pdfs.rowCount() == 1, "学术测试页 PDF")
        data.tabs.setCurrentIndex(0)
        wait_for(lambda: data.articles.rowCount() == expected, "切回文章")
    with TemporaryDirectory() as exports:
        destination = Path(exports) / f"{key}.csv"
        total = export_from_gui(data, destination)
        shutil.copy2(destination, out / destination.name)
    if total != expected:
        raise AssertionError(f"{key} 导出行数不符")
    print(f"CSV {key} {total}", flush=True)


def main(out: Path) -> None:
    out.mkdir(parents=True, exist_ok=True)
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    print(f"Qt {qVersion()} platform={app.platformName()}", flush=True)

    books = ExtractionRules(
        fields=(FieldRule("书名", "h3 a", "title"), FieldRule("价格", ".price_color"),
                FieldRule("库存", ".instock"), FieldRule("详情链接", "h3 a", "href")),
        record_selector=".product_pod", page_selector=".product_pod", link_selector="li.next a",
    )
    quotes = ExtractionRules(
        fields=(FieldRule("名言", ".text"), FieldRule("作者", ".author"),
                FieldRule("首个标签", ".tag"), FieldRule("作者链接", "a[href^='/author/']", "href")),
        record_selector=".quote", page_selector=".quote", link_selector="li.next a",
    )
    with TemporaryDirectory() as folder:
        database = Database(Path(folder) / "acceptance.sqlite3")
        database.initialize()
        tasks = TaskService(database)
        public = MainWindow(tasks, database.path, visual_test=True)
        public.resize(1170, 730)
        public.show()
        try:
            wait_for(lambda: not public.queries.busy, "打开公网页面")
            run_case(public, database, out, "books", "图书目录", "https://books.toscrape.com/",
                     "https://books.toscrape.com/catalogue/page-2.html", books, 2, 40)
            run_case(public, database, out, "quotes", "名言列表", "https://quotes.toscrape.com/",
                     "https://quotes.toscrape.com/page/2/", quotes, 2, 20)
        finally:
            close_window(public)
        local = MainWindow(tasks, database.path, mode="LOCAL_DEMO", visual_test=True)
        local.resize(1170, 730)
        local.show()
        try:
            with site(article_site()) as server:
                run_case(local, database, out, "article", "学术文章", server.origin + "/B", server.origin + "/B",
                         ExtractionRules(author_selector=".display-author"), 1, 1)
                print("LOCAL_REQUESTS", server.paths, flush=True)
        finally:
            close_window(local)
        with database.transaction() as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not connection.execute("PRAGMA foreign_key_check").fetchall()


if __name__ == "__main__":
    main(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "evidence" / "v1.3-b")
