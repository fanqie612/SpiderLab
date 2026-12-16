"""Run the desktop application with `python -m ui`."""

import argparse
from contextlib import ExitStack
from pathlib import Path
import sqlite3
import sys

from PySide6.QtCore import QSettings, QStandardPaths
from PySide6.QtWidgets import QApplication, QFileDialog, QMessageBox

from database.connection import Database, DatabaseVersionError
from database.runs import RunRepository
from database.session import DatabaseInUseError, application_session
from services.tasks import TaskService
from ui.database_upgrade import choose_upgrade
from ui.theme import apply_theme
from ui.visual_rules import prepare as prepare_visual_designer
from ui.window import MainWindow


def _open_database(path: Path, session: ExitStack) -> Database | None:
    while True:
        database = Database(path)
        try:
            with ExitStack() as attempt:
                database.path.parent.mkdir(parents=True, exist_ok=True)
                attempt.enter_context(application_session(database.path))
                database.initialize()
                RunRepository(database).recover_interrupted()
                session.callback(attempt.pop_all().close)
            return database
        except (DatabaseInUseError, DatabaseVersionError, OSError, sqlite3.Error) as exc:
            message = QMessageBox()
            message.setWindowTitle("无法打开任务数据库 · SpiderLab")
            message.setIcon(QMessageBox.Icon.Warning)
            message.setText("无法打开任务数据库。")
            message.setInformativeText(
                str(exc) if isinstance(exc, (DatabaseInUseError, DatabaseVersionError))
                else "请检查文件是否为有效的 SQLite 数据库，以及所在目录是否可写。"
            )
            message.setDetailedText(str(path))
            retry = message.addButton("重试", QMessageBox.ButtonRole.AcceptRole)
            upgrade = None
            if isinstance(exc, DatabaseVersionError) and exc.version == 2:
                upgrade = message.addButton("备份并升级", QMessageBox.ButtonRole.ActionRole)
            choose = message.addButton("选择其他路径", QMessageBox.ButtonRole.ActionRole)
            message.addButton("退出", QMessageBox.ButtonRole.RejectRole)
            message.exec()
            clicked = message.clickedButton()
            if clicked == retry:
                continue
            if upgrade is not None and clicked == upgrade:
                chosen = choose_upgrade(database.path)
                if chosen is not None:
                    path = chosen
                continue
            if clicked != choose:
                return None
            chosen, _ = QFileDialog.getSaveFileName(
                None, "选择任务数据库位置", str(path), "SQLite 数据库 (*.sqlite3 *.db)",
                options=QFileDialog.Option.DontConfirmOverwrite,
            )
            if chosen:
                path = Path(chosen)


def main() -> int:
    parser = argparse.ArgumentParser(description="SpiderLab 桌面任务管理")
    parser.add_argument("--db", type=Path, help="任务数据库路径")
    parser.add_argument("--local-demo", action="store_true", help="显式允许访问本机回环测试站")
    args = parser.parse_args()
    prepare_visual_designer()
    app = QApplication([sys.argv[0]])
    app.setApplicationName("SpiderLab")
    apply_theme(app)
    storage = QStandardPaths.writableLocation(QStandardPaths.StandardLocation.AppLocalDataLocation)
    preferences = QSettings("SpiderLab", "SpiderLab")
    default_path = Path(preferences.value("databasePath", str(Path(storage) / "spiderlab.sqlite3"), str))
    with ExitStack() as session:
        database = _open_database(args.db or default_path, session)
        if database is None:
            return 1
        if args.db is None and database.path != default_path:
            preferences.setValue("databasePath", str(database.path))
        mode = "LOCAL_DEMO" if args.local_demo else "NORMAL"
        window = MainWindow(TaskService(database), database.path, mode=mode)
        window.show()
        return app.exec()


if __name__ == "__main__":
    raise SystemExit(main())
