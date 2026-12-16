"""The editable field list used by the custom task form."""

from PySide6.QtWidgets import QGridLayout, QHBoxLayout, QLineEdit, QVBoxLayout, QWidget

from interfaces import FieldRule
from ui.theme import ComboBox, button, label


class _FieldRow(QWidget):
    def __init__(self, rule: FieldRule, parent: QWidget) -> None:
        super().__init__(parent)
        self.setObjectName("customField")
        layout = QGridLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setHorizontalSpacing(8)
        layout.setVerticalSpacing(5)
        self.name = self._input("fieldName", "字段名", "名称", rule.name)
        self.selector = self._input("fieldCss", "CSS 选择器", "h2", rule.selector)
        self.attribute = self._input("fieldAttribute", "HTML 属性名", "例如 href、title 或 data-id", rule.attribute or "")
        self.kind = ComboBox()
        self.kind.setObjectName("fieldMethod")
        self.kind.setAccessibleName("字段取值方式")
        self.kind.addItem("文本", False)
        self.kind.addItem("HTML 属性", True)
        self.kind.setCurrentIndex(int(rule.attribute is not None))
        self.attribute.setVisible(rule.attribute is not None)
        self.kind.currentIndexChanged.connect(lambda _: self.attribute.setVisible(self.kind.currentData()))
        self.remove = button("删除", "ghost")
        self.remove.setAccessibleName("删除字段")
        layout.addWidget(self.name, 0, 0)
        layout.addWidget(self.selector, 0, 1)
        layout.addWidget(self.kind, 0, 2)
        layout.addWidget(self.remove, 0, 3)
        layout.addWidget(self.attribute, 1, 0, 1, 3)
        layout.setColumnStretch(1, 2)
        layout.setColumnStretch(0, 1)

    @staticmethod
    def _input(key: str, caption: str, example: str, value: str) -> QLineEdit:
        edit = QLineEdit(value)
        edit.setObjectName(key)
        edit.setAccessibleName(caption)
        edit.setPlaceholderText(example)
        edit.setMinimumWidth(0)
        return edit

    def rule(self) -> FieldRule:
        attribute = self.attribute.text().strip() if self.kind.currentData() else None
        return FieldRule(self.name.text().strip(), self.selector.text().strip(), attribute)


class FieldEditor(QWidget):
    def __init__(self, rules: tuple[FieldRule, ...]) -> None:
        super().__init__()
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(7)
        captions = QHBoxLayout()
        captions.addWidget(label("提取字段", "section"))
        captions.addStretch()
        self.add = button("添加字段", "ghost")
        self.add.setObjectName("addField")
        self.add.clicked.connect(lambda: self._add(focus=True))
        captions.addWidget(self.add)
        layout.addLayout(captions)
        hint = label("例如名称选 h2，详情链接选 a 并读取 href 属性。灰字为示例。", "small")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self._list = QVBoxLayout()
        self._list.setSpacing(7)
        layout.addLayout(self._list)
        self._rows: list[_FieldRow] = []
        self.set_rules(rules)

    def set_rules(self, rules: tuple[FieldRule, ...]) -> None:
        for row in tuple(self._rows):
            self._remove(row)
        for rule in rules or (FieldRule("", ""),):
            self._add(rule)

    def _add(self, rule: FieldRule = FieldRule("", ""), *, focus: bool = False) -> None:
        row = _FieldRow(rule, self)
        self._rows.append(row)
        self._list.addWidget(row)
        row.remove.clicked.connect(lambda: self._remove(row))
        if focus:
            row.name.setFocus()

    def _remove(self, row: _FieldRow) -> None:
        self._rows.remove(row)
        self._list.removeWidget(row)
        row.hide()
        row.setParent(None)
        row.deleteLater()

    def rules(self) -> tuple[FieldRule, ...]:
        return tuple(row.rule() for row in self._rows)
