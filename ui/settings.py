"""Read-only storage and network settings."""

from pathlib import Path

from PySide6.QtWidgets import QApplication, QHBoxLayout, QLineEdit, QVBoxLayout

from interfaces import AccessMode, TaskDraft
from ui.theme import button, label
from ui.workspace import Workspace, plain_tooltip, surface


class SettingsPage(Workspace):
    def __init__(self, database_path: Path, mode: AccessMode) -> None:
        super().__init__("基础设置", "查看数据库位置和采集网络规则。")
        frame, card = surface()
        info = QVBoxLayout()
        info.setContentsMargins(17, 16, 17, 16)
        info.setSpacing(9)
        info.addWidget(label("本地数据库", "section"))
        row = QHBoxLayout()
        path = QLineEdit(str(database_path))
        path.setReadOnly(True)
        path.setAccessibleName("数据库位置")
        path.setObjectName("databasePath")
        path.setToolTip(plain_tooltip(str(database_path)))
        row.addWidget(path, 1)
        copy = button("复制路径")
        feedback = label("", "small")
        feedback.hide()

        def copy_path() -> None:
            QApplication.clipboard().setText(str(database_path))
            feedback.setText("已复制数据库路径。")
            feedback.show()

        copy.clicked.connect(copy_path)
        row.addWidget(copy)
        info.addLayout(row)
        info.addWidget(feedback)
        card.addLayout(info)
        self.body.addWidget(frame)

        frame, card = surface()
        network = QVBoxLayout()
        network.setContentsMargins(17, 16, 17, 16)
        network.setSpacing(10)
        network.addWidget(label("网络参数", "section"))
        defaults = TaskDraft("", "")
        for caption, description in (
            ("访问范围", "默认限起始网址同一主机，生产模式只访问公开地址。"),
            ("请求间隔", f"默认 {defaults.request_interval_ms} ms，可在任务中调整，实际采用任务与站点适用限制中较严格的一项。"),
            ("请求超时与重试", f"默认单次请求超时 {defaults.timeout_ms} ms，最多重试 {defaults.max_retries} 次。"),
            ("Robots 规则", "始终检查 robots.txt。出现规则读取错误时保守拒绝。"),
        ):
            network.addWidget(label(caption, "field"))
            line = label(description, "muted")
            line.setWordWrap(True)
            network.addWidget(line)
        if mode == "LOCAL_DEMO":
            note = label("本地演示模式已启用，允许回环测试站。Robots 和限速规则仍然生效。", "small")
            note.setWordWrap(True)
            network.addWidget(note)
        card.addLayout(network)
        self.body.addWidget(frame)
        self.body.addStretch(1)
