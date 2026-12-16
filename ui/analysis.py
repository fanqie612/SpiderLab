"""Historical analysis dialog backed by read-only SQLite queries."""

from itertools import zip_longest

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QHeaderView, QTabWidget, QVBoxLayout, QWidget

from database.analysis import AnalysisRepository, AnalysisRun, differing_settings
from services.tasks import TaskService
from ui.analysis_tree import DiscoveryTree
from ui.theme import button, label
from ui.worker import Queries, query_error
from ui.workspace import Pager, RunPicker, fill_table, table


_SEQUENCE_LIMIT = 30


def _compact_table(columns: tuple[str, ...]):
    widget = table(columns)
    widget.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
    widget.verticalHeader().setDefaultSectionSize(28)
    return widget


class RunComparison(QWidget):
    def __init__(self, tasks: TaskService, queries: Queries) -> None:
        super().__init__()
        self.first: AnalysisRun | None = None
        self.second: AnalysisRun | None = None
        self._page = 0
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        self.note = label("", "small")
        self.note.setWordWrap(True)
        layout.addWidget(label("对比运行", "section"))
        self.picker = RunPicker(tasks, queries, "comparison", terminal_only=True)
        layout.addWidget(self.picker)
        layout.addWidget(self.note)

        summaries = QHBoxLayout()
        self.metrics = _compact_table(("指标", "主运行", "对比运行"))
        self.metrics.setObjectName("comparisonMetrics")
        self.metrics.setFixedHeight(151)
        self.depths = _compact_table(("深度", "主运行 · 发现 / 尝试", "对比运行 · 发现 / 尝试"))
        self.depths.setObjectName("comparisonDepths")
        self.depths.setFixedHeight(151)
        self.depths.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.depths.setColumnWidth(0, 49)
        summaries.addWidget(self.metrics, 1)
        summaries.addWidget(self.depths, 1)
        layout.addLayout(summaries)

        layout.addWidget(label("有据可查的访问序列", "section"))
        self.sequence = table(("顺位", "主运行", "对比运行"))
        self.sequence.verticalHeader().setDefaultSectionSize(29)
        self.sequence.setMinimumHeight(96)
        self.sequence.setObjectName("comparisonSequence")
        header = self.sequence.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Fixed)
        self.sequence.setColumnWidth(0, 64)
        layout.addWidget(self.sequence, 1)
        self.pager = Pager(self._move)
        layout.addWidget(self.pager)
        self.set_runs(None, None)

    @staticmethod
    def _caption(run: AnalysisRun) -> str:
        return f"#{run.report.run_id}  {run.snapshot.strategy}"

    def set_runs(self, first: AnalysisRun | None, second: AnalysisRun | None, *, error: str = "") -> None:
        self.first, self.second = first, second
        self._page = 0
        if first is None or second is None or first.report.run_id == second.report.run_id:
            self.note.setText(error or "请选择两次不同的历史运行。")
            fill_table(self.metrics, [])
            fill_table(self.depths, [])
            self._render_sequence()
            return

        names = self._caption(first), self._caption(second)
        changes = differing_settings(first.snapshot, second.snapshot)
        config = f"配置不一致 · {'、'.join(changes)}" if changes else "采集配置一致（不含策略）。"
        if first.snapshot.strategy == second.snapshot.strategy:
            config += " 两次运行策略相同。"
        gaps = [f"{self._caption(run)} 缺 {run.unknown_visits} 个网址的顺序证据" for run in (first, second)
                if run.unknown_visits]
        if gaps:
            config += f" {'、'.join(gaps)}。对应序列仅表示已证实的相对次序。"
        self.note.setText(config)
        self.metrics.setHorizontalHeaderLabels(("指标", *names))
        self.depths.setHorizontalHeaderLabels(("深度", *(f"{name} · 发现 / 尝试" for name in names)))
        self.sequence.setHorizontalHeaderLabels(("顺位", *names))
        stats = first.report.stats, second.report.stats
        fill_table(self.metrics, [
            ("发现 / 尝试", *(f"{row.discovered} / {row.attempted}" for row in stats)),
            ("成功 / 失败 / 跳过", *(f"{row.fetched} / {row.failed} / {row.skipped}" for row in stats)),
            ("提取记录 / PDF", *(f"{row.record_rows} / {row.pdf_links}" for row in stats)),
            ("运行耗时", *(f"{run.seconds:.3f} 秒" if run.seconds is not None else "—" for run in (first, second))),
        ])
        depth_maps = [{depth: f"{found} / {attempted}" for depth, found, attempted in run.depth_counts}
                      for run in (first, second)]
        fill_table(self.depths, [
            (str(depth), *(counts.get(depth, "0 / 0") for counts in depth_maps))
            for depth in sorted(depth_maps[0].keys() | depth_maps[1].keys())
        ])
        self._render_sequence()

    def _move(self, direction: int) -> None:
        self._page = max(0, self._page + direction)
        self._render_sequence()

    def _render_sequence(self) -> None:
        if self.first is None or self.second is None or self.first.report.run_id == self.second.report.run_id:
            fill_table(self.sequence, [])
            self.pager.note.clear()
            self.pager.update_count(0, 0, _SEQUENCE_LIMIT)
            return
        start = self._page * _SEQUENCE_LIMIT
        end = start + _SEQUENCE_LIMIT
        first, second = self.first.visits, self.second.visits
        fill_table(self.sequence, [
            (str(rank), left.url if left else "—", right.url if right else "—")
            for rank, (left, right) in enumerate(zip_longest(first[start:end], second[start:end]), start + 1)
        ])
        self.pager.note.setText(f"可证实 · 主运行 {len(first)} 页  /  对比运行 {len(second)} 页")
        self.pager.update_count(max(len(first), len(second)), self._page, _SEQUENCE_LIMIT)


