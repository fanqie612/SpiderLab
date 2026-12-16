"""Scrollable task editor and explicit deletion confirmation."""

from dataclasses import replace
import sqlite3

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import (
    QDialog, QFrame, QGridLayout, QHBoxLayout, QLineEdit, QScrollArea,
    QVBoxLayout, QWidget,
)

from database.tasks import ActiveRunError
from interfaces import ExtractionRules, TaskDraft
from services.tasks import TaskService, TaskValidationError, preview_snapshot
from ui.rule_editor import FieldEditor
from ui.rule_preview import RulePreview
from ui.rule_templates import rule_template_menu
from ui.theme import ComboBox, button, icon, label, set_invalid
from ui.visual_rules import available as visual_designer_available
from ui.worker import RunController


_NUMBERS = (
    ("max_depth", "最大深度", "0 表示只处理起始网址。"),
    ("max_pages", "最大抓取页数", "不同页面实际发起请求的数量上限。"),
    ("request_interval_ms", "请求间隔（ms）", "实际间隔采用此配置和站点适用限制中的较严格者。"),
    ("timeout_ms", "请求超时（ms）", "单次 HTTP 请求的超时时间。"),
    ("max_retries", "重试次数", "不含首次请求。"),
)
_SELECTORS = (
    ("title_selector", "标题", "h1"),
    ("author_selector", "作者", ".author"),
    ("summary_selector", "摘要", ".abstract"),
    ("keywords_selector", "关键词", ".keywords"),
    ("published_selector", "发表时间", "time"),
)
_PROFESSIONAL = (
    ("record_selector", "重复记录容器", ".item"),
    ("page_selector", "页面收录条件", "main.catalog"),
    ("link_selector", "链接发现选择器", "a.next"),
)


def _separator() -> QFrame:
    frame = QFrame()
    frame.setObjectName("separator")
    return frame


