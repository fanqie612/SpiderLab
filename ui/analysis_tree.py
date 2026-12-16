"""Discovery tree and replay controls for one stored crawl."""

from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlsplit

from PySide6.QtCore import QPointF, QRectF, Qt
from PySide6.QtGui import QColor, QFontMetrics, QPainter, QPainterPath, QPen, QTransform
from PySide6.QtWidgets import (
    QGraphicsItem, QGraphicsScene, QGraphicsView, QHBoxLayout, QPlainTextEdit,
    QSlider, QVBoxLayout, QWidget,
)

from database.analysis import AnalysisNode, AnalysisRun
from ui.theme import BRAND_DARK, BRAND_PALE, CANVAS, INK, MUTED, PAPER, STROKE, button, label
from ui.workspace import ElidedLabel, plain_tooltip


_TREE_LIMIT = 160
_CARD_WIDTH, _CARD_HEIGHT = 174, 61
_X_STEP, _Y_STEP = 210, 76
_STATUSES = {
    "QUEUED": ("待处理", MUTED), "FETCHING": ("处理中", BRAND_DARK),
    "FETCHED": ("成功", BRAND_DARK), "FAILED": ("失败", "#B91C1C"), "SKIPPED": ("跳过", "#9A5B14"),
}


def evidence_summary(run: AnalysisRun) -> str:
    if run.unknown_visits:
        return f"有 {run.unknown_visits} 个已尝试网址缺少顺序证据。已证实序列只表示相对次序。"
    if run.evidence == "legacy":
        return "访问次序来自旧版串行页面提交日志。"
    if run.evidence == "requests":
        return "访问次序来自首次页面请求日志。"
    return "本次运行没有页面请求。"


@dataclass(frozen=True)
class _Position:
    node: AnalysisNode
    point: QPointF
    parent: int | None


def _positions(nodes: tuple[AnalysisNode, ...]) -> tuple[_Position, ...]:
    children: dict[int | None, list[AnalysisNode]] = {None: []}
    placed = {}
    for node in nodes:
        parent = node.parent_url_id if node.parent_url_id in placed else None
        children.setdefault(parent, []).append(node)
        placed[node.id] = parent
    for siblings in children.values():
        siblings.sort(key=lambda node: (node.url, node.discovery_order))
    points = {}
    next_leaf = 0

    def place(node: AnalysisNode) -> float:
        nonlocal next_leaf
        branches = [place(child) for child in children.get(node.id, ())]
        if branches:
            height = (branches[0] + branches[-1]) / 2
        else:
            height = next_leaf * _Y_STEP
            next_leaf += 1
        points[node.id] = QPointF(node.depth * _X_STEP, height)
        return height

    for root in children[None]:
        place(root)
    return tuple(_Position(node, points[node.id], placed[node.id]) for node in nodes)


class _NodeItem(QGraphicsItem):
    def __init__(
        self, node: AnalysisNode, rank: int | None, relative: bool, show_node: Callable[[AnalysisNode], None],
    ) -> None:
        super().__init__()
        self.node, self.rank = node, rank
        self._show_node = show_node
        self.setFlag(QGraphicsItem.GraphicsItemFlag.ItemIsSelectable)
        self.setToolTip(plain_tooltip(node.url))
        self.setZValue(1)
        self.caption, self.tone = _STATUSES[node.status]
        self.sequence = (
            f"{'相对' if relative else '访问'} #{rank}" if rank is not None
            else "顺序缺失" if node.attempt_count else "未请求"
        )
        url = urlsplit(node.url)
        self.title = (url.path or "/") + (f"?{url.query}" if url.query else "")

    def boundingRect(self) -> QRectF:
        return QRectF(-1, -1, _CARD_WIDTH + 2, _CARD_HEIGHT + 2)

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._show_node(self.node)

    def paint(self, painter, option, widget=None) -> None:
        selected = self.isSelected()
        painter.setPen(QPen(QColor(BRAND_DARK if selected else STROKE), 2 if selected else 1))
        painter.setBrush(QColor(BRAND_PALE if selected else PAPER))
        painter.drawRoundedRect(QRectF(0, 0, _CARD_WIDTH, _CARD_HEIGHT), 8, 8)
        painter.setPen(QColor(INK))
        font = painter.font()
        font.setPixelSize(13)
        font.setBold(True)
        painter.setFont(font)
        title = QFontMetrics(font).elidedText(self.title, Qt.TextElideMode.ElideRight, _CARD_WIDTH - 20)
        painter.drawText(QPointF(10, 24), title)
        font.setBold(False)
        font.setPixelSize(11)
        painter.setFont(font)
        painter.setPen(QColor(self.tone))
        painter.drawText(QPointF(10, 46), f"深度 {self.node.depth}  ·  {self.caption}")
        painter.setPen(QColor(BRAND_DARK if self.rank is not None else MUTED))
        painter.drawText(QRectF(91, 33, _CARD_WIDTH - 100, 18), Qt.AlignmentFlag.AlignRight, self.sequence)


