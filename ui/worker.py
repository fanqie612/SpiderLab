"""Qt workers for crawl execution and GUI database requests."""

from collections.abc import Callable
import logging
import sqlite3
from threading import Event
from typing import Any

from PySide6.QtCore import QObject, QThread, Qt, Signal, Slot

from database.connection import Database
from interfaces import AccessMode, TaskSnapshot
from services.crawling import CrawlService
from services.tasks import TaskService


_LOG = logging.getLogger(__name__)


def query_error(error: Exception) -> str:
    if isinstance(error, sqlite3.Error):
        return "数据库暂时不可用，请重试。"
    if isinstance(error, LookupError):
        return "记录已不存在，请刷新后重试。"
    if isinstance(error, (ValueError, RuntimeError)):
        return str(error)
    return "操作未能完成，请检查所选文件或目录后重试。"


class _QueryWorker(QObject):
    done = Signal(int, object, object)

    @Slot(int, object)
    def execute(self, ticket: int, operation: Callable[[], Any]) -> None:
        try:
            value = operation()
        except Exception as exc:
            self.done.emit(ticket, None, exc)
        else:
            self.done.emit(ticket, value, None)


class Queries(QObject):
    """Run database reads and exports serially, then deliver results on the GUI thread."""

    requested = Signal(int, object)
    idle = Signal()

    def __init__(self, parent: QObject) -> None:
        super().__init__(parent)
        self._thread: QThread | None = None
        self._worker: _QueryWorker | None = None
        self._callbacks: dict[int, tuple[Callable, Callable]] = {}
        self._ticket = 0

    @property
    def busy(self) -> bool:
        return bool(self._callbacks)

    def submit(
        self, operation: Callable[[], Any], success: Callable, failure: Callable,
    ) -> None:
        if self._thread is None:
            self._thread = QThread(self)
            self._thread.setObjectName("SpiderLab database")
            self._worker = _QueryWorker()
            self._worker.moveToThread(self._thread)
            self.requested.connect(self._worker.execute, Qt.ConnectionType.QueuedConnection)
            self._worker.done.connect(self._complete, Qt.ConnectionType.QueuedConnection)
            self._thread.finished.connect(self._worker.deleteLater)
            self._thread.start()
        self._ticket += 1
        self._callbacks[self._ticket] = success, failure
        self.requested.emit(self._ticket, operation)

    @Slot(int, object, object)
    def _complete(self, ticket: int, result, error) -> None:
        success, failure = self._callbacks.pop(ticket)
        try:
            if error is None:
                success(result)
            else:
                failure(error)
        finally:
            if not self._callbacks:
                self.idle.emit()

    def shutdown(self) -> None:
        if self._thread is not None:
            self._thread.quit()
            self._thread.wait()
            self._thread.deleteLater()
            self._thread = None
            self._worker = None


class _StopSignal(Event):
    def is_stop_requested(self) -> bool:
        return self.is_set()


class _CrawlWorker(QObject):
    event = Signal(object)
    done = Signal(object, object)

    def __init__(self, service: CrawlService, run_id: int, stop: _StopSignal) -> None:
        super().__init__()
        self._service, self._run_id, self._stop = service, run_id, stop

    @Slot()
    def execute(self) -> None:
        try:
            report = self._service.execute(
                self._run_id, emit=self.event.emit, stop=self._stop,
            )
        except Exception as exc:
            _LOG.exception("运行工作线程意外结束")
            self.done.emit(None, exc)
        else:
            self.done.emit(report, None)


