"""Capture four live Windows workspaces while completing a loopback crawl through Qt."""

from contextlib import ExitStack
from dataclasses import asdict, replace
import csv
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

from gui_wait import close_window, wait_for
from http_fixture import site
from services.results import ResultService
from services.tasks import TaskService
from test_gui_workflow import click, create_from_gui, task_action, workflow_routes
from ui.__main__ import _open_database
from ui.theme import apply_theme
from ui.window import MainWindow


def capture(out: Path) -> None:
    QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontUseNativeDialogs)
    app = QApplication([])
    app.setApplicationName("SpiderLab")
    app.setQuitOnLastWindowClosed(False)
    apply_theme(app)
    out.mkdir(parents=True, exist_ok=True)

    def save(window, filename: str) -> None:
        QTest.qWait(120)
        shot = window.grab()
        if not window.isVisible() or shot.isNull() or not shot.save(str(out / filename)):
            raise RuntimeError(f"无法截图 {filename}")
        print(f"{filename} {window.width()}x{window.height()} logical, {shot.width()}x{shot.height()} PNG")

    with TemporaryDirectory(prefix="visual-", dir=out) as work:
        folder = Path(work)
        exported = folder / "filtered-articles.csv"
        with ExitStack() as owner:
            db = _open_database(folder / "visual-test.sqlite3", owner)
            tasks, results = TaskService(db), ResultService(db)
            window = MainWindow(tasks, db.path, visual_test=True, mode="LOCAL_DEMO")
            owner.callback(close_window, window)
            window.show()
            print(f"Qt {qVersion()} platform={app.platformName()} dpr={window.devicePixelRatioF()}")
            routes = workflow_routes()
            routes["/C"] = replace(routes["/C"], delay=1.7)
            with site(routes) as server:
                create_from_gui(window, "公开期刊目录索引", server.origin + "/B")
                create_from_gui(window, "公开文章资料采集", server.origin + "/A", css=True)
                report = []
                window.controller.finished.connect(report.append)
                click(task_action(window, "startTask"))
                wait_for(lambda: "/C" in server.paths, "当前采集网址")
                wait_for(lambda: window.monitor.badge.text() == "运行中", "运行详情")
                wait_for(lambda: window.monitor.metrics["attempted"].text() == "3", "第三个页面的实时统计")
                save(window, "monitor.png")
                wait_for(lambda: report, "采集正常结束")
                completed = report[0]
                assert completed.finish_reason == "QUEUE_EMPTY"
                assert server.paths == ["/robots.txt", "/A", "/B", "/C", "/D", "/E", "/F"]
                print("HTTP_REQUESTS", json.dumps(server.paths))

            click(window.nav["tasks"])
            save(window, "tasks.png")
            click(task_action(window, "taskHistory"))
            wait_for(lambda: window.monitor.report and window.monitor.report.finish_reason == "QUEUE_EMPTY", "历史运行")
            click(window.monitor.results_button)
            wait_for(lambda: window.data.articles.rowCount() == 2, "文章结果")
            window.data.tabs.setCurrentIndex(1)
            wait_for(lambda: window.data.pdfs.rowCount() == 1, "PDF 标签页")
            window.data.tabs.setCurrentIndex(0)
            wait_for(lambda: window.data.articles.rowCount() == 2, "文章标签页")
            window.data.articles.selectRow(0)
            save(window, "data.png")

            window.data.keyword.setText("城市")
            window.data.keyword.returnPressed.emit()
            wait_for(lambda: window.data.articles.rowCount() == 1, "筛选条目")

            def choose_export() -> None:
                dialog = app.activeModalWidget()
                if isinstance(dialog, QFileDialog):
                    dialog.findChild(QLineEdit, "fileNameEdit").setText(str(exported))
                    dialog.accept()

            QTimer.singleShot(150, choose_export)
            click(window.data.export)
            wait_for(lambda: "已导出 1" in window.data.feedback.text(), "保存筛选 CSV")
            print("GUI_EXPORT", window.data.feedback.text())
            with exported.open(encoding="utf-8-sig", newline="") as stream:
                assert [item["title"] for item in csv.DictReader(stream)] == ["城市观测笔记"]
            click(window.nav["settings"])
            save(window, "settings.png")
            click(window.nav["data"])
            window.resize(760, 532)
            wait_for(lambda: window.data.articles.rowCount() == 1, "窄窗口数据中心")
            save(window, "compact.png")

            print("REPORT", json.dumps(asdict(completed), ensure_ascii=False))
            for entry in reversed(results.list_logs(completed.run_id).items):
                print(f"{entry.created_at} {entry.level} {entry.event_code} {entry.message}")
            print("CSV_CONTENT")
            print(exported.read_text(encoding="utf-8-sig"), end="")
        shutil.copy2(db.path, out / "visual-test.sqlite3")
        shutil.copy2(exported, out / "filtered-articles.csv")


if __name__ == "__main__":
    capture(Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "evidence" / "m4-b")
