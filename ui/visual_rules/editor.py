"""Prototype controls for composing existing rules from a static snapshot."""

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (
    QComboBox, QFormLayout, QHBoxLayout, QHeaderView, QLineEdit, QScrollArea,
    QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget,
)

from core.http import FetchError
from core.visual_recommendation import RuleDesigner
from interfaces import ExtractionRules, FieldRule
from ui.theme import ComboBox, button, label
from ui.visual_rules.results import RuleResults
from ui.workspace import plain_tooltip


class RuleEditor(QWidget):
    highlight = Signal(tuple)

    def __init__(self, rules: ExtractionRules, show_result) -> None:
        super().__init__()
        self.designer: RuleDesigner | None = None
        self.show_result = show_result
        self.identity = None
        self.pick = None
        self.browser_ids: set[str] = set()
        self.result = RuleResults()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        form = QWidget()
        scroll.setWidget(form)
        layout = QVBoxLayout(form)
        layout.setContentsMargins(12, 10, 12, 12)
        layout.setSpacing(9)

        layout.addWidget(label("选取字段或链接", "small"))
        input_form = QFormLayout()
        layout.addLayout(input_form)
        self.element_selector = ComboBox()
        self.element_selector.setEditable(True)
        self.element_selector.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.element_selector.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.element_selector.setMinimumContentsLength(15)
        self.element_selector.activated.connect(self.mark_selector)
        input_form.addRow("候选 CSS", self.element_selector)
        self.name = QLineEdit()
        self.name.setPlaceholderText("例如：名称")
        input_form.addRow("字段名称", self.name)
        self.attribute = ComboBox()
        self.attribute.setEditable(True)
        self.attribute.setInsertPolicy(QComboBox.InsertPolicy.NoInsert)
        self.attribute.lineEdit().setPlaceholderText("可输入其他属性名")
        self.attribute.activated.connect(self.mark_selector)
        input_form.addRow("提取内容", self.attribute)

        row = QHBoxLayout()
        layout.addLayout(row)
        self.mark_button = button("检查匹配")
        self.mark_button.setToolTip("重新检查候选 CSS、匹配数量和首个提取值。")
        self.mark_button.clicked.connect(self.mark_selector)
        row.addWidget(self.mark_button)
        self.add_button = button("写入字段")
        self.add_button.clicked.connect(self.add_field)
        row.addWidget(self.add_button)
        self.link_button = button("用作链接规则")
        self.link_button.clicked.connect(self.use_link)
        self.link_button.setEnabled(False)
        row.addWidget(self.link_button)

        self.status = label("点击左侧快照选取元素。", "small")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.table = QTableWidget(0, 3)
        self.table.setHorizontalHeaderLabels(["字段", "CSS 选择器", "属性"])
        self.table.verticalHeader().hide()
        self.table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.Stretch)
        self.table.setColumnWidth(0, 88)
        self.table.setColumnWidth(2, 72)
        self.table.horizontalHeader().setFixedHeight(30)
        self.table.verticalHeader().setDefaultSectionSize(30)
        self.table.itemChanged.connect(self.clear_candidates)
        layout.addWidget(self.table)

        row = QHBoxLayout()
        layout.addLayout(row)
        self.remove_button = button("删除字段")
        self.remove_button.clicked.connect(self.delete_field)
        self.table.itemSelectionChanged.connect(self._sync_actions)
        self.name.textChanged.connect(self._sync_actions)
        row.addWidget(self.remove_button)
        self.recommend_button = button("推荐容器")
        self.recommend_button.clicked.connect(self.recommend)
        row.addWidget(self.recommend_button)
        self.container_candidates = ComboBox()
        self.container_candidates.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.container_candidates.setMinimumContentsLength(10)
        self.container_candidates.activated.connect(self.mark_container)
        candidates = QFormLayout()
        candidates.addRow("候选容器", self.container_candidates)
        layout.addLayout(candidates)
        self.container_candidates.setToolTip("缺失是字段 CSS 未命中的次数，按所有容器和字段合计。")
        self.apply_button = button("应用候选")
        self.apply_button.setEnabled(False)
        self.apply_button.clicked.connect(self.apply_container)
        row.addWidget(self.apply_button)

        options = QFormLayout()
        layout.addLayout(options)
        self.container = QLineEdit()
        self.container.setPlaceholderText("可留空，按单条记录提取")
        options.addRow("记录容器", self.container)
        self.link = QLineEdit()
        self.link.setPlaceholderText("可留空，按现有规则发现链接")
        options.addRow("链接发现", self.link)
        self.page = QLineEdit()
        self.page.setPlaceholderText("可留空，页面均可收录")
        options.addRow("收录条件", self.page)
        self.validate_button = button("验证当前规则", "primary")
        self.validate_button.clicked.connect(self.verify)
        layout.addWidget(self.validate_button)
        for index, field in enumerate(rules.fields):
            self.table.insertRow(index)
            self._set_row(index, field, None)
        self.container.setText(rules.record_selector or "")
        self.page.setText(rules.page_selector or "")
        self.link.setText(rules.link_selector or "")
        self.bind_snapshot(None, set())

    def bind_snapshot(self, snapshot, browser_ids: set[str]) -> None:
        self.designer = RuleDesigner(snapshot) if snapshot is not None else None
        self.browser_ids = browser_ids
        self.identity = self.pick = None
        self.element_selector.clear()
        self.name.clear()
        self.attribute.clear()
        for index in range(self.table.rowCount()):
            self.table.item(index, 0).setData(Qt.ItemDataRole.UserRole, None)
        self.clear_candidates()
        ready = snapshot is not None
        for control in (self.element_selector, self.mark_button, self.add_button,
                        self.recommend_button, self.validate_button, self.attribute):
            control.setEnabled(ready)
        self.link_button.setEnabled(False)
        self.link_button.setToolTip("请先点选带 href 的链接元素。")
        for control in (self.element_selector, self.attribute, self.validate_button):
            control.setToolTip("" if ready else "请先加载快照。")
        self.result.clear()
        self._sync_actions()
        self.status.setText("点击左侧快照选取元素。" if ready else "加载网页后可选取和验证规则。")

    def set_pick(self, identity, pick) -> None:
        self.identity, self.pick = identity, pick
        self.element_selector.clear()
        self.attribute.clear()
        self.attribute.addItem("文本")
        ordered = ("href", "title", "src", "alt")
        self.attribute.addItems([name for name in ordered if name in pick.attributes])
        self.attribute.addItems(sorted(name for name in pick.attributes if name not in ordered))
        is_link = pick.tag == "a" and bool(pick.attributes.get("href"))
        self.link_button.setEnabled(is_link)
        self.link_button.setToolTip("把当前 CSS 设为链接发现规则。" if is_link else "请先点选带 href 的链接元素。")
        for candidate in pick.candidates:
            self.element_selector.addItem(candidate.css)
        self.mark_selector()

    def mark_selector(self) -> None:
        css = self.element_selector.currentText().strip()
        if not css or self.designer is None:
            self.highlight.emit(())
            self.status.setText("请输入用于匹配的 CSS 选择器。")
            return
        try:
            candidate = self.designer.match(css)
            sample = FieldRule("候选样本", css, self._attribute())
            preview = self.designer.verify(ExtractionRules(fields=(sample,))).result.records
        except (ValueError, FetchError) as error:
            self.highlight.emit(())
            self.status.setText(str(error))
            return
        self.highlight.emit(candidate.ids)
        count = sum(identity in self.browser_ids for identity in candidate.ids)
        warnings = []
        if self.pick and css == self.pick.exact:
            warnings.append("位置回退会随页面结构变化。")
        if self.identity and self.identity not in candidate.ids:
            warnings.append("当前选择器未匹配所选元素。")
        if preview:
            warnings.append("首个提取值：" + preview[0].fields["候选样本"][:80])
        elif candidate.count:
            warnings.append("首个匹配的提取值为空。")
        self.status.setText("  ".join((f"原始 HTML 匹配 {candidate.count} 个，可高亮 {count} 个。", *warnings)))

    def _rows(self):
        rows = []
        for index in range(self.table.rowCount()):
            name, css, attribute = [self.table.item(index, col).text().strip() for col in range(3)]
            field = FieldRule(name, css, attribute or None)
            rows.append((field, self.table.item(index, 0).data(Qt.ItemDataRole.UserRole)))
        return tuple(rows)

    def _set_row(self, index: int, field: FieldRule, identity) -> None:
        for column, value in enumerate((field.name, field.selector, field.attribute or "")):
            item = QTableWidgetItem(value)
            item.setToolTip(plain_tooltip(value))
            if column == 0:
                item.setData(Qt.ItemDataRole.UserRole, identity)
            self.table.setItem(index, column, item)

    def _attribute(self) -> str | None:
        value = self.attribute.currentText().strip()
        return value if value and value != "文本" else None

    def add_field(self) -> None:
        name, css = self.name.text().strip(), self.element_selector.currentText().strip()
        if not name or not css or self.designer is None:
            self.status.setText("请填写字段名称和 CSS 选择器。")
            return
        field = FieldRule(name, css, self._attribute())
        try:
            candidate = self.designer.match(css)
        except ValueError as error:
            self.status.setText(str(error))
            return
        identity = self.identity if self.identity in candidate.ids else None
        index = self._field_index(name)
        if index is None:
            index = self.table.rowCount()
            self.table.insertRow(index)
            action = "已写入"
        else:
            action = "已更新同名"
        self._set_row(index, field, identity)
        self._sync_actions()
        evidence = "已关联当前快照的所选元素。" if identity else "当前 CSS 未关联所选元素，可手动设置容器。"
        self.status.setText(f"{action}字段「{name}」。{evidence}")

    def _field_index(self, name: str) -> int | None:
        return next((index for index in range(self.table.rowCount())
                     if (item := self.table.item(index, 0)) is not None
                     and item.text().strip().casefold() == name.casefold()), None)

    def _sync_actions(self) -> None:
        name = self.name.text().strip()
        self.add_button.setText("更新同名字段" if name and self._field_index(name) is not None else "写入字段")
        can_remove = self.table.currentRow() >= 0 and self.table.rowCount() > 0
        self.remove_button.setEnabled(can_remove)
        self.remove_button.setToolTip("" if can_remove else "请先选择要删除的字段行。")
        ready = self.designer is not None
        self.mark_button.setToolTip("重新检查候选 CSS、匹配数量和首个提取值。" if ready else "请先加载快照。")
        self.add_button.setToolTip("同名写入会替换该字段，也可重新关联采集样本。" if ready else "请先加载快照。")
        self.recommend_button.setToolTip("每行字段都需在当前快照中点选并写入。" if ready else "请先加载快照。")
        rows = min(3, max(1, self.table.rowCount()))
        self.table.setFixedHeight(self.table.horizontalHeader().height() + rows * 30 + 2)

    def delete_field(self) -> None:
        index = self.table.currentRow()
        if index >= 0:
            self.table.removeRow(index)
            self.clear_candidates()

    def clear_candidates(self) -> None:
        self.container_candidates.clear()
        self.apply_button.setEnabled(False)
        self.apply_button.setToolTip("推荐容器后可应用候选，或直接填写记录容器。")
        self._sync_actions()

    def recommend(self) -> None:
        self.clear_candidates()
        rows = self._rows()
        if self.designer is None or not rows or any(identity is None for _, identity in rows):
            self.status.setText("请从快照中选择字段样本，或直接填写记录容器和相对 CSS。")
            return
        choices = self.designer.containers(rows)
        for option in choices:
            missing = sum(check.missing for check in option.checks)
            self.container_candidates.addItem(
                f"{option.candidate.css} · {option.candidate.count} 条 · 缺失 {missing}", option,
            )
        self.apply_button.setEnabled(bool(choices))
        if choices:
            self.apply_button.setToolTip("写入容器和各字段的容器内 CSS。")
        self.status.setText("选择候选后应用。缺失为各容器中字段未匹配的总次数。" if choices
                            else "未找到至少两条字段样本齐全、且互不嵌套的记录。可先选常见字段，"
                                 "或者手动填写容器与字段 CSS。")

    def mark_container(self) -> None:
        option = self.container_candidates.currentData()
        if option is not None:
            self.highlight.emit(option.candidate.ids)

    def apply_container(self) -> None:
        option = self.container_candidates.currentData()
        if option is None:
            return
        self.container.setText(option.candidate.css)
        self.table.blockSignals(True)
        try:
            for index, ((_, identity), field) in enumerate(zip(self._rows(), option.fields)):
                self._set_row(index, field, identity)
        finally:
            self.table.blockSignals(False)
        self.mark_container()
        report = self.verify(show=False)
        if report is not None:
            self.status.setText(f"已应用容器和相对 CSS。提取 {len(report.result.records)} 条，可继续修改。")

    def use_link(self) -> None:
        self.link.setText(self.element_selector.currentText().strip())
        self.verify()

    def rules(self) -> ExtractionRules:
        return ExtractionRules(
            fields=tuple(field for field, _ in self._rows()),
            record_selector=self.container.text().strip() or None,
            page_selector=self.page.text().strip() or None,
            link_selector=self.link.text().strip() or None,
        )

    def verify(self, *, show: bool = True):
        if self.designer is None:
            return None
        rules = self.rules()
        try:
            report = self.designer.verify(rules)
        except (ValueError, FetchError) as error:
            self.result.clear(str(error))
            self.show_result()
            return None
        self.result.show_report(report)
        if show:
            self.show_result()
        return report