class TaskDialog(QDialog):
    def __init__(
        self, service: TaskService, parent: QWidget, task_id: int | None = None, *,
        controller: RunController | None = None,
    ) -> None:
        super().__init__(parent)
        self._service = service
        self._task_id = task_id
        self._controller = controller
        if task_id is None:
            self._draft, source_rules = TaskDraft("", ""), ExtractionRules()
        else:
            record, source_rules = service.get_task_with_rules(task_id)
            self._draft = record.draft
        title = "新建任务" if task_id is None else "编辑任务"
        self.setWindowTitle(f"{title} · SpiderLab")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setMinimumSize(470, 400)

        root = QVBoxLayout(self)
        root.setContentsMargins(0, 0, 0, 0)
        root.setSpacing(0)
        heading = QWidget()
        heading_layout = QVBoxLayout(heading)
        heading_layout.setContentsMargins(26, 20, 26, 16)
        heading_layout.addWidget(label(title, "title"))
        root.addWidget(heading)
        root.addWidget(_separator())

        self.scroll = QScrollArea()
        self.scroll.setWidgetResizable(True)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        body = QWidget()
        content = QVBoxLayout(body)
        content.setContentsMargins(26, 17, 26, 20)
        content.setSpacing(13)
        self.scroll.setWidget(body)
        root.addWidget(self.scroll, 1)
        self._fields: dict[str, QWidget] = {}
        self._errors = {}

        content.addWidget(self._field("name", "任务名称", self._input(self._draft.name, "例如 公开文章资料采集")))
        content.addWidget(self._field("seed_url", "起始网址", self._input(self._draft.seed_url, "https://example.org/")))
        mode = self.mode = ComboBox()
        mode.addItem("快速采集 · 文章与网页元数据", False)
        mode.addItem("自定义采集 · 自选字段与多条记录", True)
        mode.setCurrentIndex(int(bool(source_rules.fields)))
        mode_layout = QHBoxLayout()
        mode_layout.addWidget(self._field("collectionMode", "采集模式", mode), 1)
        self.templates = button("使用规则模板", "ghost")
        self.templates.setObjectName("ruleTemplates")
        self.templates.setMenu(rule_template_menu(self, service, self._load_rules, self._set_save_error))
        mode_layout.addWidget(self.templates, 0, Qt.AlignmentFlag.AlignBottom)
        content.addLayout(mode_layout)
        self._template_feedback = label("", "small")
        self._template_feedback.setWordWrap(True)
        self._template_feedback.hide()
        content.addWidget(self._template_feedback)
        content.addSpacing(3)
        content.addWidget(label("采集参数", "section"))
        parameters = QGridLayout()
        parameters.setHorizontalSpacing(14)
        parameters.setVerticalSpacing(10)
        strategy = ComboBox()
        strategy.addItem("BFS · 广度优先", "BFS")
        strategy.addItem("DFS · 深度优先", "DFS")
        strategy.setCurrentIndex(strategy.findData(self._draft.strategy))
        parameters.addWidget(self._field("strategy", "抓取策略", strategy), 0, 0)
        for index, (key, caption, tooltip) in enumerate(_NUMBERS, start=1):
            control = self._input(str(getattr(self._draft, key)))
            control.setInputMethodHints(Qt.InputMethodHint.ImhDigitsOnly)
            control.setToolTip(tooltip)
            parameters.addWidget(self._field(key, caption, control), index // 3, index % 3)
        for column in range(3):
            parameters.setColumnStretch(column, 1)
        content.addLayout(parameters)
        hint = label(
            "BFS 先看同一层的链接，DFS 先沿一条链接深入。深度 0 只抓起始网址。\n"
            "请求间隔是同站点两次请求的最短等待时间，站点要求更长时按站点规则执行。", "small",
        )
        hint.setWordWrap(True)
        content.addWidget(hint)

        self.advanced = button("  CSS 采集字段（可选）", "toggle", "down")
        self.advanced.setObjectName("advancedToggle")
        self.advanced.setCheckable(True)
        self.advanced.setIconSize(QSize(16, 16))
        content.addWidget(self.advanced)
        self._selector_panel = QWidget()
        selectors = QVBoxLayout(self._selector_panel)
        selectors.setContentsMargins(0, 0, 0, 0)
        selectors.setSpacing(9)
        field_hint = label("灰字是输入示例。留空时会自动尝试从网页元数据提取该字段。", "small")
        field_hint.setWordWrap(True)
        selectors.addWidget(field_hint)
        selector_grid = QGridLayout()
        selector_grid.setHorizontalSpacing(14)
        selector_grid.setVerticalSpacing(10)
        for index, (key, caption, sample) in enumerate(_SELECTORS):
            current = getattr(source_rules, key) or ""
            selector_grid.addWidget(self._field(key, caption, self._input(current, sample)), index // 2, index % 2)
        selector_grid.setColumnStretch(0, 1)
        selector_grid.setColumnStretch(1, 1)
        selectors.addLayout(selector_grid)
        content.addWidget(self._selector_panel)

        self.visual = button("可视化规则设计器", "ghost")
        self.visual.setObjectName("openVisualDesigner")
        self.visual.clicked.connect(self._open_visual_designer)
        content.addWidget(self.visual, 0, Qt.AlignmentFlag.AlignLeft)
        self.field_editor = FieldEditor(source_rules.fields)
        content.addWidget(self.field_editor)
        self.professional = button("  专业选项（可选）", "toggle", "down")
        self.professional.setObjectName("professionalToggle")
        self.professional.setCheckable(True)
        self.professional.setIconSize(QSize(16, 16))
        content.addWidget(self.professional)
        self._professional_panel = QWidget()
        options = QVBoxLayout(self._professional_panel)
        options.setContentsMargins(0, 0, 0, 0)
        options.setSpacing(9)
        options_hint = label(
            "重复容器让单页输出多条记录。收录条件只影响保存。链接选择器可限制遍历，例如 a.next。", "small",
        )
        options_hint.setWordWrap(True)
        options.addWidget(options_hint)
        for key, caption, example in _PROFESSIONAL:
            field = self._field(key, caption, self._input(getattr(source_rules, key) or "", example))
            options.addWidget(field)
            if key == "record_selector":
                self._record_option = field
        content.addWidget(self._professional_panel)
        self.professional.toggled.connect(self._toggle_professional)
        self.professional.setChecked(any(getattr(source_rules, key) for key, _, _ in _PROFESSIONAL))
        self._toggle_professional(self.professional.isChecked())

        self.advanced.toggled.connect(self._toggle_selectors)
        configured = any(getattr(source_rules, key) for key, _, _ in _SELECTORS)
        self.advanced.setChecked(configured)
        mode.currentIndexChanged.connect(self._mode_changed)
        self._mode_changed()
        content.addStretch(1)

        root.addWidget(_separator())
        feedback = QVBoxLayout()
        feedback.setContentsMargins(26, 5, 26, 0)
        self._save_error = label("", "error")
        self._save_error.setObjectName("saveError")
        self._save_error.setWordWrap(True)
        self._save_error.hide()
        feedback.addWidget(self._save_error)
        root.addLayout(feedback)
        footer = QWidget()
        bar = QHBoxLayout(footer)
        bar.setContentsMargins(26, 13, 26, 14)
        bar.setSpacing(8)
        bar.addStretch(1)
        if controller is not None:
            self.preview = button("规则预览")
            self.preview.setObjectName("openPreview")
            self.preview.clicked.connect(self._open_preview)
            bar.addWidget(self.preview)
        cancel = button("取消")
        cancel.clicked.connect(self.reject)
        bar.addWidget(cancel)
        self.save = button("创建任务" if task_id is None else "保存修改", "primary")
        self.save.setObjectName("saveTask")
        self.save.setDefault(True)
        self.save.clicked.connect(self._submit)
        bar.addWidget(self.save)
        root.addWidget(footer)

        available = parent.screen().availableGeometry()
        self.resize(min(690, available.width() - 56), min(640, available.height() - 72))
        self._fields["name"].setFocus()

    @staticmethod
    def _input(value: str, placeholder: str = "") -> QLineEdit:
        edit = QLineEdit(value)
        edit.setPlaceholderText(placeholder)
        return edit

    def _field(self, key: str, caption: str, control: QWidget) -> QWidget:
        wrapper = QWidget()
        layout = QVBoxLayout(wrapper)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(4)
        name = label(caption, "field")
        name.setBuddy(control)
        control.setObjectName(key)
        control.setAccessibleName(caption)
        layout.addWidget(name)
        layout.addWidget(control)
        error = label("", "error")
        error.setObjectName(f"error_{key}")
        error.setWordWrap(True)
        error.hide()
        layout.addWidget(error)
        self._fields[key] = control
        self._errors[key] = error
        return wrapper

    def _toggle_selectors(self, expanded: bool) -> None:
        self._selector_panel.setVisible(expanded and not self.mode.currentData())
        self.advanced.setIcon(icon("up" if expanded else "down"))

    def _toggle_professional(self, expanded: bool) -> None:
        self._professional_panel.setVisible(expanded)
        self.professional.setIcon(icon("up" if expanded else "down"))

    def _mode_changed(self) -> None:
        custom = self.mode.currentData()
        self.advanced.setVisible(not custom)
        self._toggle_selectors(self.advanced.isChecked())
        self.field_editor.setVisible(custom)
        self.visual.setVisible(bool(custom and self._controller is not None))
        self._record_option.setVisible(custom)

    def _text(self, field: str) -> str:
        return self._fields[field].text().strip()

    def _show_error(self, error: TaskValidationError) -> None:
        field = self._fields.get(error.field)
        if field is None:
            self._set_save_error(str(error))
            return
        if any(error.field == key for key, _, _ in _SELECTORS):
            self.advanced.setChecked(True)
        if any(error.field == key for key, _, _ in _PROFESSIONAL):
            self.professional.setChecked(True)
        message = self._errors[error.field]
        message.setText(str(error))
        message.show()
        set_invalid(field, True)
        field.setFocus()
        self.scroll.ensureWidgetVisible(field, 0, 30)

    def _set_save_error(self, text: str) -> None:
        self._save_error.setText(text)
        self._save_error.setVisible(bool(text))

    def _load_rules(self, rules: ExtractionRules, description: str) -> None:
        self._clear_errors()
        self.field_editor.set_rules(rules.fields)
        for key, _, _ in (*_SELECTORS, *_PROFESSIONAL):
            self._fields[key].setText(getattr(rules, key) or "")
        self.mode.setCurrentIndex(int(bool(rules.fields)))
        self.advanced.setChecked(any(getattr(rules, key) for key, _, _ in _SELECTORS))
        self.professional.setChecked(any(getattr(rules, key) for key, _, _ in _PROFESSIONAL))
        self._template_feedback.setText(f"已填入规则「{description}」。可修改或预览后保存。")
        self._template_feedback.show()

    def _clear_errors(self) -> None:
        self._set_save_error("")
        for key, error in self._errors.items():
            if not error.isHidden():
                error.hide()
                set_invalid(self._fields[key], False)

    def _draft_configuration(self) -> TaskDraft:
        numbers = {}
        for key, _, _ in _NUMBERS:
            try:
                numbers[key] = int(self._text(key))
            except ValueError as exc:
                raise TaskValidationError(key, "请输入整数。") from exc
        return replace(
            self._draft, name=self._text("name"), seed_url=self._text("seed_url"),
            strategy=self._fields["strategy"].currentData(), **numbers,
        )

    def _rule_options(self) -> dict[str, str | None]:
        return {key: self._text(key) or None for key, _, _ in _PROFESSIONAL}

    def _configuration(self) -> tuple[TaskDraft, ExtractionRules]:
        draft = self._draft_configuration()
        options = self._rule_options()
        if self.mode.currentData():
            fields = self.field_editor.rules()
            if not fields:
                raise TaskValidationError("collectionMode", "请添加至少一个自定义字段。")
            rules = ExtractionRules(fields=fields, **options)
        else:
            del options["record_selector"]
            rules = ExtractionRules(**options, **{key: self._text(key) or None for key, _, _ in _SELECTORS})
        return draft, rules

    def _open_visual_designer(self) -> None:
        self._clear_errors()
        if not visual_designer_available():
            self._set_save_error("网页预览组件不可用。可继续手动配置，或安装 requirements-visual.txt 中的依赖后重启。")
            return
        try:
            draft = self._draft_configuration()
        except TaskValidationError as error:
            self._show_error(error)
            return
        # The initial blank manual row is a placeholder, not an existing field.
        fields = tuple(field for field in self.field_editor.rules()
                       if field.name or field.selector or field.attribute)
        rules = ExtractionRules(fields=fields, **self._rule_options())
        from ui.visual_rules.dialog import VisualDesigner

        dialog = VisualDesigner(self._controller, draft, rules, self)
        try:
            if dialog.exec() == QDialog.DialogCode.Accepted and dialog.applied_rules is not None:
                quick = {key: self._text(key) or None for key, _, _ in _SELECTORS}
                self._load_rules(replace(dialog.applied_rules, **quick), "可视化规则设计器")
        finally:
            dialog.deleteLater()

    def _open_preview(self) -> None:
        self._clear_errors()
        try:
            draft, rules = self._configuration()
            snapshot = preview_snapshot(draft, rules)
        except TaskValidationError as exc:
            self._show_error(exc)
            return
        dialog = RulePreview(self._controller, snapshot, self)
        dialog.exec()
        dialog.deleteLater()

    def _submit(self) -> None:
        self._clear_errors()
        try:
            draft, rules = self._configuration()
            if self._task_id is None:
                self._service.create_task(draft, rules=rules)
            else:
                self._service.update_task(self._task_id, draft, rules=rules)
        except TaskValidationError as exc:
            self._show_error(exc)
        except (ActiveRunError, LookupError) as exc:
            self._set_save_error(str(exc))
        except sqlite3.Error:
            self._set_save_error("保存失败，请检查数据库是否可写后重试。")
        else:
            self.accept()


class DeleteDialog(QDialog):
    def __init__(self, task_name: str, parent: QWidget) -> None:
        super().__init__(parent)
        self.setWindowTitle("删除任务 · SpiderLab")
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setFixedWidth(422)
        root = QVBoxLayout(self)
        root.setContentsMargins(24, 20, 24, 20)
        root.setSpacing(11)
        root.addWidget(label("删除任务？", "section"))
        name = label(task_name, "taskName")
        name.setWordWrap(True)
        root.addWidget(name)
        notice = label("该任务及其所有运行记录、采集数据和日志都将删除。此操作无法撤销。", "muted")
        notice.setWordWrap(True)
        root.addWidget(notice)
        bar = QHBoxLayout()
        bar.addStretch(1)
        cancel = button("取消")
        cancel.setDefault(True)
        cancel.clicked.connect(self.reject)
        bar.addWidget(cancel)
        confirm = button("删除任务", "danger")
        confirm.setObjectName("confirmDelete")
        confirm.clicked.connect(self.accept)
        bar.addWidget(confirm)
        root.addLayout(bar)
        cancel.setFocus()
