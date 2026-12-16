"""Paginated task management backed by the existing task service."""

from datetime import datetime
import sqlite3
from urllib.parse import urlsplit

from PySide6.QtCore import QEvent, QSize, QTimer, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QApplication, QDialog, QFrame, QHeaderView, QHBoxLayout, QLabel,
    QLineEdit, QMenu, QSizePolicy, QStackedWidget, QTableWidget, QTableWidgetItem, QVBoxLayout,
    QWidget,
)

from database.tasks import ActiveRunError
from interfaces import ALLOWED_RUN_TRANSITIONS, TaskRecord
from services.tasks import TaskService
from ui.task_dialog import DeleteDialog, TaskDialog
from ui.theme import BRAND_DARK, TABLE_CELL_PADDING, button, icon, label
from ui.worker import Queries, RunController, query_error
from ui.workspace import ElidedLabel, badge_value, plain_tooltip


_PAGE_SIZE = 12
_METADATA_WIDTHS = (56, 84, 94, 146)


class TasksPage(QWidget):
    start_requested = Signal(int)
    history_requested = Signal(int)

    def __init__(self, service: TaskService, queries: Queries, controller: RunController) -> None:
        super().__init__()
        self.setObjectName("taskPage")
        self._service = service
        self._queries = queries
        self._controller = controller
        self._page = 0
        self._records: tuple[TaskRecord, ...] = ()
        self._empty_mode = ""
        self._session_busy = False
        self._main = QVBoxLayout(self)
        self._main.setContentsMargins(32, 28, 32, 28)
        self._main.setSpacing(22)
        header = QHBoxLayout()
        title_block = QVBoxLayout()
        title_block.setSpacing(4)
        title_block.addWidget(label("任务管理", "title"))
        title_block.addWidget(label("管理采集任务、网址与字段配置。", "muted"))
        header.addLayout(title_block)
        header.addStretch()
        self.new = button("新建任务", "primary", "plus")
        self.new.setObjectName("newTask")
        self.new.clicked.connect(self.new_task)
        header.addWidget(self.new)
        self._main.addLayout(header)

        surface = QFrame()
        surface.setObjectName("surface")
        body = QVBoxLayout(surface)
        body.setContentsMargins(1, 1, 1, 1)
        body.setSpacing(0)
        tools = QHBoxLayout()
        tools.setContentsMargins(16, 13, 16, 13)
        self.search = QLineEdit()
        self.search.setObjectName("taskSearch")
        self.search.setPlaceholderText("搜索任务名称")
        self.search.setAccessibleName("搜索任务名称")
        self.search.setClearButtonEnabled(True)
        self.search.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        self.search.setMaximumWidth(330)
        tools.addWidget(self.search, 1)
        tools.addStretch(1)
        self.total = label("", "small")
        tools.addWidget(self.total)
        body.addLayout(tools)
        self._timer = QTimer(self, singleShot=True, interval=180)
        self._timer.timeout.connect(self._search_changed)
        self.search.textChanged.connect(lambda _: self._timer.start())
        self.search.returnPressed.connect(self._search_changed)

        self.stack = QStackedWidget()
        self.table = QTableWidget(0, 6)
        self.table.setObjectName("tasksTable")
        self.table.setAccessibleName("任务列表")
        self.table.setHorizontalHeaderLabels(("任务 / 来源域名", "策略", "最大抓取页数", "最近运行", "创建时间", "操作"))
        self.table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.table.setShowGrid(False)
        self.table.setWordWrap(False)
        self.table.setTextElideMode(Qt.TextElideMode.ElideRight)
        self.table.verticalHeader().hide()
        self.table.verticalHeader().setDefaultSectionSize(63)
        table_header = self.table.horizontalHeader()
        table_header.setFixedHeight(36)
        table_header.setMinimumSectionSize(54)
        table_header.setDefaultAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        table_header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        for column, width in enumerate(_METADATA_WIDTHS, start=1):
            table_header.setSectionResizeMode(column, QHeaderView.ResizeMode.Fixed)
            self.table.setColumnWidth(column, width)
        table_header.setSectionResizeMode(5, QHeaderView.ResizeMode.Fixed)
        self.table.horizontalHeaderItem(2).setText("页数上限")
        self.table.horizontalHeaderItem(2).setToolTip("最大抓取页数")
        self.table.viewport().installEventFilter(self)
        self.table.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self.table.customContextMenuRequested.connect(self._context_menu)
        self.stack.addWidget(self.table)

        blank = QWidget()
        blank_layout = QVBoxLayout(blank)
        blank_layout.setContentsMargins(24, 22, 24, 34)
        blank_layout.setSpacing(9)
        blank_layout.addStretch(1)
        pictogram = QLabel()
        pictogram.setPixmap(icon("tasks", BRAND_DARK).pixmap(QSize(34, 34)))
        blank_layout.addWidget(pictogram, 0, Qt.AlignmentFlag.AlignHCenter)
        self.empty_title = label("", "section")
        self.empty_title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        blank_layout.addWidget(self.empty_title)
        self.empty_hint = label("", "muted")
        self.empty_hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.empty_hint.setWordWrap(True)
        blank_layout.addWidget(self.empty_hint)
        self.empty_action = button("", "primary")
        self.empty_action.setObjectName("emptyAction")
        self.empty_action.clicked.connect(self._empty_clicked)
        blank_layout.addSpacing(6)
        blank_layout.addWidget(self.empty_action, 0, Qt.AlignmentFlag.AlignHCenter)
        blank_layout.addStretch(1)
        self.stack.addWidget(blank)
        body.addWidget(self.stack, 1)

        self.footer = QWidget()
        footer = QHBoxLayout(self.footer)
        footer.setContentsMargins(16, 9, 16, 9)
        footer.setSpacing(6)
        self.feedback = label("", "small")
        self.feedback.setWordWrap(True)
        footer.addWidget(self.feedback, 1)
        self.previous = button("", "ghost", "left")
        self.previous.setAccessibleName("上一页")
        self.previous.setToolTip("上一页")
        self.previous.clicked.connect(lambda: self._move(-1))
        footer.addWidget(self.previous)
        self.page_index = label("", "small")
        footer.addWidget(self.page_index)
        self.next = button("", "ghost", "right")
        self.next.setAccessibleName("下一页")
        self.next.setToolTip("下一页")
        self.next.clicked.connect(lambda: self._move(1))
        footer.addWidget(self.next)
        body.addWidget(self.footer)
        self._main.addWidget(surface, 1)
        self.refresh()

    def set_compact(self, compact: bool) -> None:
        margins = (19, 20, 19, 20) if compact else (32, 28, 32, 28)
        self._main.setContentsMargins(*margins)
        self._main.setSpacing(17 if compact else 22)
        self.table.verticalHeader().setDefaultSectionSize(52 if compact else 63)

    def eventFilter(self, watched, event) -> bool:
        if event.type() == QEvent.Type.Resize:
            self._fit_columns(event.size().width())
        return super().eventFilter(watched, event)

    def _fit_columns(self, width: int) -> None:
        # Reserve enough room for a task name before showing secondary metadata.
        required = sum(_METADATA_WIDTHS) + self.table.columnWidth(5) + 140
        compact = width < required
        self.table.setColumnHidden(4, compact)
        self.table.horizontalHeaderItem(0).setText("任务 / 域名" if compact else "任务 / 来源域名")

    def _search_changed(self) -> None:
        self._timer.stop()
        self._page = 0
        self._set_feedback("")
        self.refresh()

    def _move(self, direction: int) -> None:
        self._page = max(0, self._page + direction)
        self._set_feedback("")
        self.refresh()

    def _set_feedback(self, text: str, *, error: bool = False) -> None:
        self.feedback.setText(text)
        self.feedback.setProperty("role", "error" if error else "small")
        self.feedback.style().unpolish(self.feedback)
        self.feedback.style().polish(self.feedback)

    def start_failed(self, text: str) -> None:
        self._set_feedback(text, error=True)

    def set_running(self, busy: bool) -> None:
        self._session_busy = busy
        self.refresh()

    def refresh(self) -> None:
        query = self.search.text().strip()
        try:
            page = self._service.list_tasks(query, limit=_PAGE_SIZE, offset=self._page * _PAGE_SIZE)
            if self._page and not page.items:
                self._page = max(0, (page.total - 1) // _PAGE_SIZE)
                page = self._service.list_tasks(query, limit=_PAGE_SIZE, offset=self._page * _PAGE_SIZE)
            statuses, active_run = self._service.task_overview(tuple(task.id for task in page.items))
        except sqlite3.Error:
            self._show_empty("error", "无法读取任务", "请检查数据库是否可用，然后重试。", "重试")
            self.total.clear()
            return
        self._records = page.items
        self.total.setText(f"共 {page.total} 项任务")
        if not page.items:
            if query:
                self._show_empty("search", "未找到匹配的任务", "可更换关键词或清除搜索。", "清除搜索")
            else:
                self._show_empty("new", "还没有采集任务", "添加一个起始网址，保存你的第一项采集配置。", "新建任务")
            return
        self.stack.setCurrentWidget(self.table)
        self.footer.show()
        self._populate(statuses, active_run or self._session_busy)
        last_page = (page.total - 1) // _PAGE_SIZE
        self.page_index.setText(f"第 {self._page + 1} / {last_page + 1} 页")
        self.previous.setEnabled(self._page > 0)
        self.next.setEnabled(self._page < last_page)

    def _show_empty(self, mode: str, title: str, hint: str, action: str) -> None:
        self._empty_mode = mode
        self.empty_title.setText(title)
        self.empty_hint.setText(hint)
        self.empty_action.setText(action)
        self.stack.setCurrentIndex(1)
        self.footer.hide()

    def _empty_clicked(self) -> None:
        if self._empty_mode == "new":
            self.new_task()
        elif self._empty_mode == "search":
            self.search.clear()
            self._search_changed()
        else:
            self.refresh()

    def _populate(self, statuses, active_run: bool) -> None:
        self.table.clearContents()
        self.table.setRowCount(len(self._records))
        for row, record in enumerate(self._records):
            draft = record.draft
            status = statuses.get(record.id)
            active = bool(ALLOWED_RUN_TRANSITIONS.get(status))
            name_item = QTableWidgetItem()
            name_item.setData(Qt.ItemDataRole.AccessibleTextRole, draft.name)
            name_item.setToolTip(plain_tooltip(f"{draft.name}\n{draft.seed_url}"))
            self.table.setItem(row, 0, name_item)
            identification = QWidget()
            identification.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            name_box = QVBoxLayout(identification)
            name_box.setContentsMargins(0, 5, 8, 5)
            name_box.setSpacing(1)
            name_box.addStretch()
            name_box.addWidget(ElidedLabel(draft.name, "taskName"))
            name_box.addWidget(ElidedLabel(urlsplit(draft.seed_url).hostname or draft.seed_url, "small"))
            name_box.addStretch()
            self.table.setCellWidget(row, 0, identification)
            created = datetime.fromisoformat(record.created_at).astimezone().strftime("%Y-%m-%d  %H:%M")
            for column, value in ((1, draft.strategy), (2, str(draft.max_pages)), (4, created)):
                self.table.setItem(row, column, QTableWidgetItem(value))
            status_cell = QWidget()
            status_cell.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            status_layout = QHBoxLayout(status_cell)
            status_layout.setContentsMargins(0, 0, 5, 0)
            status_layout.setAlignment(Qt.AlignmentFlag.AlignLeft)
            badge = label("", "badge")
            badge_value(badge, status)
            status_item = QTableWidgetItem()
            status_item.setData(Qt.ItemDataRole.AccessibleTextRole, badge.text())
            self.table.setItem(row, 3, status_item)
            badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
            status_layout.addWidget(badge)
            self.table.setCellWidget(row, 3, status_cell)
            self.table.setItem(row, 5, QTableWidgetItem())
            actions = QWidget()
            action_bar = QHBoxLayout(actions)
            action_bar.setContentsMargins(6, 0, 6, 0)
            action_bar.setSpacing(5)
            action_bar.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            for caption, key, callback, enabled, message in (
                ("启动", "startTask", self.start_requested.emit, not active_run, "请先结束当前运行。"),
                ("历史", "taskHistory", self.history_requested.emit, True, ""),
                ("编辑", "editTask", self.edit_task, not active, "当前任务正在运行，结束后可修改。"),
                ("删除", "deleteTask", self.delete_task, not active, "当前任务正在运行，结束后可删除。"),
            ):
                control = button(caption, "taskAction")
                control.setProperty("intent", {"startTask": "start", "deleteTask": "delete"}.get(key, "ordinary"))
                control.setMinimumSize(50, 32)
                control.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
                control.setObjectName(key)
                control.setAccessibleName(f"{caption}任务 {draft.name}")
                control.setEnabled(enabled)
                if not enabled:
                    control.setToolTip(message)
                control.clicked.connect(lambda _checked=False, task=record.id, fn=callback: fn(task))
                action_bar.addWidget(control)
            self.table.setCellWidget(row, 5, actions)
            if row == 0:
                # Qt lays the cell widget out inside the styled item padding.
                self.table.setColumnWidth(5, action_bar.sizeHint().width() + 2 * TABLE_CELL_PADDING)
        self._fit_columns(self.table.viewport().width())

    def _context_menu(self, pos) -> None:
        row = self.table.rowAt(pos.y())
        if row < 0:
            return
        url = self._records[row].draft.seed_url
        menu = QMenu(self)
        copy_url = menu.addAction("复制起始网址")
        copy_url.triggered.connect(lambda: QApplication.clipboard().setText(url))
        menu.exec(self.table.viewport().mapToGlobal(pos))
        menu.deleteLater()

    def new_task(self) -> None:
        dialog = TaskDialog(self._service, self, controller=self._controller)
        accepted = dialog.exec() == QDialog.DialogCode.Accepted
        dialog.deleteLater()
        if accepted:
            self.search.clear()
            self._timer.stop()
            self._page = 0
            self._set_feedback("已创建任务")
            self.refresh()

    def edit_task(self, task_id: int) -> None:
        try:
            dialog = TaskDialog(self._service, self, task_id, controller=self._controller)
        except (LookupError, ValueError, sqlite3.Error):
            self._set_feedback("无法读取任务配置，请刷新列表后重试。", error=True)
            self.refresh()
            return
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._set_feedback("已保存修改")
            self.refresh()
        dialog.deleteLater()

    def delete_task(self, task_id: int) -> None:
        try:
            task = self._service.get_task(task_id)
            dialog = DeleteDialog(task.draft.name, self)
            accepted = dialog.exec() == QDialog.DialogCode.Accepted
            dialog.deleteLater()
            if accepted:
                self._set_feedback("正在删除任务…")
                self._queries.submit(
                    lambda: self._service.delete_task(task_id),
                    lambda _: self._delete_finished(),
                    lambda error: self._set_feedback(query_error(error), error=True),
                )
        except (LookupError, ActiveRunError) as exc:
            self._set_feedback(str(exc), error=True)
            self.refresh()
        except sqlite3.Error:
            self._set_feedback("删除失败，请检查数据库是否可写后重试。", error=True)

    def _delete_finished(self) -> None:
        self._set_feedback("已删除任务")
        self.refresh()
