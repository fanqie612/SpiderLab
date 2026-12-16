"""Read-only presentation of an already extracted visual rule check."""

import json

from PySide6.QtCore import Qt
from PySide6.QtWidgets import QHBoxLayout, QHeaderView, QScrollArea, QTabWidget, QVBoxLayout, QWidget

from core.visual_recommendation import RuleCheck
from ui.data import show_record_details
from ui.theme import button, label
from ui.workspace import fill_table, record_value_text, show_text_details, table


_RECORD_LIMIT = 12
_LINK_LIMIT = 15


class RuleResults(QWidget):
    def __init__(self) -> None:
        super().__init__()
        self._records = ()
        self._fields = ()
        self._targets = ()
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        content = QWidget()
        scroll.setWidget(content)
        outer.addWidget(scroll)
        layout = QVBoxLayout(content)
        layout.setContentsMargins(8, 8, 8, 0)
        layout.setSpacing(7)
        self.summary = label("", "section")
        self.summary.setWordWrap(True)
        layout.addWidget(self.summary)
        self.feedback = label("", "small")
        self.feedback.setTextFormat(Qt.TextFormat.PlainText)
        self.feedback.setWordWrap(True)
        layout.addWidget(self.feedback)

        self.statistics = table(("字段", "非空", "未匹配", "歧义"))
        header = self.statistics.horizontalHeader()
        header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.statistics.verticalHeader().setDefaultSectionSize(30)
        self.statistics.horizontalHeaderItem(2).setToolTip("没有命中字段元素的范围数。")
        for col in range(1, 4):
            self.statistics.setColumnWidth(col, 62)
        layout.addWidget(self.statistics)

        self.tabs = QTabWidget()
        layout.addWidget(self.tabs, 1)
        records = QWidget()
        record_layout = QVBoxLayout(records)
        record_layout.setContentsMargins(0, 5, 0, 0)
        record_actions = QHBoxLayout()
        self.record_count = label("", "small")
        self.record_count.setWordWrap(True)
        record_actions.addWidget(self.record_count, 1)
        self.details = button("查看全文", "ghost")
        self.details.clicked.connect(self._show_record)
        record_actions.addWidget(self.details)
        self.raw = button("查看原始 JSON", "ghost")
        self.raw.clicked.connect(self._show_json)
        record_actions.addWidget(self.raw)
        record_layout.addLayout(record_actions)
        self.records = table(())
        self.records.horizontalHeader().setMinimumSectionSize(96)
        self.records.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.records.setMinimumHeight(145)
        self.records.itemSelectionChanged.connect(self._update_actions)
        self.records.cellDoubleClicked.connect(self._show_record)
        record_layout.addWidget(self.records, 1)
        self.tabs.addTab(records, "数据预览")

        links = QWidget()
        link_layout = QVBoxLayout(links)
        link_layout.setContentsMargins(0, 5, 0, 0)
        self.link_count = label("", "small")
        self.link_count.setWordWrap(True)
        link_layout.addWidget(self.link_count)
        self.links = table(("类型", "目标网址"))
        self.links.setColumnWidth(0, 65)
        self.links.setMinimumHeight(145)
        self.links.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.links.cellDoubleClicked.connect(self._show_link)
        link_layout.addWidget(self.links, 1)
        self.tabs.addTab(links, "链接目标")
        self.clear()

    def clear(self, error: str = "") -> None:
        self._records = self._fields = self._targets = ()
        self.summary.clear()
        self.summary.hide()
        self.feedback.setText(error or "验证后在这里查看原始 HTML 的采集结果。")
        self.statistics.hide()
        self.tabs.hide()
        fill_table(self.statistics, [])
        fill_table(self.records, [])
        fill_table(self.links, [])

    def show_report(self, report: RuleCheck) -> None:
        result = report.result
        self.summary.setText(f"匹配容器 {result.matched_records} 个 · 实际提取 {len(result.records)} 条")
        self.summary.show()
        notes = ["页面符合收录条件。" if result.page_matched else "页面未命中收录条件，仍可发现链接。"]
        if result.page_matched and not result.records:
            notes.append("没有匹配容器。" if not result.matched_records else "所有提取值均为空。")
        if any(field.missing for field in report.fields):
            notes.append("部分字段未匹配。")
        if any(field.ambiguous for field in report.fields):
            notes.append("歧义字段使用提取器命中的首个元素。")
        if report.nested:
            notes.append("容器存在嵌套，记录可能重叠。")
        self.feedback.setText(" ".join(notes))

        fill_table(self.statistics, [
            (field.name, str(field.nonempty), str(field.missing), str(field.ambiguous))
            for field in report.fields
        ])
        self.statistics.setVisible(bool(report.fields))
        self.statistics.setFixedHeight(36 + min(len(report.fields), 3) * 30 + 2)

        self._records = result.records[:_RECORD_LIMIT]
        self._fields = tuple(field.name for field in report.fields)
        if self._records and not self._fields:
            self._fields = tuple(self._records[0].fields)
        self.records.setColumnCount(len(self._fields))
        self.records.setHorizontalHeaderLabels(self._fields)
        fill_table(self.records, [
            tuple(record_value_text(record.fields.get(field)) for field in self._fields)
            for record in self._records
        ])
        self.record_count.setText(f"显示 {len(self._records)} / {len(result.records)} 条（上限 {_RECORD_LIMIT}）")
        self.raw.setEnabled(bool(self._records))

        total = len(result.html_links) + len(result.pdf_links)
        self._targets = tuple([("网页", url) for url in result.html_links[:_LINK_LIMIT]] + [
            ("PDF", url) for url in result.pdf_links[:max(0, _LINK_LIMIT - len(result.html_links))]
        ])
        fill_table(self.links, list(self._targets))
        mode = f"CSS 匹配 {report.links.count} 个元素" if report.links else "默认发现"
        self.link_count.setText(f"{mode} · 显示 {len(self._targets)} / {total} 个目标（上限 {_LINK_LIMIT}）")
        self._update_actions()
        self.tabs.show()

    def _update_actions(self) -> None:
        self.details.setEnabled(0 <= self.records.currentRow() < len(self._records))

    def _show_record(self) -> None:
        row = self.records.currentRow()
        if 0 <= row < len(self._records):
            show_record_details(self._records[row], self._fields, self)

    def _show_json(self) -> None:
        if self._records:
            payload = json.dumps([dict(record.fields) for record in self._records], ensure_ascii=False, indent=2)
            show_text_details(self, "原始 JSON · 预览样本", payload)

    def _show_link(self, row: int, _column: int) -> None:
        show_text_details(self, "完整链接目标", self._targets[row][1])
