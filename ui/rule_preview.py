"""Interactive one-page rule preview."""

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QDialog, QHBoxLayout, QHeaderView, QLineEdit, QVBoxLayout, QWidget

from core.http import FetchError
from interfaces import RecordData, TaskSnapshot
from ui.data import show_record_details
from ui.theme import button, label
from ui.worker import RunController, query_error
from ui.workspace import ElidedLabel, fill_table, record_value_text, table


_ARTICLE_FIELDS = ("title", "author", "summary", "keywords", "published_at")
_ARTICLE_HEADERS = ("标题", "作者", "摘要", "关键词", "发表时间")
_PREVIEW_ROWS = 30


class RulePreview(QDialog):
    def __init__(self, controller: RunController, snapshot: TaskSnapshot, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("规则预览 · SpiderLab")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumSize(430, 330)
        self.resize(710, 445)
        self._controller, self._snapshot = controller, snapshot
        self._pending = False
        self._rows: tuple[RecordData, ...] = ()
        self._fields = tuple(field.name for field in snapshot.rules.fields) or _ARTICLE_FIELDS

        layout = QVBoxLayout(self)
        layout.setContentsMargins(22, 18, 22, 18)
        layout.setSpacing(10)
        layout.addWidget(label("规则预览", "title"))
        intro = label("用真实网页测试当前规则。仅检查一个页面，不启动任务或保存结果。", "small")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        inputs = QHBoxLayout()
        self.url = QLineEdit(snapshot.seed_url)
        self.url.setObjectName("previewUrl")
        self.url.setAccessibleName("预览网址")
        self.url.setPlaceholderText("输入与起始网址同主机的测试页面")
        self.url.returnPressed.connect(self._run)
        inputs.addWidget(self.url, 1)
        self.run = button("执行预览", "primary")
        self.run.setObjectName("runPreview")
        self.run.clicked.connect(self._run)
        inputs.addWidget(self.run)
        layout.addLayout(inputs)

        self.status = label("输入测试页面网址，然后执行预览。", "small")
        self.status.setObjectName("previewStatus")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.source = ElidedLabel("", "small")
        layout.addWidget(self.source)
        headers = self._fields if snapshot.rules.fields else _ARTICLE_HEADERS
        self.table = table(headers)
        self.table.setObjectName("previewResults")
        self.table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        self.table.horizontalHeader().setDefaultSectionSize(145)
        self.table.horizontalHeader().setStretchLastSection(True)
        self.table.cellDoubleClicked.connect(lambda row, _: self._show_record(row))
        layout.addWidget(self.table, 1)
        footer = QHBoxLayout()
        self.details_hint = label("双击记录查看完整内容", "small")
        self.details_hint.hide()
        footer.addWidget(self.details_hint)
        footer.addStretch()
        self.close_button = button("关闭")
        self.close_button.clicked.connect(self.reject)
        footer.addWidget(self.close_button)
        layout.addLayout(footer)
        controller.preview_finished.connect(self._finished)

    def _run(self) -> None:
        if self._pending:
            return
        if not self.url.text().strip():
            self.status.setText("请输入测试页面网址。")
            self.url.setFocus()
            return
        fill_table(self.table, [])
        self._rows = ()
        self.details_hint.hide()
        self.source.set_full_text("")
        self.status.setToolTip("")
        try:
            self._controller.preview(self._snapshot, self.url.text().strip())
        except RuntimeError as error:
            self.status.setText(str(error))
            return
        self._pending = True
        self.run.setEnabled(False)
        self.url.setEnabled(False)
        self.close_button.setText("取消预览")
        self.status.setText("正在检查访问规则并读取页面…")

    def _finished(self, payload, error) -> None:
        if not self._pending:
            return
        self._pending = False
        self.run.setEnabled(True)
        self.url.setEnabled(True)
        self.close_button.setText("关闭")
        if error is not None:
            message = f"{error.code} · {error}" if isinstance(error, FetchError) else query_error(error)
            self.status.setText(message)
            return
        url, result = payload
        self.source.set_full_text(url)
        if not result.page_matched:
            outcome = "页面未命中收录条件"
        elif not result.matched_records:
            outcome = "重复记录容器未匹配"
        elif not result.records:
            outcome = "已找到候选，字段均未提取到值"
        else:
            outcome = "页面符合收录条件"
        message = (
            f"{outcome}。候选 {result.matched_records} · 提取 {len(result.records)} · "
            f"发现页面链接 {len(result.html_links)} · PDF {len(result.pdf_links)}"
        )
        if len(result.records) > _PREVIEW_ROWS:
            message += f"。显示前 {_PREVIEW_ROWS} 条记录。"
        self.status.setText(message)
        self.status.setToolTip("；".join(result.parse_warnings))
        self._rows = result.records[:_PREVIEW_ROWS]
        self.details_hint.setVisible(bool(self._rows))
        fill_table(self.table, [
            tuple(record_value_text(record.fields.get(name)) for name in self._fields)
            for record in self._rows
        ])

    def _show_record(self, row: int) -> None:
        if 0 <= row < len(self._rows):
            show_record_details(self._rows[row], self._fields, self)

    def reject(self) -> None:
        if self._pending:
            self._pending = False
            self._controller.cancel_preview()
        super().reject()
