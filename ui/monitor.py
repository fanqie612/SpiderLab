"""Live run details and paginated persisted log entries."""

from datetime import datetime, timezone

from PySide6.QtCore import QTimer, Qt, Signal, Slot
from PySide6.QtWidgets import QApplication, QGridLayout, QHeaderView, QHBoxLayout, QSizePolicy, QWidget

from database.runs import RunRepository
from interfaces import CrawlEvent, LogRecord, RunReport, RunStats, TaskSnapshot
from services.results import ResultService
from services.tasks import TaskService
from ui.theme import button, label
from ui.worker import Queries, RunController, query_error
from ui.workspace import (
    ElidedLabel, Pager, RunPicker, Workspace, badge_value, fill_table, local_time, plain_tooltip,
    show_text_details, surface, table,
)


_LOG_LIMIT = 50
_METRICS = (
    ("discovered", "发现网址"), ("attempted", "已尝试页面"), ("fetched", "成功"),
    ("failed", "失败"), ("skipped", "跳过"), ("queued", "待处理"),
    ("article_rows", "提取记录数"), ("budget", "抓取额度"),
)
_LEVEL = {"DEBUG": "调试", "INFO": "信息", "WARNING": "警告", "ERROR": "错误"}

_LOG_EVENTS = {
    "RUN_CREATED": "等待启动", "RUN_STARTED": "开始运行", "USER_STOP": "运行已停止",
    "QUEUE_EMPTY": "队列已完成", "MAX_PAGES": "达到页数上限", "FATAL_ERROR": "运行失败",
    "STARTUP_INTERRUPTION": "运行中断", "CANCELLED_BEFORE_START": "启动前取消",
    "PAGE_REQUEST_STARTED": "发起页面请求", "PAGE_FETCHED": "页面抓取成功",
    "ROBOTS_DENIED": "Robots 禁止", "SCOPE_OR_IP_BLOCKED": "网址受访问限制",
    "METADATA_MISSING": "页面字段缺失", "HTTP_CLIENT_ERROR": "网站请求错误",
    "HTTP_SERVER_ERROR": "网站服务错误", "STOP_REQUESTED": "收到停止请求",
}


def _finish_message(report: RunReport) -> str:
    reason = report.finish_reason
    if reason in ("QUEUE_EMPTY", "MAX_PAGES"):
        stats = report.stats
        message = "队列已处理完毕。"
        if reason == "MAX_PAGES":
            message = f"已达到最大抓取页数，仍有 {stats.queued} 个网址待处理。" if stats.queued else "已达到最大抓取页数。"
        if stats.article_rows or stats.pdf_links:
            return message
        if stats.attempted == 0:
            return f"{message}未发送页面请求，已跳过 {stats.skipped} 个网址。原因见下方运行日志。"
        if stats.fetched == 0:
            return f"{message}已尝试 {stats.attempted} 个页面，成功抓取 0 页。原因见下方运行日志。"
        return f"{message}已抓取 {stats.fetched} 页，未提取到文章或 PDF 链接。"
    if reason == "FATAL_ERROR":
        return report.error_message or "运行遇到错误，请查看下方日志。"
    return {
        "USER_STOP": "任务已停止，已提交的结果仍可查询。",
        "CANCELLED_BEFORE_START": "已在启动前取消。",
        "STARTUP_INTERRUPTION": "上次运行异常中断，已保存的结果仍可查询。",
    }.get(reason, {
        "PENDING": "等待后台工作线程启动。",
        "RUNNING": "正在处理采集队列。",
        "STOPPING": "正在等待当前请求结束或超时。",
    }.get(report.status, ""))


