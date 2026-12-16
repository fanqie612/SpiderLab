"""Drive the native Qt event loop while waiting for a real background operation."""

from PySide6.QtCore import QEventLoop, QTimer


def wait_for(predicate, description: str, timeout: float = 12) -> None:
    if predicate():
        return
    loop = QEventLoop()
    poll = QTimer(interval=25)
    poll.timeout.connect(lambda: loop.quit() if predicate() else None)
    deadline = QTimer(singleShot=True, interval=int(timeout * 1000))
    deadline.timeout.connect(loop.quit)
    poll.start()
    deadline.start()
    loop.exec()
    poll.stop()
    deadline.stop()
    if not predicate():
        raise AssertionError(f"等待超时：{description}")


def close_window(window) -> None:
    window.close()
    wait_for(lambda: not window.isVisible(), "窗口关闭")
