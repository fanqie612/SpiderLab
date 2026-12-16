"""Shared presentation for run states, selections and read-only tables."""

from collections.abc import Callable
from datetime import datetime
from html import escape

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel, QPlainTextEdit, QSizePolicy,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from interfaces import RunStatus
from services.tasks import TaskService
from ui.theme import ComboBox, button, label, set_style_property
from ui.worker import Queries, query_error


STATUS = {
    "PENDING": ("等待启动", "amber"),
    "RUNNING": ("运行中", "teal"),
    "STOPPING": ("停止中", "amber"),
    "STOPPED": ("已停止", "neutral"),
    "COMPLETED": ("已完成", "teal"),
    "FAILED": ("失败", "red"),
    "INTERRUPTED": ("已中断", "amber"),
}


def badge_value(widget: QLabel, status: RunStatus | None) -> None:
    text, tone = STATUS.get(status, ("未运行", "neutral"))
    widget.setText(text)
    set_style_property(widget, "tone", tone)


def local_time(value: str | None) -> str:
    return datetime.fromisoformat(value).astimezone().strftime("%Y-%m-%d %H:%M:%S") if value else "—"


def plain_tooltip(text: str) -> str:
    return "<qt>" + escape(text).replace("\n", "<br>") + "</qt>"


class ElidedLabel(QLabel):
    def __init__(self, text: str, role: str = "") -> None:
        super().__init__()
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setProperty("role", role)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.set_full_text(text)

    def set_full_text(self, text: str) -> None:
        self._full_text = text
        self.setAccessibleName(text)
        self.setToolTip(plain_tooltip(text))
        self._elide()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def _elide(self) -> None:
        self.setText(self.fontMetrics().elidedText(self._full_text, Qt.TextElideMode.ElideRight, self.width()))


def surface() -> tuple[QFrame, QVBoxLayout]:
    frame = QFrame()
    frame.setObjectName("surface")
    layout = QVBoxLayout(frame)
    layout.setContentsMargins(1, 1, 1, 1)
    layout.setSpacing(0)
    return frame, layout


class Workspace(QWidget):
    def __init__(self, title: str, subtitle: str) -> None:
        super().__init__()
        self.body = QVBoxLayout(self)
        self.body.setContentsMargins(32, 28, 32, 26)
        self.body.setSpacing(15)
        heading = QVBoxLayout()
        heading.setSpacing(4)
        heading.addWidget(label(title, "title"))
        heading.addWidget(label(subtitle, "muted"))
        self.body.addLayout(heading)

    def set_compact(self, compact: bool) -> None:
        margins = (19, 20, 19, 18) if compact else (32, 28, 32, 26)
        self.body.setContentsMargins(*margins)


def table(headers: tuple[str, ...]) -> QTableWidget:
    widget = QTableWidget(0, len(headers))
    widget.setHorizontalHeaderLabels(headers)
    widget.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
    widget.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
    widget.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
    widget.setShowGrid(False)
    widget.setWordWrap(False)
    widget.setTextElideMode(Qt.TextElideMode.ElideRight)
    widget.verticalHeader().hide()
    widget.verticalHeader().setDefaultSectionSize(38)
    widget.horizontalHeader().setFixedHeight(36)
    widget.horizontalHeader().setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    return widget


def fill_table(widget: QTableWidget, rows: list[tuple[str, ...]]) -> None:
    widget.clearContents()
    widget.setRowCount(len(rows))
    for row, values in enumerate(rows):
        for column, value in enumerate(values):
            item = QTableWidgetItem(value)
            item.setToolTip(plain_tooltip(value))
            widget.setItem(row, column, item)


def show_text_details(parent: QWidget, title: str, text: str) -> None:
    dialog = QDialog(parent)
    dialog.setWindowTitle(title)
    available = parent.screen().availableGeometry()
    dialog.resize(min(670, available.width() - 40), min(410, available.height() - 60))
    layout = QVBoxLayout(dialog)
    content = QPlainTextEdit(text)
    content.setReadOnly(True)
    layout.addWidget(content)
    close = button("关闭")
    close.clicked.connect(dialog.accept)
    layout.addWidget(close, alignment=Qt.AlignmentFlag.AlignRight)
    dialog.exec()
    dialog.deleteLater()


def record_value_text(value: str | list[str] | None) -> str:
    return "、".join(value) if isinstance(value, list) else value or "—"