class AnalysisDialog(QDialog):
    def __init__(
        self, tasks: TaskService, repository: AnalysisRepository, queries: Queries, parent: QWidget,
    ) -> None:
        super().__init__(parent)
        self._repository, self._queries = repository, queries
        self._revision = {"primary": 0, "comparison": 0}
        self.setWindowTitle("访问分析 · SpiderLab")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumSize(650, 500)
        screen = parent.screen().availableGeometry()
        self.resize(min(1050, screen.width() - 42), min(710, screen.height() - 50))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 19, 22, 16)
        layout.setSpacing(9)
        layout.addWidget(label("访问分析", "title"))
        explainer = label(
            "连线指向首次发现的子网址。发现入队号为库内次序，DFS 倒序插入同批兄弟链接。"
            "访问序列记录各网址首次发起页面请求的先后。", "small",
        )
        explainer.setWordWrap(True)
        layout.addWidget(explainer)
        self.picker = RunPicker(tasks, queries, "analysis", terminal_only=True)
        self.picker.selected.connect(lambda run_id: self._select("primary", run_id))
        layout.addWidget(self.picker)
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.tree = DiscoveryTree()
        self.tabs.addTab(self.tree, "发现关系与回放")
        self.comparison = RunComparison(tasks, queries)
        self.comparison.picker.selected.connect(lambda run_id: self._select("comparison", run_id))
        self.tabs.addTab(self.comparison, "运行对比")
        layout.addWidget(self.tabs, 1)
        footer = QHBoxLayout()
        footer.addStretch()
        close = button("关闭")
        close.clicked.connect(self.reject)
        footer.addWidget(close)
        layout.addLayout(footer)

    def show_run(self, task_id: int, run_id: int) -> None:
        self.tabs.setCurrentIndex(0)
        self.picker.load(task_id, run_id)
        self.comparison.picker.load(task_id)
        self.open()

    def _select(self, side: str, run_id: int | None) -> None:
        self._revision[side] += 1
        revision = self._revision[side]
        self._ready(side, revision, None, "正在读取历史记录…" if run_id is not None else "")
        if run_id is not None:
            self._queries.submit(
                lambda: self._repository.get_run(run_id),
                lambda run: self._ready(side, revision, run),
                lambda error: self._ready(side, revision, None, query_error(error)),
            )

    def _ready(self, side: str, revision: int, run: AnalysisRun | None, error: str = "") -> None:
        if revision != self._revision[side]:
            return
        if side == "primary":
            self.tree.set_run(run)
            if error:
                self.tree.hint.setText(error)
            self.comparison.set_runs(run, self.comparison.second, error=error)
        else:
            self.comparison.set_runs(self.comparison.first, run, error=error)
