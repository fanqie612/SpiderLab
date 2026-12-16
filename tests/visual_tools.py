"""Drive actual Qt element selection in the integrated rule designer."""

import json

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt, QUrl
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

from gui_wait import wait_for


def read_js(view, expression: str):
    from ui.visual_rules.browser import WORLD

    result = []
    view.document.runJavaScript(expression, WORLD, result.append)
    wait_for(lambda: result, "WebEngine 检查脚本返回")
    return result[0]


def blocked_navigation(view, url: QUrl) -> None:
    events = []
    slot = events.append
    view.document.loadFinished.connect(slot)
    try:
        view.document.load(url)
        wait_for(lambda: events, "拒绝外部导航")
        assert events == [False] and view.document.url() != url
    finally:
        view.document.loadFinished.disconnect(slot)


def _mouse(target, kind, point: QPoint, button=Qt.MouseButton.NoButton) -> None:
    buttons = button if kind == QEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton
    event = QMouseEvent(
        kind, QPointF(point), QPointF(target.mapToGlobal(point)),
        button, buttons, Qt.KeyboardModifier.NoModifier,
    )
    QApplication.sendEvent(target, event)


def pick_element(dialog, selector: str):
    view = dialog.view
    identity = view.snapshot.node_id(selector)
    marker = json.dumps(f'[data-sl-node="{identity}"]')
    coords = json.loads(read_js(view, f"""
        (() => {{
            const element = document.querySelector({marker});
            element.scrollIntoView({{block: 'center', inline: 'nearest'}});
            for (const rect of element.getClientRects()) {{
                for (const fraction of [0.5, 0.9, 0.1]) {{
                    const x = Math.floor(rect.left + rect.width * fraction);
                    const y = Math.floor(rect.top + rect.height / 2);
                    if (document.elementFromPoint(x, y)?.closest('[data-sl-node]') === element) {{
                        return JSON.stringify([x, y]);
                    }}
                }}
            }}
            return 'null';
        }})()
    """))
    assert coords is not None, selector
    point = QPoint(*(int(value * view.zoomFactor()) for value in coords))
    target = view.focusProxy() or view
    _mouse(target, QEvent.Type.MouseMove, point)
    QTest.qWait(75)
    assert read_js(view, "document.querySelector('[data-sl-hover]')?.dataset.slNode ?? null") == identity, selector
    _mouse(target, QEvent.Type.MouseButtonPress, point, Qt.MouseButton.LeftButton)
    _mouse(target, QEvent.Type.MouseButtonRelease, point, Qt.MouseButton.LeftButton)
    wait_for(lambda: dialog.editor.identity == identity, selector)
    return dialog.editor.pick


def choose_fields(dialog, definitions) -> None:
    editor = dialog.editor
    for name, locator, attribute in definitions:
        pick_element(dialog, locator)
        editor.name.setText(name)
        if attribute:
            editor.attribute.setCurrentText(attribute)
        editor.add_button.click()
    assert editor.table.rowCount() == len(definitions)
    editor.recommend_button.click()
    assert editor.container_candidates.currentData() is not None, editor.status.text()
    editor.apply_button.click()