class DiscoveryTree(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self.run: AnalysisRun | None = None
        self._items: dict[int, _NodeItem] = {}
        self._ranks: dict[int, int] = {}
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 8, 0, 0)
        layout.setSpacing(8)
        self.hint = label("", "small")
        self.hint.setWordWrap(True)
        layout.addWidget(self.hint)
        workspace = QHBoxLayout()
        workspace.setSpacing(10)
        self.canvas = QGraphicsView()
        self.canvas.setObjectName("discoveryTree")
        self.canvas.setMinimumSize(380, 200)
        self.canvas.setRenderHint(QPainter.RenderHint.Antialiasing)
        self.canvas.setBackgroundBrush(QColor(CANVAS))
        self.canvas.setDragMode(QGraphicsView.DragMode.ScrollHandDrag)
        self._scene = QGraphicsScene(self.canvas)
        self.canvas.setScene(self._scene)
        workspace.addWidget(self.canvas, 4)
        self.details = QPlainTextEdit()
        self.details.setObjectName("analysisNodeDetails")
        self.details.setAccessibleName("发现节点详情")
        self.details.setReadOnly(True)
        self.details.setMinimumWidth(202)
        self.details.setMaximumWidth(276)
        workspace.addWidget(self.details, 1)
        layout.addLayout(workspace, 1)

        zoom_controls = QHBoxLayout()
        zoom_controls.addWidget(label("缩放", "small"))
        self.zoom = QSlider(Qt.Orientation.Horizontal)
        self.zoom.setObjectName("treeZoom")
        self.zoom.setAccessibleName("关系树缩放")
        self.zoom.setRange(35, 175)
        self.zoom.setValue(100)
        self.zoom.setFixedWidth(115)
        self.zoom.valueChanged.connect(self._zoom)
        zoom_controls.addWidget(self.zoom)
        self.zoom_label = label("100%", "small")
        zoom_controls.addWidget(self.zoom_label)
        fit = button("适合窗口", "ghost")
        fit.clicked.connect(self._fit)
        zoom_controls.addWidget(fit)
        zoom_controls.addStretch()
        self.replay_label = ElidedLabel("", "small")
        zoom_controls.addWidget(self.replay_label, 1)
        layout.addLayout(zoom_controls)

        replay = QHBoxLayout()
        self.previous = button("上一步", "ghost")
        self.next = button("下一步")
        self.next.setObjectName("replayNext")
        self.previous.clicked.connect(lambda: self.step.setValue(self.step.value() - 1))
        self.next.clicked.connect(lambda: self.step.setValue(self.step.value() + 1))
        replay.addWidget(self.previous)
        self.step = QSlider(Qt.Orientation.Horizontal)
        self.step.setAccessibleName("访问回放步骤")
        self.step.valueChanged.connect(self._replay)
        replay.addWidget(self.step, 1)
        replay.addWidget(self.next)
        layout.addLayout(replay)
        self.set_run(None)

    def set_run(self, run: AnalysisRun | None) -> None:
        self.run = run
        self._items.clear()
        self._scene.clear()
        self._ranks = {node.id: rank for rank, node in enumerate(run.visits, 1)} if run else {}
        self.step.blockSignals(True)
        self.step.setRange(0, len(self._ranks))
        self.step.setValue(0)
        self.step.blockSignals(False)
        self.step.setEnabled(bool(self._ranks))
        if run is None:
            self.hint.setText("请选择一次已结束的运行。")
        else:
            positions = _positions(run.nodes[:_TREE_LIMIT])
            message = f"显示 {len(positions)} / {len(run.nodes)} 个发现节点。同层分支按网址排列。"
            if len(positions) < len(run.nodes):
                message += f"按发现入队号绘制前 {_TREE_LIMIT} 个节点。回放可查看其余有据可查的页面。"
            self.hint.setText(f"{message} {evidence_summary(run)}")
            points = {position.node.id: position.point for position in positions}
            for position in positions:
                item = _NodeItem(
                    position.node, self._ranks.get(position.node.id), bool(run.unknown_visits), self._show_node,
                )
                item.setPos(position.point)
                self._scene.addItem(item)
                self._items[position.node.id] = item
                if position.parent is not None:
                    start = points[position.parent] + QPointF(_CARD_WIDTH, _CARD_HEIGHT / 2)
                    end = position.point + QPointF(0, _CARD_HEIGHT / 2)
                    turn = (start.x() + end.x()) / 2
                    path = QPainterPath(start)
                    path.cubicTo(QPointF(turn, start.y()), QPointF(turn, end.y()), end)
                    self._scene.addPath(path, QPen(QColor("#94A3B8"), 1.25))
        self._scene.setSceneRect(self._scene.itemsBoundingRect().adjusted(-20, -18, 20, 18))
        self._replay(0)
        self._zoom(100)
        if len(self._items) <= 24:
            self._fit()
        elif self._items:
            self.canvas.centerOn(next(iter(self._items.values())))

    def _zoom(self, percent: int) -> None:
        self.zoom.blockSignals(True)
        self.zoom.setValue(percent)
        self.zoom.blockSignals(False)
        self.zoom_label.setText(f"{percent}%")
        self.canvas.setTransform(QTransform.fromScale(percent / 100, percent / 100))

    def _fit(self) -> None:
        if not self._items:
            return
        self.canvas.fitInView(self._scene.sceneRect(), Qt.AspectRatioMode.KeepAspectRatio)
        scale = min(100, max(self.zoom.minimum(), int(self.canvas.transform().m11() * 100)))
        self._zoom(scale)

    def _replay(self, step: int) -> None:
        total = len(self._ranks)
        self.previous.setEnabled(step > 0)
        self.next.setEnabled(step < total)
        self._scene.clearSelection()
        for item in self._items.values():
            item.setOpacity(1 if not step or item.rank is not None and item.rank <= step else 0.40)
        if step and self.run:
            node = self.run.visits[step - 1]
            item = self._items.get(node.id)
            if item is not None:
                item.setSelected(True)
                self.canvas.ensureVisible(item, 18, 18)
            self._show_node(node)
            tail = "" if item is not None else " · 节点超出绘图范围"
            self.replay_label.set_full_text(f"第 {step} / {total} 步{tail}")
        else:
            self.replay_label.set_full_text(f"总览 · {total} 个可回放页面")
            self.details.setPlainText("选择节点查看网址、访问状态与顺序。")

    def _show_node(self, node: AnalysisNode) -> None:
        rank = self._ranks.get(node.id)
        status = _STATUSES[node.status][0]
        visit = (
            f"#{rank}（相对次序）" if rank is not None and self.run.unknown_visits else
            f"#{rank}" if rank is not None else "缺少顺序证据" if node.attempt_count else "未发送页面请求"
        )
        lines = [
            "节点网址", node.url, "", f"深度  {node.depth}", f"处理状态  {status}",
            f"发现入队号  {node.discovery_order}", f"访问序号  {visit}", f"请求尝试  {node.attempt_count}",
        ]
        if node.http_status is not None:
            lines.append(f"HTTP 状态  {node.http_status}")
        if node.error_code:
            lines.append(f"事件  {node.error_code}")
        if node.final_url and node.final_url != node.url:
            lines.extend(("", "最终网址", node.final_url))
        self.details.setPlainText("\n".join(lines))
