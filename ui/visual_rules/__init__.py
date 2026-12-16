"""Initialize the optional visual designer before creating QApplication."""

import logging


_available = False


def prepare() -> bool:
    global _available
    if not _available:
        try:
            from ui.visual_rules.browser import register_scheme

            register_scheme()
        except (ImportError, OSError, RuntimeError) as error:
            logging.getLogger(__name__).info("可视化规则设计器不可用：%s", error)
        else:
            _available = True
    return _available


def available() -> bool:
    return _available