class Pager(QWidget):
    def __init__(self, move: Callable[[int], None]) -> None:
        super().__init__()
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 7, 14, 7)
        layout.setSpacing(6)
        self.note = label("", "small")
        self.note.setWordWrap(True)
        layout.addWidget(self.note, 1)
        self.previous = button("", "ghost", "left")
        self.previous.setAccessibleName("上一页")
        self.previous.setToolTip("上一页")
        self.previous.clicked.connect(lambda: move(-1))
        layout.addWidget(self.previous)
        self.counter = label("", "small")
        layout.addWidget(self.counter)
        self.next = button("", "ghost", "right")
        self.next.setAccessibleName("下一页")
        self.next.setToolTip("下一页")
        self.next.clicked.connect(lambda: move(1))
        layout.addWidget(self.next)
        self.update_count(0, 0, 1)

    def update_count(self, total: int, page: int, limit: int) -> None:
        last = max(0, (total - 1) // limit)
        self.counter.setText(f"第 {page + 1} / {last + 1} 页" if total else "")
        self.previous.setEnabled(page > 0)
        self.next.setEnabled(page < last)


def _task_choices(service: TaskService) -> list[tuple[int, str]]:
    offset = 0
    choices: list[tuple[int, str]] = []
    while True:
        page = service.list_tasks(limit=100, offset=offset)
        choices.extend((record.id, record.draft.name) for record in page.items)
        offset += len(page.items)
        if offset >= page.total or not page.items:
            return choices


class RunPicker(QWidget):
    selected = Signal(object)

    def __init__(self, tasks: TaskService, queries: Queries, prefix: str, *, terminal_only: bool = False) -> None:
        super().__init__()
        self._tasks, self._queries = tasks, queries
        self._terminal_only = terminal_only
        self._revision = 0
        box = QHBoxLayout(self)
        box.setContentsMargins(0, 0, 0, 0)
        box.setSpacing(8)
        self.task = ComboBox()
        self.run = ComboBox()
        for caption, control, suffix in (("任务", self.task, "Task"), ("运行", self.run, "Run")):
            field = label(caption, "small")
            field.setBuddy(control)
            control.setAccessibleName(caption)
            control.setObjectName(prefix + suffix)
            control.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            control.setMinimumContentsLength(8)
            box.addWidget(field)
            box.addWidget(control, 1)
        self.note = label("", "small")
        self.note.hide()
        box.addWidget(self.note)
        self.task.currentIndexChanged.connect(self._task_changed)
        self.run.currentIndexChanged.connect(lambda _: self.selected.emit(self.run.currentData()))

    def load(self, task_id: int | None = None, run_id: int | None = None) -> None:
        wanted_task = task_id if task_id is not None else self.task.currentData()
        wanted_run = run_id if run_id is not None else self.run.currentData() if task_id is None else None
        self._revision += 1
        revision = self._revision
        self.task.setEnabled(False)
        self.run.setEnabled(False)
        if wanted_task != self.task.currentData() or wanted_run != self.run.currentData():
            self.selected.emit(None)
        self._queries.submit(
            lambda: _task_choices(self._tasks),
            lambda values: self._tasks_ready(revision, values, wanted_task, wanted_run),
            lambda exc: self._error(revision, exc),
        )

    def _tasks_ready(self, revision, values, wanted_task, wanted_run) -> None:
        if revision != self._revision:
            return
        self.note.hide()
        self.task.blockSignals(True)
        self.task.clear()
        for task_id, name in values:
            self.task.addItem(name, task_id)
            self.task.setItemData(self.task.count() - 1, plain_tooltip(name), Qt.ItemDataRole.ToolTipRole)
        self.task.setCurrentIndex(max(0, self.task.findData(wanted_task)) if values else -1)
        self.task.blockSignals(False)
        self.task.setEnabled(bool(values))
        self._load_runs(wanted_run)

    def _task_changed(self, _index: int) -> None:
        self.selected.emit(None)
        self._load_runs()

    def _load_runs(self, wanted: int | None = None) -> None:
        self._revision += 1
        revision = self._revision
        task_id = self.task.currentData()
        self.run.setEnabled(False)
        if task_id is None:
            self._runs_ready(revision, (), wanted)
            return
        self._queries.submit(
            lambda: self._tasks.history_choices(task_id),
            lambda values: self._runs_ready(revision, values, wanted),
            lambda exc: self._error(revision, exc),
        )

    def _runs_ready(self, revision, values, wanted) -> None:
        if revision != self._revision:
            return
        if self._terminal_only:
            values = tuple(row for row in values if row[1] not in ("PENDING", "RUNNING", "STOPPING"))
        self.note.hide()
        self.run.blockSignals(True)
        self.run.clear()
        for run_id, status, created in values:
            self.run.addItem(self._run_label(run_id, status, created), run_id)
            self.run.setItemData(self.run.count() - 1, created, Qt.ItemDataRole.UserRole + 1)
        self.run.setCurrentIndex(max(0, self.run.findData(wanted)) if values else -1)
        self.run.blockSignals(False)
        self.run.setEnabled(bool(values))
        self.selected.emit(self.run.currentData())

    def update_status(self, run_id: int, status: RunStatus) -> None:
        index = self.run.findData(run_id)
        if index >= 0:
            created = self.run.itemData(index, Qt.ItemDataRole.UserRole + 1)
            self.run.setItemText(index, self._run_label(run_id, status, created))

    @staticmethod
    def _run_label(run_id: int, status: RunStatus, created: str) -> str:
        return f"#{run_id}  {STATUS[status][0]}  ·  {local_time(created)[:16]}"

    def _error(self, revision: int, exc: Exception) -> None:
        if revision != self._revision:
            return
        self.task.setEnabled(bool(self.task.count()))
        self.run.setEnabled(bool(self.run.count()))
        self.note.setText(query_error(exc))
        self.note.show()