class MonitorPage(Workspace):
    show_data = Signal(int, int)
    show_analysis = Signal(int, int)

    def __init__(
        self, tasks: TaskService, runs: RunRepository, results: ResultService,
        queries: Queries, controller: RunController,
    ) -> None:
        super().__init__("运行详情", "查看当前采集、历史状态与运行日志。")
        self._tasks, self._runs, self._results, self._queries = tasks, runs, results, queries
        self._controller = controller
        self._run_id: int | None = None
        self._revision = 0
        self._loading: int | None = None
        self._log_page = 0
        self._url = ""
        self._events: tuple[int, str, str] | None = None
        self.report: RunReport | None = None
        self._snapshot: TaskSnapshot | None = None

        self.picker = RunPicker(tasks, queries, "monitor")
        self.picker.selected.connect(self._select)
        self.body.addWidget(self.picker)

        summary, card = surface()
        grid = QGridLayout()
        grid.setContentsMargins(15, 12, 15, 11)
        grid.setHorizontalSpacing(8)
        grid.setVerticalSpacing(6)
        self.badge = label("", "badge")
        self.badge.setObjectName("runStatus")
        self.badge.setSizePolicy(QSizePolicy.Policy.Fixed, QSizePolicy.Policy.Fixed)
        grid.addWidget(self.badge, 0, 0)
        self.identity = ElidedLabel("")
        grid.addWidget(self.identity, 0, 1)
        self.stop = button("停止任务")
        self.stop.setObjectName("stopRun")
        self.stop.clicked.connect(controller.request_stop)
        grid.addWidget(self.stop, 0, 2)
        self.results_button = button("查看结果")
        self.results_button.clicked.connect(self._show_results)
        grid.addWidget(self.results_button, 0, 3)
        self.analysis_button = button("访问分析")
        self.analysis_button.setObjectName("openAnalysis")
        self.analysis_button.clicked.connect(self._show_analysis)
        grid.addWidget(self.analysis_button, 0, 4)
        self.reason = label("", "small")
        self.reason.setObjectName("finishReason")
        self.reason.setWordWrap(True)
        grid.addWidget(self.reason, 1, 0, 1, 5)
        grid.addWidget(label("起始网址", "small"), 2, 0)
        self.seed = ElidedLabel("—", "small")
        grid.addWidget(self.seed, 2, 1, 1, 4)
        grid.addWidget(label("当前网址", "small"), 3, 0)
        self.current = ElidedLabel("—", "small")
        self.current.setObjectName("currentUrl")
        grid.addWidget(self.current, 3, 1, 1, 3)
        self.copy = button("复制网址", "ghost")
        self.copy.clicked.connect(self._copy_url)
        grid.addWidget(self.copy, 3, 4)
        self.times = label("", "small")
        self.times.setWordWrap(True)
        grid.addWidget(self.times, 4, 0, 1, 5)
        grid.setColumnStretch(1, 1)
        card.addLayout(grid)
        self.body.addWidget(summary)

        metrics, tray = surface()
        self._metric_grid = QGridLayout()
        self._metric_grid.setContentsMargins(14, 9, 14, 10)
        self._metric_grid.setHorizontalSpacing(6)
        self._metric_grid.setVerticalSpacing(8)
        self._metric_items = []
        self.metrics = {}
        for key, caption in _METRICS:
            item = QWidget()
            column = QGridLayout(item)
            column.setContentsMargins(3, 0, 3, 0)
            column.setVerticalSpacing(2)
            column.addWidget(label(caption, "small"), 0, 0)
            value = label("—", "metric")
            value.setObjectName(f"metric_{key}")
            self.metrics[key] = value
            column.addWidget(value, 1, 0)
            self._metric_items.append(item)
        self.metrics["budget"].setToolTip("已尝试的不同页面数 / 最大抓取页数。")
        tray.addLayout(self._metric_grid)
        self.body.addWidget(metrics)

        log_card, logs = surface()
        log_header = QHBoxLayout()
        log_header.setContentsMargins(14, 9, 14, 7)
        log_header.addWidget(label("运行日志", "section"))
        log_header.addStretch(1)
        self.log_count = label("", "small")
        log_header.addWidget(self.log_count)
        self.log_details = button("查看完整日志", "ghost")
        self.log_details.setToolTip("选择一条日志，或双击打开事件码与完整内容。")
        self.log_details.clicked.connect(self._show_log)
        log_header.addWidget(self.log_details)
        logs.addLayout(log_header)
        self._log_entries: tuple[LogRecord, ...] = ()
        self.log_table = table(("时间", "级别", "事件", "内容"))
        self.log_table.setObjectName("runLogTable")
        self.log_table.setMinimumHeight(115)
        self.log_table.itemSelectionChanged.connect(self._log_selection_changed)
        self.log_table.cellDoubleClicked.connect(self._show_log)
        header = self.log_table.horizontalHeader()
        header.setSectionResizeMode(3, QHeaderView.ResizeMode.Stretch)
        self._log_widths(False)
        logs.addWidget(self.log_table, 1)
        self.pager = Pager(self._move_logs)
        logs.addWidget(self.pager)
        self.body.addWidget(log_card, 1)
        self._timer = QTimer(self, interval=450)
        self._timer.timeout.connect(self._tick)
        controller.event.connect(self.on_event)
        controller.changed.connect(self._control_changed)
        controller.finished.connect(self._finished)
        self._reset()

    def set_compact(self, compact: bool) -> None:
        super().set_compact(compact)
        columns = 4 if compact else 8
        for index, item in enumerate(self._metric_items):
            self._metric_grid.removeWidget(item)
            self._metric_grid.addWidget(item, index // columns, index % columns)
        for column in range(len(_METRICS)):
            self._metric_grid.setColumnStretch(column, int(column < columns))
        self._log_widths(compact)

    def _log_widths(self, compact: bool) -> None:
        for index, width in enumerate((141, 58, 118) if compact else (172, 68, 155)):
            self.log_table.setColumnWidth(index, width)

    def open(self, task_id: int | None = None, run_id: int | None = None) -> None:
        self.picker.load(task_id, run_id)
        self._timer.start()

    def suspend(self) -> None:
        self._timer.stop()

    def hideEvent(self, event) -> None:
        self.suspend()
        super().hideEvent(event)

    def _select(self, run_id: int | None) -> None:
        if run_id != self._run_id:
            self._run_id = run_id
            self._log_page = 0
            self._revision += 1
            self._reset()
        self.refresh()

    def _reset(self) -> None:
        self.report = None
        self._snapshot = None
        self.badge.setText("未选择运行")
        self.badge.setProperty("tone", "neutral")
        self.identity.set_full_text("—")
        self.reason.setText("请选择有采集记录的任务。" if self._run_id is None else "正在读取运行详情…")
        self.seed.set_full_text("—")
        self.times.clear()
        self._set_current("", "")
        self._set_stats(None)
        self._log_entries = ()
        fill_table(self.log_table, [])
        self._log_selection_changed()
        self.log_count.clear()
        self.pager.update_count(0, 0, _LOG_LIMIT)
        self._sync_buttons()

    def _move_logs(self, direction: int) -> None:
        self._log_page = max(0, self._log_page + direction)
        self._revision += 1
        self.refresh()

    def refresh(self) -> None:
        if self._run_id is None or self._loading == self._revision:
            return
        revision, run_id, page = self._revision, self._run_id, self._log_page
        self._loading = revision

        def read():
            return (
                self._tasks.get_run(run_id), self._runs.get_snapshot(run_id),
                self._results.list_logs(run_id, limit=_LOG_LIMIT, offset=page * _LOG_LIMIT),
            )

        self._queries.submit(read, lambda data: self._ready(revision, data), lambda exc: self._error(revision, exc))

    def _ready(self, revision: int, payload) -> None:
        if revision != self._revision:
            return
        self._loading = None
        report, self._snapshot, logs = payload
        self.report = report
        badge_value(self.badge, report.status)
        self.picker.update_status(report.run_id, report.status)
        strategy = "广度优先" if self._snapshot.strategy == "BFS" else "深度优先"
        self.identity.set_full_text(f"运行 #{report.run_id}  ·  {self._snapshot.strategy} {strategy}")
        self.seed.set_full_text(self._snapshot.seed_url)
        self.reason.setText(_finish_message(report))
        self._set_stats(report.stats)
        self._update_time()
        if report.finish_reason is not None:
            self._set_current("", "")
        elif self._events is not None and self._events[0] == report.run_id:
            _, url, activity = self._events
            self._set_current(url, activity)
        previous = self._selected_log()
        self._log_entries = logs.items
        fill_table(self.log_table, [
            (local_time(entry.created_at), _LEVEL[entry.level],
             _LOG_EVENTS.get(entry.event_code, entry.event_code), entry.message)
            for entry in logs.items
        ])
        for index, entry in enumerate(logs.items):
            self.log_table.item(index, 2).setToolTip(plain_tooltip(entry.event_code))
            if previous is not None and previous.id == entry.id:
                self.log_table.selectRow(index)
        self._log_selection_changed()
        self.log_count.setText(f"{logs.total} 条日志")
        self.pager.note.setText("" if logs.items else "此运行暂无日志。")
        self.pager.update_count(logs.total, self._log_page, _LOG_LIMIT)
        self._sync_buttons()

    def _selected_log(self) -> LogRecord | None:
        row = self.log_table.currentRow()
        return self._log_entries[row] if 0 <= row < len(self._log_entries) else None

    def _log_selection_changed(self) -> None:
        self.log_details.setEnabled(self._selected_log() is not None)

    def _show_log(self) -> None:
        entry = self._selected_log()
        if entry is not None:
            title = _LOG_EVENTS.get(entry.event_code, entry.event_code)
            body = f"{local_time(entry.created_at)}  ·  {_LEVEL[entry.level]}\n{entry.event_code}\n\n{entry.message}"
            show_text_details(self, f"运行日志 · {title}", body)

    def _error(self, revision: int, exc: Exception) -> None:
        if revision == self._revision:
            self._loading = None
            self.reason.setText(query_error(exc))

    def _tick(self) -> None:
        self._update_time()
        if self._run_id is not None and (self.report is None or self.report.finish_reason is None):
            self.refresh()

    def _update_time(self) -> None:
        if self.report is None:
            return
        first, last = self.report.started_at, self.report.ended_at
        elapsed = "—"
        if first:
            finish = datetime.fromisoformat(last) if last else datetime.now(timezone.utc)
            seconds = max(0, int((finish - datetime.fromisoformat(first)).total_seconds()))
            elapsed = f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}"
        self.times.setText(f"开始  {local_time(first)}   ·   结束  {local_time(last)}   ·   耗时  {elapsed}")

    def _set_stats(self, stats: RunStats | None) -> None:
        for key, value in self.metrics.items():
            if stats is None:
                text = "—"
            elif key == "budget":
                text = f"{stats.attempted} / {self._snapshot.max_pages}" if self._snapshot else str(stats.attempted)
            else:
                text = str(getattr(stats, key))
            value.setText(text)

    def _set_current(self, url: str, activity: str) -> None:
        self._url = url
        self.current.set_full_text(f"{url}  ·  {activity}" if url else "—")
        self.copy.setEnabled(bool(url) or self._snapshot is not None)
        self.copy.setToolTip("复制当前网址" if url else "复制起始网址")

    def _copy_url(self) -> None:
        url = self._url or (self._snapshot.seed_url if self._snapshot else "")
        if url:
            QApplication.clipboard().setText(url)

    def _sync_buttons(self) -> None:
        report = self.report
        active = self._run_id is not None and self._controller.run_id == self._run_id
        stopping = active and (self._controller.stop_requested or (report and report.status == "STOPPING"))
        self.stop.setText("正在停止…" if stopping else "停止任务")
        self.stop.setEnabled(bool(active and not stopping and (report is None or report.finish_reason is None)))
        self.results_button.setEnabled(report is not None)
        self.analysis_button.setEnabled(report is not None and report.ended_at is not None)
        self.copy.setEnabled(bool(self._url) or self._snapshot is not None)

    def _control_changed(self) -> None:
        self._sync_buttons()
        if self.isVisible():
            self.refresh()

    @Slot(object)
    def on_event(self, event: CrawlEvent) -> None:
        if event.type in ("URL_STARTED", "URL_FINISHED") and event.url:
            status = event.extra.get("status")
            activity = {"FETCHED": "已处理", "FAILED": "请求失败", "SKIPPED": "已跳过"}.get(status, "正在处理")
            self._events = event.run_id, event.url, activity
            if event.run_id == self._run_id:
                self._set_current(event.url, activity)
        if event.run_id == self._run_id:
            if event.stats is not None:
                self._set_stats(event.stats)
            if event.type in ("RUN_STATUS", "RUN_FINISHED"):
                self.refresh()

    def _finished(self, report: RunReport | None) -> None:
        if report and self.isVisible():
            self.picker.load()

    def _show_results(self) -> None:
        if self.report:
            self.show_data.emit(self.report.task_id, self.report.run_id)

    def _show_analysis(self) -> None:
        if self.report and self.report.ended_at is not None:
            self.show_analysis.emit(self.report.task_id, self.report.run_id)
