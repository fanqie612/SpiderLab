"""Snapshot-driven record and PDF browsing using ResultService."""

from datetime import date
from pathlib import Path
from urllib.parse import urlsplit

from PySide6.QtCore import QTimer, Qt
from PySide6.QtWidgets import (
    QApplication, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView, QLineEdit,
    QPlainTextEdit, QTabWidget, QVBoxLayout, QWidget,
)

from interfaces import ArticleData, ArticleRecord, DataRecord, PdfRecord, RecordData
from services.results import ResultService
from services.tasks import TaskService
from ui.theme import ComboBox, button, icon, label
from ui.worker import Queries, query_error
from ui.workspace import ElidedLabel, Pager, RunPicker, Workspace, fill_table, record_value_text, surface, table


_LIMIT = 25
_ARTICLE_HEADERS = ("标题", "作者", "发表时间", "来源域名")


class ArticleDialog(QDialog):
    def __init__(self, article: ArticleData, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("文章详情 · SpiderLab")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(560, 365)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 20, 24, 20)
        layout.setSpacing(10)
        layout.addWidget(ElidedLabel(article.title or "无标题", "section"))
        layout.addWidget(label(
            f"{article.author or '未知作者'}   ·   {article.published_at or article.published_raw or '未提取发表时间'}", "small",
        ))
        layout.addWidget(label("摘要", "field"))
        summary = QPlainTextEdit()
        summary.setPlainText(article.summary or "—")
        summary.setReadOnly(True)
        summary.setAccessibleName("摘要")
        layout.addWidget(summary, 1)
        layout.addWidget(label("关键词", "field"))
        layout.addWidget(ElidedLabel("、".join(article.keywords) or "—"))
        layout.addWidget(label("来源网址", "field"))
        layout.addWidget(ElidedLabel(article.source_url, "small"))
        footer = QHBoxLayout()
        footer.addStretch()
        copy_url = button("复制来源网址")
        copy_url.clicked.connect(lambda: QApplication.clipboard().setText(article.source_url))
        footer.addWidget(copy_url)
        close = button("关闭", "primary")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        layout.addLayout(footer)


