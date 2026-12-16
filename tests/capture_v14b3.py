"""Exercise visual selection, task persistence, crawl, data center and CSV on Windows."""

from dataclasses import asdict
import argparse
import csv
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PySide6.QtCore import Qt, qVersion
from PySide6.QtWidgets import QApplication, QPushButton

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from capture_v13b import capture, export_from_gui
from database.connection import Database
from database.runs import RunRepository
from gui_wait import close_window, wait_for
from http_fixture import html, site
from interfaces import ExtractionRules
from services.results import ResultService
from services.tasks import TaskService
from test_gui_v13b import fill_editor, in_modal, set_input
from ui.rule_preview import RulePreview
from ui.task_dialog import TaskDialog
from ui.theme import apply_theme
from ui.visual_rules import prepare
from ui.window import MainWindow
from visual_tools import choose_fields, pick_element


CATALOG = ROOT / "tests" / "fixtures" / "visual_catalog.html"
LOCAL_FIELDS = (("名称", "article h2 a", None), ("年份", "article .year", None), ("封面", "article img", "src"))


def task_action(window, key, caption):
    return next((entry for entry in window.page.findChildren(QPushButton, key)
                 if entry.accessibleName() == caption and entry.isVisible()), None)


def run_case(window, database, out, key, name, url, fields, container, expected, first) -> dict:
    from ui.visual_rules.dialog import VisualDesigner

    observed = {}
    designed_rows = ()
    preview_rows = ()

    def design(dialog: VisualDesigner) -> None:
        nonlocal designed_rows
        dialog.load_button.click()
        wait_for(lambda: dialog.apply.isEnabled() or (dialog.load_button.isEnabled() and dialog.view is None),
                 "读取实际网页", timeout=33)
        assert dialog.apply.isEnabled(), dialog.status.text()
        choose_fields(dialog, fields)
        assert dialog.editor.container.text() == container
        pick_element(dialog, "li.next a")
        dialog.editor.link_button.click()
        checked = dialog.editor.verify()
        assert checked is not None
        designed_rows = tuple(dict(row.fields) for row in checked.result.records)
        assert len(designed_rows) == expected and designed_rows[0] == first, designed_rows[:1]
        observed["link_targets"] = checked.result.html_links
        observed["source"] = dialog.view.snapshot.response.requested_url
        assert len(checked.result.html_links) == 1 and checked.links.count == 1
        if key == "books":
            assert checked.result.html_links[0].endswith("/mystery_3/page-2.html")
            pick_element(dialog, fields[0][1])
            capture(dialog, out / "designer.png")
            dialog.resize(705, 476)
            capture(dialog, out / "designer-compact.png")
        if key == "quotes":
            assert checked.result.html_links == ("https://quotes.toscrape.com/page/2/",)
        dialog.apply.click()

    def compare_preview(dialog: RulePreview) -> None:
        nonlocal preview_rows
        dialog.run.click()
        wait_for(lambda: dialog.run.isEnabled(), "普通预览完成", timeout=25)
        assert dialog.table.rowCount() == expected, dialog.status.text()
        preview_rows = tuple(dict(row.fields) for row in dialog._rows)
        assert preview_rows == designed_rows

    def enter(editor: TaskDialog) -> None:
        fill_editor(editor, name, url, ExtractionRules(), pages=1, interval=2000)
        set_input(editor, "timeout_ms", 15_000)
        editor.mode.setCurrentIndex(1)
        before = editor._draft_configuration()
        if key == "books":
            editor.scroll.ensureWidgetVisible(editor.visual, 0, 35)
            capture(editor, out / "new-task.png")
        in_modal(editor.visual, VisualDesigner, design)
        assert editor._draft_configuration() == before
        rules = editor._configuration()[1]
        assert rules.record_selector == container and len(rules.fields) == len(fields)
        assert rules.link_selector == "li.next > a"
        if key == "local":
            bar = editor.scroll.verticalScrollBar()
            bar.setValue(bar.maximum())
            capture(editor, out / "rules-applied.png")
        if key == "local":
            in_modal(editor.preview, RulePreview, compare_preview)
        editor.save.click()
        assert not editor.isVisible(), editor._save_error.text()

    window.show_page("tasks")
    in_modal(window.page.new, TaskDialog, enter)
    task = TaskService(database).list_tasks(name).items[0]
    wait_for(lambda: task_action(window, "startTask", f"启动任务 {name}"), "正式任务出现在列表")
    reports = []
    window.controller.finished.connect(reports.append)
    try:
        task_action(window, "startTask", f"启动任务 {name}").click()
        wait_for(lambda: reports, "正式采集结束", timeout=35)
    finally:
        window.controller.finished.disconnect(reports.append)
    report = reports[0]
    results = ResultService(database)
    if report is None or report.status != "COMPLETED" or report.stats.record_rows != expected:
        if report is not None:
            print([(item.event_code, item.message) for item in results.list_logs(report.run_id).items])
        raise AssertionError(report)
    assert report.stats.fetched == 1
    rows = results.list_records(report.run_id, limit=30).items
    actual = tuple(dict(row.data.fields) for row in rows)
    assert actual == designed_rows
    if key == "local":
        assert actual == preview_rows
        assert [row["年份"] for row in actual] == ["1934", "1942", None]
    window.show_page("data", task.id, report.run_id)
    data = window.data
    wait_for(lambda: data.articles.rowCount() == expected and data.export.isEnabled(), "数据中心记录")

    destination = out / f"{key}.csv"
    assert export_from_gui(data, destination) == expected
    capture(window, out / f"{key}-data.png")
    with destination.open(encoding="utf-8-sig", newline="") as file:
        csv_rows = tuple(csv.DictReader(file))
    assert csv_rows == tuple({**{key: value or "" for key, value in row.data.fields.items()},
                              "source_url": row.data.source_url} for row in rows)
    print(f"{key}: {report.stats.fetched} page, {len(actual)} records, {len(csv_rows)} CSV rows", flush=True)
    return {
        **observed, "report": asdict(report), "rules": asdict(RunRepository(database).get_snapshot(report.run_id).rules),
        "visual_preview_matches_collection": True, "manual_preview_matches": True if key == "local" else None,
        "csv_matches": True, "first_record": {name: value[:65] if value else value for name, value in actual[0].items()},
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--local-only", action="store_true")
    args = parser.parse_args()
    out = args.out.resolve()
    out.mkdir(parents=True, exist_ok=True)
    assert prepare(), "WebEngine 组件不可用"
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    app = QApplication([])
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    evidence = {"qt": qVersion(), "platform": app.platformName()}

    with TemporaryDirectory() as folder:
        database = Database(Path(folder) / "visual-acceptance.sqlite3")
        database.initialize()
        tasks = TaskService(database)
        if not args.local_only:
            public = MainWindow(tasks, database.path, visual_test=True)
            public.show()
            try:
                wait_for(lambda: not public.queries.busy, "启动公网验收窗口")
                evidence["books"] = run_case(
                    public, database, out, "books", "图书目录",
                    "https://books.toscrape.com/catalogue/category/books/mystery_3/index.html",
                    (("书名", "article h3 a", "title"), ("价格", ".price_color", None)),
                    "article.product_pod", 20, {"书名": "Sharp Objects", "价格": "£47.82"},
                )
                evidence["quotes"] = run_case(
                    public, database, out, "quotes", "名言列表", "https://quotes.toscrape.com/",
                    (("名言", ".quote .text", None), ("作者", ".quote .author", None)),
                    "div.quote", 10, {"作者": "Albert Einstein",
                                       "名言": "“The world as we have created it is a process of our thinking. It cannot be changed without changing our thinking.”"},
                )
            finally:
                close_window(public)
        local = MainWindow(tasks, database.path, mode="LOCAL_DEMO", visual_test=True)
        local.show()
        try:
            with site({"/catalog": html(CATALOG.read_text(encoding="utf-8"))}) as server:
                evidence["local"] = run_case(
                    local, database, out, "local", "地方志记录", server.origin + "/catalog",
                    LOCAL_FIELDS, "article.entry", 3, {"名称": "河道水文记录", "年份": "1934", "封面": "/covers/river.png"},
                )
                evidence["local"]["requests"] = server.paths
                assert server.paths == ["/robots.txt", "/catalog"] * 3, server.paths
        finally:
            close_window(local)
        with database.transaction() as connection:
            assert connection.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
            assert not connection.execute("PRAGMA foreign_key_check").fetchall()
    (out / "verification.json").write_text(json.dumps(evidence, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


if __name__ == "__main__":
    main()