class RunController(QObject):
    opened = Signal(int, int)
    changed = Signal()
    event = Signal(object)
    finished = Signal(object)
    failed = Signal(str)
    preview_finished = Signal(object, object)
    snapshot_finished = Signal(object, object, object)

    def __init__(
        self, database: Database, tasks: TaskService, mode: AccessMode, queries: Queries, parent: QObject,
    ) -> None:
        super().__init__(parent)
        self._tasks, self._queries = tasks, queries
        self._service = CrawlService(database, mode)
        self._stop: _StopSignal | None = None
        self._preview_stop: _StopSignal | None = None
        self._thread: QThread | None = None
        self._worker: _CrawlWorker | None = None
        self._report = None
        self.run_id: int | None = None

    @property
    def busy(self) -> bool:
        return self._stop is not None

    @property
    def stop_requested(self) -> bool:
        return self._stop is not None and self._stop.is_set()

    @property
    def previewing(self) -> bool:
        return self._preview_stop is not None

    def preview(self, snapshot: TaskSnapshot, url: str) -> None:
        self._queue_preview(
            lambda stop: self._service.preview(snapshot, url, stop),
            lambda _token, result, error: self.preview_finished.emit(result, error),
        )

    def design_snapshot(self, snapshot: TaskSnapshot, url: str) -> object:
        return self._queue_preview(
            lambda stop: self._service.design_snapshot(snapshot, url, stop), self.snapshot_finished.emit,
        )

    def _queue_preview(self, operation: Callable, finished: Callable) -> _StopSignal:
        if self.busy:
            raise RuntimeError("请在活动采集结束后再预览。")
        if self.previewing:
            raise RuntimeError("上一项预览仍在结束，请稍后重试。")
        stop = self._preview_stop = _StopSignal()
        self.changed.emit()
        self._queries.submit(
            lambda: operation(stop),
            lambda result: self._preview_done(stop, finished, result, None),
            lambda error: self._preview_done(stop, finished, None, error),
        )
        return stop

    def cancel_preview(self, token: object | None = None) -> None:
        if self._preview_stop is not None and (token is None or token is self._preview_stop):
            self._preview_stop.set()

    def _preview_done(self, token, finished, result, error) -> None:
        self._preview_stop = None
        self.changed.emit()
        finished(token, result, error)

    @Slot(int)
    def start(self, task_id: int) -> None:
        if self.previewing:
            self.failed.emit("请等待规则预览结束后开始采集。")
            return
        if self.busy:
            return
        self._stop = _StopSignal()
        self._report = None
        self.changed.emit()
        self._queries.submit(
            lambda: self._tasks.start_task(task_id),
            lambda run_id: self._launch(task_id, run_id),
            self._start_failed,
        )

    def _start_failed(self, error: Exception) -> None:
        self._stop = None
        self.failed.emit(query_error(error))
        self.changed.emit()
        self.finished.emit(None)

    def _launch(self, task_id: int, run_id: int) -> None:
        self.run_id = run_id
        thread = QThread(self)
        thread.setObjectName(f"SpiderLab run {run_id}")
        worker = _CrawlWorker(self._service, run_id, self._stop)
        self._thread, self._worker = thread, worker
        worker.moveToThread(thread)
        thread.started.connect(worker.execute)
        worker.event.connect(self._relay_event, Qt.ConnectionType.QueuedConnection)
        worker.done.connect(self._receive, Qt.ConnectionType.QueuedConnection)
        worker.done.connect(thread.quit)
        thread.finished.connect(worker.deleteLater)
        thread.finished.connect(self._retire)
        self.opened.emit(task_id, run_id)
        self.changed.emit()
        thread.start()

    @Slot()
    def request_stop(self) -> None:
        if self._stop is None or self._stop.is_set():
            return
        self._stop.set()
        self.changed.emit()
        if self.run_id is not None:
            run_id = self.run_id
            self._queries.submit(
                lambda: self._tasks.request_stop(run_id), lambda _: self.changed.emit(),
                lambda error: self.failed.emit(query_error(error)),
            )

    @Slot(object)
    def _relay_event(self, event) -> None:
        self.event.emit(event)

    @Slot(object, object)
    def _receive(self, report, error) -> None:
        self._report = report
        if error is not None:
            self.failed.emit("运行工作线程意外结束，可在重新打开数据库时恢复运行记录。")

    @Slot()
    def _retire(self) -> None:
        self._thread.deleteLater()
        self._thread = None
        self._worker = None
        self._stop = None
        self.run_id = None
        self.changed.emit()
        self.finished.emit(self._report)
