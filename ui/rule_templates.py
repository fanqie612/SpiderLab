"""Load existing JSON rule configurations into the current draft."""

import json
from pathlib import Path
import sqlite3

from PySide6.QtWidgets import QFileDialog, QInputDialog, QMenu

from core.extraction import validate_selectors
from interfaces import ExtractionRules
from ui.worker import query_error


_EXAMPLES = {
    "文章字段": {"title_selector": "h1", "author_selector": ".author"},
    "列表多条记录": {
        "fields": [
            {"name": "名称", "selector": "h2"},
            {"name": "详情链接", "selector": "a.details", "attribute": "href"},
        ],
        "record_selector": ".item", "page_selector": "main", "link_selector": "a.next",
    },
}
_MAX_JSON_BYTES = 1_000_000


def rule_template_menu(parent, service, apply_rules, show_error) -> QMenu:
    menu = QMenu(parent)

    def apply(rules: ExtractionRules, description: str) -> None:
        try:
            validate_selectors(rules)
        except ValueError as error:
            show_error(str(error))
        else:
            apply_rules(rules, description)

    def from_file() -> None:
        source, _ = QFileDialog.getOpenFileName(parent, "载入采集规则", "", "JSON 文件 (*.json)")
        if not source:
            return
        try:
            with Path(source).open("rb") as file:
                payload = file.read(_MAX_JSON_BYTES + 1)
            if len(payload) > _MAX_JSON_BYTES:
                raise ValueError("规则文件超过 1 MB。")
            config = json.loads(payload.decode("utf-8-sig"))
            rules = ExtractionRules.from_config(config)
        except (OSError, ValueError, RecursionError) as error:
            show_error(f"无法载入规则。{error}" if not isinstance(error, OSError) else "无法读取规则文件。")
            return
        apply(rules, Path(source).name)

    def from_task() -> None:
        choices = {}
        offset = 0
        try:
            while True:
                page = service.list_tasks(limit=100, offset=offset)
                for task in page.items:
                    if task.draft.rule_id is not None:
                        choices[f"{task.draft.name} · #{task.id}"] = task.id
                offset += len(page.items)
                if not page.items or offset >= page.total:
                    break
            if not choices:
                show_error("暂无可复制的任务规则。")
                return
            name, confirmed = QInputDialog.getItem(parent, "复制任务规则", "选择来源任务", list(choices), editable=False)
            if confirmed:
                _, rules = service.get_task_with_rules(choices[name])
                apply(rules, name)
        except (LookupError, ValueError, sqlite3.Error) as error:
            show_error(query_error(error))

    for name, config in _EXAMPLES.items():
        action = menu.addAction(f"示例 · {name}")
        action.triggered.connect(lambda checked=False, n=name, c=config: apply(ExtractionRules.from_config(c), n))
    menu.addSeparator()
    menu.addAction("载入 JSON 文件", from_file)
    menu.addAction("从已有任务复制", from_task)
    return menu
