"""Edit existing collection rules against a single controlled page snapshot."""

from dataclasses import replace
import json
import logging

from PySide6.QtCore import Qt
from PySide6.QtWidgets import (
    QDialog, QHBoxLayout, QLineEdit, QMessageBox, QPlainTextEdit, QSplitter, QStackedWidget,
    QTabWidget, QVBoxLayout, QWidget,
)

from core.http import FetchError
from interfaces import ExtractionRules, TaskDraft
from services.tasks import TaskValidationError, preview_snapshot
from ui.theme import button, label
from ui.visual_rules.browser import SnapshotView
from ui.visual_rules.editor import RuleEditor
from ui.worker import RunController, query_error
from ui.workspace import ElidedLabel


_LOG = logging.getLogger(__name__)


class VisualDesigner(QDialog):
    def __init__(self, controller: RunController, draft: TaskDraft, rules: ExtractionRules, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("可视化规则设计器 · SpiderLab")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumSize(665, 440)
        screen = parent.screen().availableGeometry()
        self.resize(min(1100, screen.width() - 42), min(715, screen.height() - 45))
        self._controller, self._draft, self._initial = controller, draft, rules
        self._pending: object | None = None
        self._request_url: str | None = None
        self._highlight_ids: tuple[str, ...] = ()
        self._current_url: str | None = None
        self.view: SnapshotView | None = None
        self.applied_rules: ExtractionRules | None = None

        layout = QVBoxLayout(self)
        layout.setContentsMargins(19, 14, 19, 14)
        layout.setSpacing(8)
        layout.addWidget(label("可视化规则设计器", "title"))
        address = QHBoxLayout()
        self.url = QLineEdit(draft.seed_url)
        self.url.setObjectName("designerUrl")
        self.url.setAccessibleName("快照网址")
        self.url.setPlaceholderText("输入静态网页网址")
        self.url.textChanged.connect(self._url_changed)
        self.url.returnPressed.connect(self._load)
        address.addWidget(self.url, 1)
        self.load_button = button("加载快照")
        self.load_button.setObjectName("loadSnapshot")
        self.load_button.clicked.connect(self._load)
        address.addWidget(self.load_button)
        layout.addLayout(address)

        self.status = label("加载一个网页，从快照中选取字段和后续链接。", "small")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.source = ElidedLabel("", "small")
        self.source.hide()
        layout.addWidget(self.source)
        panes = QSplitter(Qt.Orientation.Horizontal)
        panes.setChildrenCollapsible(False)
        layout.addWidget(panes, 1)

        self.preview = QStackedWidget()
        placeholder = label("等待加载静态快照", "small")
        placeholder.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.preview.addWidget(placeholder)
        panes.addWidget(self.preview)
        self.tabs = QTabWidget()
        self.tabs.setMinimumWidth(338)
        self.editor = RuleEditor(rules, lambda: self.tabs.setCurrentWidget(self.editor.result))
        self.editor.highlight.connect(self._highlight)
        self.details = QPlainTextEdit("点击快照中的元素查看原始内容。")
        self.details.setReadOnly(True)
        self.tabs.addTab(self.editor, "采集规则")
        self.tabs.addTab(self.details, "元素详情")
        self.tabs.addTab(self.editor.result, "验证结果")
        panes.addWidget(self.tabs)
        panes.setSizes([525, 530])

        footer = QHBoxLayout()
        self.toggle = button("显示高亮", "matchToggle")
        self.toggle.setToolTip("显示或隐藏已计算的匹配范围。")
        self.toggle.setCheckable(True)
        self.toggle.setChecked(True)
        self.toggle.toggled.connect(self._mark)
        self.toggle.setEnabled(False)
        footer.addWidget(self.toggle)
        footer.addStretch(1)
        self.cancel = button("取消")
        self.cancel.clicked.connect(self.reject)
        footer.addWidget(self.cancel)
        self.apply = button("应用到任务", "primary")
        self.apply.setObjectName("applyVisualRules")
        self.apply.setEnabled(False)
        self.apply.setToolTip("加载当前网址的快照后可以应用规则。")
        self.apply.clicked.connect(self._apply)
        footer.addWidget(self.apply)
        layout.addLayout(footer)
        self._controller.snapshot_finished.connect(self._received)

    def _url_changed(self) -> None:
        if self._pending is not None:
            self._request_url = None
            self._controller.cancel_preview(self._pending)
            message = "网址已修改，正在结束上一项加载…"
        else:
            message = "网址已修改，请加载新的快照。"
        self._clear_view()
        self.status.setText(message)

    def _clear_view(self) -> None:
        self._current_url = None
        self._highlight_ids = ()
        self.source.hide()
        self.apply.setEnabled(False)
        self.apply.setToolTip("加载当前网址的快照后可以应用规则。")
        self.toggle.setEnabled(False)
        self.editor.bind_snapshot(None, set())
        self.details.setPlainText("点击快照中的元素查看原始内容。")
        if self.view is not None:
            view, self.view = self.view, None
            self.preview.removeWidget(view)
            view.dispose()
            view.deleteLater()

    def _load(self) -> None:
        if self._pending is not None:
            return
        address = self.url.text().strip()
        if not address:
            self.status.setText("请输入快照网址。")
            self.url.setFocus()
            return
        self._clear_view()
        try:
            draft = replace(self._draft, name="", seed_url=self._draft.seed_url or address)
            snapshot = preview_snapshot(draft, ExtractionRules())
            self._pending = self._controller.design_snapshot(snapshot, address)
        except (TaskValidationError, RuntimeError) as error:
            self.status.setText(str(error))
            return
        self._request_url = address
        self.load_button.setEnabled(False)
        self.cancel.setText("取消加载并关闭")
        self.status.setText("正在检查访问规则并读取页面…")

    def _received(self, token, snapshot, error) -> None:
        if token is not self._pending:
            return
        self._pending = None
        self.load_button.setEnabled(True)
        self.cancel.setText("取消")
        address, self._request_url = self._request_url, None
        if address != self.url.text().strip():
            self.status.setText("网址已修改，请加载新的快照。")
            return
        if error is not None:
            self.status.setText(f"{error.code} · {error}" if isinstance(error, FetchError) else query_error(error))
            return
        try:
            view = SnapshotView(snapshot, self.preview)
        except (ImportError, OSError, RuntimeError):
            _LOG.exception("无法初始化 WebEngine 规则设计器")
            self.status.setText("无法初始化网页预览。可以返回任务表单继续手动配置。")
            return
        self.view = view
        view.ready.connect(self._ready)
        view.failed.connect(self._view_failed)
        view.picked.connect(self._picked)
        self._current_url = address
        self.source.set_full_text("已读取 · " + snapshot.response.requested_url)
        self.source.show()
        self.preview.addWidget(view)
        self.preview.setCurrentWidget(view)
        self.status.setText("正在显示静态快照…")
        view.start()

    def _ready(self, ids: set[str]) -> None:
        if self.sender() is not self.view:
            return
        snapshot = self.view.snapshot
        self.editor.bind_snapshot(snapshot, ids)
        self.apply.setEnabled(True)
        self.apply.setToolTip("验证规则后回填到任务表单。")
        self.toggle.setEnabled(True)
        skipped = len(snapshot.nodes) - len(ids)
        self.status.setText(f"浏览器调整了网页结构，{skipped} 个无法可靠定位的源元素已禁用选取。" if skipped
                            else "快照已加载。点击元素选取，或编辑现有规则。")

    def _view_failed(self, message: str) -> None:
        if self.sender() is self.view:
            self._clear_view()
            self.status.setText(message)

    def _picked(self, identity: str) -> None:
        if self.sender() is not self.view:
            return
        try:
            pick = self.view.snapshot.pick(identity)
        except (FetchError, ValueError) as error:
            self.details.setPlainText(str(error))
            self.tabs.setCurrentWidget(self.details)
            return
        self.editor.set_pick(identity, pick)
        attributes = json.dumps(pick.attributes, ensure_ascii=False, indent=2)
        values = json.dumps(pick.values, ensure_ascii=False, indent=2)
        self.details.setPlainText(f"元素  <{pick.tag}>\n\n文本\n{pick.text or '—'}\n\n"
                                  f"HTML 属性\n{attributes}\n\n现有采集引擎验证\n{values}")

    def _highlight(self, ids: tuple[str, ...]) -> None:
        self._highlight_ids = ids
        self._mark()

    def _mark(self) -> None:
        if self.view is not None:
            self.view.highlight(self._highlight_ids if self.toggle.isChecked() else ())

    def _apply(self) -> None:
        view = self.view
        if view is None or not self.apply.isEnabled() or self._current_url != self.url.text().strip():
            return
        rules = self.editor.rules()
        if not rules.fields:
            self.status.setText("请至少添加一个自定义字段。")
            return
        if self.editor.verify() is None:
            return
        if self._initial != ExtractionRules() and self._initial != rules:
            yes = QMessageBox.StandardButton.Yes
            no = QMessageBox.StandardButton.No
            reply = QMessageBox.question(
                self, "替换现有采集规则？", "应用会替换任务表单中的规则。保存任务后，新规则才会生效。",
                yes | no, no,
            )
            if reply != yes or self.view is not view:
                return
        self.applied_rules = rules
        self.accept()

    def done(self, result: int) -> None:
        if self._pending is not None:
            self._controller.cancel_preview(self._pending)
            self._pending = self._request_url = None
        self._clear_view()
        super().done(result)
