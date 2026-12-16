"""Desktop shell for the available application pages."""

from pathlib import Path

from PySide6.QtCore import QSize, QTimer, Qt
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import QFrame, QHBoxLayout, QLabel, QMainWindow, QScrollArea, QStackedWidget, QVBoxLayout, QWidget

from database.analysis import AnalysisRepository
from database.connection import Database
from database.runs import RunRepository
from interfaces import AccessMode
from services.results import ResultService
from services.tasks import TaskService
from ui.analysis import AnalysisDialog
from ui.data import DataPage
from ui.monitor import MonitorPage
from ui.settings import SettingsPage
from ui.tasks import TasksPage
from ui.theme import BRAND_DARK, MUTED, button, icon, label, set_style_property
from ui.worker import Queries, RunController


_PAGES = {
    "tasks": ("任务管理", "tasks"),
    "runs": ("运行详情", "activity"),
    "data": ("数据中心", "data"),
    "settings": ("基础设置", "settings"),
}


class MainWindow(QMainWindow):
    def __init__(
        self, tasks: TaskService, database_path: Path, *, visual_test: bool = False,
        mode: AccessMode = "NORMAL",
    ) -> None:
        super().__init__()
        self.setWindowTitle("SpiderLab")
        self.setWindowIcon(icon("logo"))
        self.setMinimumSize(680, 460)
        self._compact: bool | None = None
        self._visual_test = visual_test
        self._closing = False
        self._active_key = "tasks"
        database = Database(database_path)
        self.queries = Queries(self)
        self.controller = RunController(database, tasks, mode, self.queries, self)
        shell = QWidget()
        shell.setObjectName("shell")
        self.setCentralWidget(shell)
        layout = QHBoxLayout(shell)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)
        self.sidebar = QFrame()
        self.sidebar.setObjectName("sidebar")
        side = QVBoxLayout(self.sidebar)
        side.setContentsMargins(13, 24, 13, 20)
        side.setSpacing(0)
        brand = QHBoxLayout()
        brand.setContentsMargins(2, 0, 0, 0)
        brand.setSpacing(9)
        mark = QLabel()
        mark.setPixmap(icon("logo", BRAND_DARK).pixmap(QSize(33, 33)))
        mark.setAccessibleName("SpiderLab")
        brand.addWidget(mark, 0, Qt.AlignmentFlag.AlignVCenter)
        self.wordmark = label("SpiderLab", "brand")
        brand.addWidget(self.wordmark)
        brand.addStretch(1)
        side.addLayout(brand)
        side.addSpacing(30)

        self.nav = {}
        for key, (caption, glyph) in _PAGES.items():
            control = button(caption, "navigation", glyph)
            control.setObjectName(f"nav_{key}")
            control.setAccessibleName(caption)
            control.setToolTip(caption)
            control.clicked.connect(lambda _checked=False, target=key: self.show_page(target))
            self.nav[key] = control
            side.addWidget(control)
            side.addSpacing(4)
        side.addStretch(1)
        separator = QFrame()
        separator.setObjectName("separator")
        side.addWidget(separator)
        side.addSpacing(10)
        self.storage = label("视觉测试数据库" if visual_test else "本地数据库", "small")
        self.storage.setToolTip(str(database_path))
        self.storage.setWordWrap(True)
        side.addWidget(self.storage)
        layout.addWidget(self.sidebar)

        self.stack = QStackedWidget()
        layout.addWidget(self.stack, 1)
        self.page = TasksPage(tasks, self.queries, self.controller)
        results = ResultService(database)
        self.monitor = MonitorPage(tasks, RunRepository(database), results, self.queries, self.controller)
        self.data = DataPage(tasks, results, self.queries)
        self.analysis = AnalysisDialog(tasks, AnalysisRepository(database), self.queries, self)
        self.settings = SettingsPage(database.path, mode)
        self._workspaces = {
            "tasks": self.page, "runs": self.monitor, "data": self.data, "settings": self.settings,
        }
        self._containers = {"tasks": self.page}
        self.stack.addWidget(self.page)
        for key in ("runs", "data", "settings"):
            pane = self._workspaces[key]
            pane.setObjectName("workspace")
            scroll = QScrollArea()
            scroll.setObjectName("workspaceScroll")
            scroll.setWidgetResizable(True)
            scroll.setWidget(pane)
            self._containers[key] = scroll
            self.stack.addWidget(scroll)
        self.page.start_requested.connect(self.controller.start)
        self.page.history_requested.connect(lambda task_id: self.show_page("runs", task_id))
        self.monitor.show_data.connect(lambda task_id, run_id: self.show_page("data", task_id, run_id))
        self.monitor.show_analysis.connect(self.analysis.show_run)
        self.controller.opened.connect(self._run_opened)
        self.controller.changed.connect(
            lambda: self.page.set_running(self.controller.busy or self.controller.previewing),
        )
        self.controller.event.connect(self._run_event)
        self.controller.failed.connect(self._show_error)
        self.controller.finished.connect(self._check_close)
        self.queries.idle.connect(self._check_close)
        self._new_shortcut = QShortcut(QKeySequence("Ctrl+N"), self)
        self._new_shortcut.activated.connect(self._new_task)
        self._search_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        self._search_shortcut.activated.connect(self._search)

        self.resize(1190, 720)
        self._apply_width(self.width())
        self.show_page("tasks")

    def show_page(self, key: str, task_id: int | None = None, run_id: int | None = None) -> None:
        if self._closing:
            return
        self._active_key = key
        self.stack.setCurrentWidget(self._containers[key])
        for name, control in self.nav.items():
            selected = name == key
            set_style_property(control, "selected", selected)
            control.setIcon(icon(_PAGES[name][1], BRAND_DARK if selected else MUTED))
        if key == "runs":
            self.monitor.open(task_id, run_id)
        elif key == "data":
            self.data.open(task_id, run_id)
        elif key == "tasks":
            self.page.refresh()

    def _run_opened(self, task_id: int, run_id: int) -> None:
        self.show_page("runs", task_id, run_id)

    def _run_event(self, event) -> None:
        if event.type == "RUN_STATUS" and self._active_key == "tasks":
            self.page.refresh()

    def _show_error(self, message: str) -> None:
        if self._active_key == "runs":
            self.monitor.reason.setText(message)
        else:
            self.page.start_failed(message)

    def _new_task(self) -> None:
        if not self._closing:
            self.show_page("tasks")
            self.page.new_task()

    def _search(self) -> None:
        if self._active_key == "data":
            self.data.keyword.setFocus()
        else:
            self.show_page("tasks")
            self.page.search.setFocus()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._apply_width(event.size().width())

    def _apply_width(self, width: int) -> None:
        compact = width < 960
        if compact == self._compact:
            return
        self._compact = compact
        self.sidebar.setFixedWidth(68 if compact else 190)
        self.wordmark.setVisible(not compact)
        for key, control in self.nav.items():
            control.setText("" if compact else _PAGES[key][0])
        if self._visual_test:
            self.storage.setText("测试库" if compact else "视觉测试数据库")
        else:
            self.storage.setText("本地库" if compact else "本地数据库")
        for workspace in self._workspaces.values():
            workspace.set_compact(compact)

    def closeEvent(self, event) -> None:
        self.monitor.suspend()
        self.data.suspend()
        if self.controller.busy or self.queries.busy:
            event.ignore()
            if not self._closing:
                self._closing = True
                self.centralWidget().setEnabled(False)
                self.statusBar().showMessage("正在结束当前操作，完成后窗口将自动关闭。")
                self.controller.request_stop()
                self.controller.cancel_preview()
            return
        self.queries.shutdown()
        super().closeEvent(event)

    def _check_close(self, _result=None) -> None:
        if self._closing and not self.controller.busy and not self.queries.busy:
            QTimer.singleShot(0, self.close)
