"""Offer a confirmed backup and verified v3 copy at desktop startup."""

from pathlib import Path

from PySide6.QtCore import QEventLoop, Qt
from PySide6.QtWidgets import QFileDialog, QMessageBox, QProgressDialog

from database.migrate import backup_v2, migrate_v2_copy
from database.session import application_session
from ui.worker import Queries


def upgrade_copy(source: Path, backup: Path, target: Path) -> Path:
    # The source is locked against other SpiderLab processes while taking its backup.
    if any(path.exists() for path in (backup, target)):
        raise FileExistsError("备份或升级副本已存在，请选择新的文件名。")
    with application_session(source), application_session(target):
        backup_v2(source, backup)
        return migrate_v2_copy(backup, target).path


def choose_upgrade(source: Path) -> Path | None:
    proposed = source.with_name(f"{source.stem}-v3.sqlite3")
    target_name, _ = QFileDialog.getSaveFileName(
        None, "选择升级副本位置", str(proposed), "SQLite 数据库 (*.sqlite3 *.db)",
        options=QFileDialog.Option.DontConfirmOverwrite,
    )
    if not target_name:
        return None
    target = Path(target_name).resolve()
    backup = target.with_name(f"{target.name}.v2-backup")
    confirmation = QMessageBox(
        QMessageBox.Icon.Question, "升级数据库 · SpiderLab",
        "将先备份版本 2 数据库，再创建并验证版本 3 副本。",
        QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
    )
    confirmation.setInformativeText(f"原库\n{source}\n\n备份\n{backup}\n\n升级副本\n{target}")
    confirmation.setDefaultButton(QMessageBox.StandardButton.Cancel)
    confirmation.button(QMessageBox.StandardButton.Yes).setText("备份并升级")
    confirmation.button(QMessageBox.StandardButton.Cancel).setText("取消")
    if confirmation.exec() != QMessageBox.StandardButton.Yes:
        return None

    progress = QProgressDialog("正在备份并验证升级副本…", "", 0, 0)
    progress.setWindowTitle("升级数据库 · SpiderLab")
    progress.setWindowModality(Qt.WindowModality.ApplicationModal)
    progress.setWindowFlag(Qt.WindowType.WindowCloseButtonHint, False)
    progress.setCancelButton(None)
    progress.setMinimumDuration(0)
    queries = Queries(progress)
    loop = QEventLoop()
    result: list[Path | Exception] = []

    def finish(value) -> None:
        result.append(value)
        loop.quit()

    progress.show()
    queries.submit(lambda: upgrade_copy(source, backup, target), finish, finish)
    loop.exec()
    queries.shutdown()
    progress.close()
    if not result:
        return None
    if isinstance(value := result[0], Exception):
        QMessageBox.warning(None, "数据库升级失败 · SpiderLab", f"原数据库仍可使用。\n{value}")
        return None
    return value
