"""Capture the real desktop widgets using isolated, disposable visual-test databases."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory

from PySide6.QtCore import qVersion
from PySide6.QtGui import QFontDatabase
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))

from database.connection import Database
from interfaces import TaskDraft
from services.tasks import TaskService
from ui.task_dialog import TaskDialog
from ui.theme import apply_theme
from ui.window import MainWindow


def capture(out: Path) -> None:
    app = QApplication([])
    app.setApplicationName("SpiderLab")
    apply_theme(app)
    out.mkdir(parents=True, exist_ok=True)
    screen = app.primaryScreen()
    print(f"Qt {qVersion()} platform={app.platformName()} dpr={screen.devicePixelRatio()} "
          f"screen={screen.size().width()}x{screen.size().height()}")
    print(f"字体 {app.font().families()} YaHei UI={QFontDatabase.hasFamily('Microsoft YaHei UI')}")

    def save(widget, name: str) -> None:
        QTest.qWait(180)
        rendered = widget.grab()
        if not widget.isVisible() or rendered.isNull() or not rendered.save(str(out / name)):
            raise RuntimeError(f"无法捕获 {name}")
        print(f"{name} {widget.width()}x{widget.height()} logical, "
              f"{rendered.width()}x{rendered.height()} PNG")

    with TemporaryDirectory(prefix="spiderlab-visual-") as directory:
        temporary = Path(directory)
        empty_db = Database(temporary / "empty-visual-test.sqlite3")
        empty_db.initialize()
        empty = MainWindow(TaskService(empty_db), empty_db.path, visual_test=True)
        empty.show()
        save(empty, "empty.png")
        empty.close()

        sample_db = Database(temporary / "tasks-visual-test.sqlite3")
        sample_db.initialize()
        tasks = TaskService(sample_db)
        for name, url, strategy, max_pages in (
            ("专题资料链接整理", "https://example.org/topics/", "DFS", 35),
            ("公开政策解读与参考资料目录的长期整理任务", "https://example.net/reading/references/", "BFS", 80),
            ("高校讲座公告", "https://example.edu/events/", "BFS", 30),
            ("公开期刊目录索引", "https://example.org/journals/", "DFS", 120),
            ("公开文章资料采集", "https://example.com/articles/", "BFS", 50),
        ):
            task_id = tasks.create_task(TaskDraft(name, url, strategy, max_pages=max_pages))
            if name == "公开期刊目录索引":
                tasks.request_stop(tasks.start_task(task_id))
        window = MainWindow(tasks, sample_db.path, visual_test=True)
        window.show()
        save(window, "tasks.png")

        editor = TaskDialog(tasks, window)
        editor.show()
        save(editor, "new-task.png")
        editor.advanced.click()
        tall_height = min(810, screen.availableGeometry().height() - 72)
        editor.resize(editor.width(), tall_height)
        save(editor, "css-fields.png")
        editor.close()
        window.resize(760, 532)
        save(window, "compact.png")
        window.close()


if __name__ == "__main__":
    capture(Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "evidence" / "m4-a")