class RecordDialog(QDialog):
    def __init__(self, record: RecordData, fields: tuple[str, ...], parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("记录详情 · SpiderLab")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.resize(565, 385)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(23, 19, 23, 19)
        layout.addWidget(label("记录详情", "title"))
        values = QPlainTextEdit()
        values.setAccessibleName("字段值")
        values.setReadOnly(True)
        values.setPlainText("\n\n".join(f"{name}\n{record_value_text(record.fields.get(name))}" for name in fields))
        layout.addWidget(values, 1)
        layout.addWidget(label("来源网址", "field"))
        layout.addWidget(ElidedLabel(record.source_url, "small"))
        footer = QHBoxLayout()
        footer.addStretch()
        copy = button("复制来源网址")
        copy.clicked.connect(lambda: QApplication.clipboard().setText(record.source_url))
        footer.addWidget(copy)
        close = button("关闭", "primary")
        close.clicked.connect(self.accept)
        footer.addWidget(close)
        layout.addLayout(footer)


def show_record_details(record: ArticleData | RecordData, fields: tuple[str, ...], parent: QWidget) -> None:
    if isinstance(record, RecordData) and record.kind == "article":
        record = record.as_article()
    dialog = ArticleDialog(record, parent) if isinstance(record, ArticleData) else RecordDialog(record, fields, parent)
    dialog.exec()
    dialog.deleteLater()


class DataPage(Workspace):
    def __init__(self, tasks: TaskService, results: ResultService, queries: Queries) -> None:
        super().__init__("数据中心", "按历史运行查看采集结果、来源网址和 PDF 链接。")
        self._results, self._queries = results, queries
        self._run_id: int | None = None
        self._rows: tuple[ArticleRecord | DataRecord | PdfRecord, ...] = ()
        self._record_fields: tuple[str, ...] | None = None
        self._page = 0
        self._revision = 0
        self._exporting = False
        self._loaded = False
        self.picker = RunPicker(tasks, queries, "data")
        self.picker.selected.connect(self._select_run)
        self.body.addWidget(self.picker)

        results_card, card = surface()
        self.tabs = QTabWidget()
        self.tabs.setDocumentMode(True)
        self.tabs.tabBar().setDrawBase(False)
        self.tabs.setObjectName("dataTabs")
        card.addWidget(self.tabs, 1)
        articles = QWidget()
        articles_layout = QVBoxLayout(articles)
        articles_layout.setContentsMargins(0, 0, 0, 0)
        articles_layout.setSpacing(0)
        filters = QGridLayout()
        filters.setContentsMargins(14, 10, 14, 10)
        filters.setHorizontalSpacing(8)
        filters.setVerticalSpacing(7)
        self.keyword = QLineEdit()
        self.keyword.setPlaceholderText("搜索文章标题")
        self.keyword.setAccessibleName("搜索文章标题")
        self.keyword.setClearButtonEnabled(True)
        self.keyword.setObjectName("articleSearch")
        self.keyword.addAction(icon("search"), QLineEdit.ActionPosition.LeadingPosition)
        filters.addWidget(self.keyword, 0, 0, 1, 5)
        self.export = button("导出 CSV", "primary")
        self.export.setObjectName("exportCsv")
        self.export.clicked.connect(self._export)
        filters.addWidget(self.export, 0, 5)
        self.date_label = label("发表日期", "small")
        filters.addWidget(self.date_label, 1, 0)
        self.after = self._date_input("起始日期")
        self.before = self._date_input("截止日期")
        filters.addWidget(self.after, 1, 1)
        self.date_to = label("至", "small")
        filters.addWidget(self.date_to, 1, 2)
        filters.addWidget(self.before, 1, 3)
        self.sort = ComboBox()
        self.sort.setAccessibleName("排序")
        self.sort.addItem("最近添加", "newest")
        self.sort.addItem("发表时间", "published")
        self.sort.setMaximumWidth(160)
        filters.addWidget(self.sort, 1, 4, 1, 2, Qt.AlignmentFlag.AlignLeft)
        filters.setColumnStretch(4, 1)
        articles_layout.addLayout(filters)
        self.articles = table(_ARTICLE_HEADERS)
        self.articles.setObjectName("articlesTable")
        self.articles.setMinimumHeight(155)
        self.articles.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.articles.cellDoubleClicked.connect(lambda _row, _col: self._details())
        self.articles.itemSelectionChanged.connect(self._sync_actions)
        articles_layout.addWidget(self.articles, 1)
        self.tabs.addTab(articles, "文章")

        pdfs = QWidget()
        pdf_layout = QVBoxLayout(pdfs)
        pdf_layout.setContentsMargins(0, 0, 0, 0)
        self.pdfs = table(("PDF 链接",))
        self.pdfs.setObjectName("pdfTable")
        self.pdfs.setMinimumHeight(155)
        self.pdfs.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.pdfs.itemSelectionChanged.connect(self._sync_actions)
        pdf_layout.addWidget(self.pdfs)
        self.tabs.addTab(pdfs, "PDF 链接")

        actions = QHBoxLayout()
        actions.setContentsMargins(14, 6, 14, 0)
        actions.setSpacing(8)
        self.feedback = label("", "small")
        self.feedback.setObjectName("dataFeedback")
        self.feedback.setWordWrap(True)
        actions.addWidget(self.feedback, 1)
        self.details = button("查看详情")
        self.details.setObjectName("articleDetails")
        self.details.clicked.connect(self._details)
        actions.addWidget(self.details)
        self.copy = button("复制 PDF 链接")
        self.copy.clicked.connect(self._copy_pdf)
        actions.addWidget(self.copy)
        card.addLayout(actions)
        self.pager = Pager(self._move)
        card.addWidget(self.pager)
        self.body.addWidget(results_card, 1)
        self._timer = QTimer(self, singleShot=True, interval=220)
        self._timer.timeout.connect(self._filters_changed)
        for widget in (self.keyword, self.after, self.before):
            widget.textChanged.connect(self._queue_filter)
            widget.returnPressed.connect(self._filters_changed)
        self.sort.currentIndexChanged.connect(lambda _: self._filters_changed())
        self.tabs.currentChanged.connect(lambda _: self._filters_changed())
        self.set_compact(False)
        self._sync_actions()

    @staticmethod
    def _date_input(name: str) -> QLineEdit:
        widget = QLineEdit()
        widget.setPlaceholderText("YYYY-MM-DD")
        widget.setAccessibleName(name)
        widget.setMaximumWidth(122)
        widget.setMaxLength(10)
        return widget

    def set_compact(self, compact: bool) -> None:
        super().set_compact(compact)
        self._compact_table = compact
        self._column_widths()

    def _column_widths(self) -> None:
        if self._record_fields:
            base = 125 if self._compact_table else 150
            for column in range(len(self._record_fields)):
                self.articles.setColumnWidth(column, base)
            self.articles.setColumnWidth(0, 222 if self._compact_table else 288)
            self.articles.setColumnWidth(self.articles.columnCount() - 1, 230)
            return
        compact = self._compact_table
        for column, width in enumerate((91, 100, 112) if compact else (135, 148, 165), start=1):
            self.articles.setColumnWidth(column, width)

    def open(self, task_id: int | None = None, run_id: int | None = None) -> None:
        self.picker.load(task_id, run_id)

    def suspend(self) -> None:
        self._timer.stop()

    def _select_run(self, run_id: int | None) -> None:
        if run_id != self._run_id:
            self._record_fields = None
            self.keyword.clear()
            self.after.clear()
            self.before.clear()
        self._run_id = run_id
        if run_id is None:
            self._configure_columns(())
        self._filters_changed()

    def _configure_columns(self, fields: tuple[str, ...]) -> None:
        headers = (*fields, "来源网址") if fields else _ARTICLE_HEADERS
        self.articles.setColumnCount(len(headers))
        self.articles.setHorizontalHeaderLabels(headers)
        header = self.articles.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeMode.Interactive)
        if not fields:
            header.setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        header.setStretchLastSection(bool(fields))
        self.tabs.setTabText(0, "采集记录" if fields else "文章")
        prompt = "搜索任意字段值" if fields else "搜索文章标题"
        self.keyword.setPlaceholderText(prompt)
        self.keyword.setAccessibleName(prompt)
        for widget in (self.date_label, self.after, self.date_to, self.before, self.sort):
            widget.setVisible(not fields)
        self._column_widths()

    def _fields_ready(self, revision: int, fields: tuple[str, ...]) -> None:
        if revision == self._revision:
            self._record_fields = fields
            self._configure_columns(fields)
            self.refresh()

    def _filters(self) -> tuple[str, dict]:
        if self._record_fields:
            return self.keyword.text().strip(), {}
        try:
            since = date.fromisoformat(self.after.text().strip()) if self.after.text().strip() else None
            until = date.fromisoformat(self.before.text().strip()) if self.before.text().strip() else None
        except ValueError as exc:
            raise ValueError("发表日期请使用 YYYY-MM-DD 格式。") from exc
        if since and until and since > until:
            raise ValueError("起始日期须早于或等于截止日期。")
        return self.keyword.text().strip(), {
            "published_from": since, "published_to": until, "sort": self.sort.currentData(),
        }

    def _filters_changed(self) -> None:
        self._timer.stop()
        self._page = 0
        self.feedback.clear()
        self.refresh()

    def _queue_filter(self) -> None:
        self._loaded = False
        self._sync_actions()
        self._timer.start()

    def _move(self, direction: int) -> None:
        self._page = max(0, self._page + direction)
        self.refresh()

    def refresh(self) -> None:
        self._revision += 1
        self._loaded = False
        revision, run_id, page = self._revision, self._run_id, self._page
        article_tab = self.tabs.currentIndex() == 0
        self._rows = ()
        current = self.articles if article_tab else self.pdfs
        fill_table(current, [])
        self.pager.update_count(0, 0, _LIMIT)
        if run_id is None:
            self.pager.note.setText("请选择任务及运行。")
            self._sync_actions()
            return
        if self._record_fields is None:
            self.pager.note.setText("正在读取运行配置…")
            self._sync_actions()
            self._queries.submit(
                lambda: self._results.record_field_names(run_id),
                lambda fields: self._fields_ready(revision, fields),
                lambda error: self._error(revision, error),
            )
            return
        if article_tab:
            try:
                keyword, filters = self._filters()
            except ValueError as exc:
                self.pager.note.setText(str(exc))
                self._sync_actions()
                return
            query = self._results.list_records if self._record_fields else self._results.list_articles
            operation = lambda: query(
                run_id, keyword, limit=_LIMIT, offset=page * _LIMIT, **filters,
            )
        else:
            operation = lambda: self._results.list_pdf_links(run_id, limit=_LIMIT, offset=page * _LIMIT)
        self.pager.note.setText("正在读取结果…")
        self._sync_actions()
        self._queries.submit(
            operation, lambda value: self._ready(revision, article_tab, value),
            lambda error: self._error(revision, error),
        )

    def _ready(self, revision: int, article_tab: bool, page) -> None:
        if revision != self._revision:
            return
        self._loaded = not self._timer.isActive()
        self._rows = page.items
        if article_tab and self._record_fields:
            fill_table(self.articles, [
                tuple(record_value_text(row.data.fields.get(name)) for name in self._record_fields)
                + (row.data.source_url,) for row in page.items
            ])
            empty = "未找到符合条件的记录。" if self.keyword.text().strip() else "本次运行暂无采集记录。"
        elif article_tab:
            fill_table(self.articles, [(
                row.data.title or "—", row.data.author or "—",
                row.data.published_at.replace("T", " ", 1)[:16] if row.data.published_at else row.data.published_raw or "—",
                urlsplit(row.data.source_url).hostname or row.data.source_url,
            ) for row in page.items])
            if self.keyword.text().strip() or self.after.text() or self.before.text():
                empty = "未找到符合筛选条件的文章。"
            else:
                empty = "本次运行暂无已提取文章。可在「运行详情」查看抓取统计和日志。"
        else:
            fill_table(self.pdfs, [(row.pdf_url,) for row in page.items])
            empty = "本次运行暂无 PDF 链接。"
        self.pager.note.setText(f"共 {page.total} 条记录" if page.total else empty)
        self.pager.update_count(page.total, self._page, _LIMIT)
        self._sync_actions()

    def _error(self, revision: int, error: Exception) -> None:
        if revision == self._revision:
            self.pager.note.setText(query_error(error))
            self._sync_actions()

    def _sync_actions(self) -> None:
        article_tab = self.tabs.currentIndex() == 0
        self.details.setVisible(article_tab)
        self.copy.setVisible(not article_tab)
        self.details.setEnabled(article_tab and 0 <= self.articles.currentRow() < len(self._rows))
        self.copy.setEnabled(not article_tab and 0 <= self.pdfs.currentRow() < len(self._rows))
        valid = False
        valid = article_tab and self._loaded and self._run_id is not None
        self.export.setEnabled(valid and not self._exporting)

    def _details(self) -> None:
        row = self.articles.currentRow()
        if self.tabs.currentIndex() != 0 or not 0 <= row < len(self._rows):
            return
        record = self._rows[row]
        if isinstance(record, ArticleRecord):
            show_record_details(record.data, (), self)
        elif isinstance(record, DataRecord):
            show_record_details(record.data, self._record_fields, self)

    def _copy_pdf(self) -> None:
        row = self.pdfs.currentRow()
        if 0 <= row < len(self._rows) and isinstance(record := self._rows[row], PdfRecord):
            QApplication.clipboard().setText(record.pdf_url)
            self.feedback.setText("已复制 PDF 链接。")

    def _export(self) -> None:
        run_id = self._run_id
        if run_id is None or not self._loaded:
            return
        try:
            keyword, filters = self._filters()
        except ValueError as exc:
            self.feedback.setText(str(exc))
            return
        export = self._results.export_records_csv if self._record_fields else self._results.export_csv
        noun = "记录" if self._record_fields else "文章"
        target, _ = QFileDialog.getSaveFileName(
            self, "导出当前筛选结果", f"SpiderLab-run-{run_id}.csv", "CSV 文件 (*.csv)",
        )
        if not target:
            return
        self._exporting = True
        self.feedback.setText("正在导出当前筛选结果…")
        self._sync_actions()
        self._queries.submit(
            lambda: export(run_id, Path(target), keyword, **filters),
            lambda count: self._export_done(f"已导出 {count} 条{noun}到 {Path(target).name}。"),
            lambda error: self._export_done(f"导出失败。{query_error(error)}"),
        )

    def _export_done(self, message: str) -> None:
        self._exporting = False
        self.feedback.setText(message)
        self._sync_actions()
