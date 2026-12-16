"""Application palette, type and reusable controls."""

from PySide6.QtCore import QPointF, QRect, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QFontDatabase, QIcon, QPainter, QPalette, QPen, QPixmap
from PySide6.QtWidgets import (
    QApplication, QComboBox, QLabel, QPushButton, QStyle, QStyleOptionComboBox, QWidget,
)


CANVAS = "#F5F7FA"
PAPER = "#FFFFFF"
STROKE = "#E2E8F0"
INK = "#0F172A"
MUTED = "#64748B"
BRAND = "#0D9488"
BRAND_DARK = "#0F766E"
BRAND_PALE = "#EAF7F5"
TABLE_CELL_PADDING = 10


def apply_theme(app: QApplication) -> None:
    app.setStyle("Fusion")
    palette = app.palette()
    for role, color in (
        (QPalette.ColorRole.Window, PAPER), (QPalette.ColorRole.Base, PAPER),
        (QPalette.ColorRole.WindowText, INK), (QPalette.ColorRole.Text, INK),
        (QPalette.ColorRole.Button, PAPER), (QPalette.ColorRole.ButtonText, INK),
        (QPalette.ColorRole.PlaceholderText, MUTED), (QPalette.ColorRole.Highlight, BRAND_PALE),
        (QPalette.ColorRole.HighlightedText, INK),
    ):
        palette.setColor(role, QColor(color))
    app.setPalette(palette)
    font = app.font()
    available = [family for family in ("Segoe UI", "Microsoft YaHei UI", "Microsoft YaHei")
                 if QFontDatabase.hasFamily(family)]
    if available:
        font.setFamilies(available)
    font.setPixelSize(14)
    app.setFont(font)
    app.setStyleSheet(f"""
        QWidget {{ color: {INK}; font-size: 14px; }}
        QMainWindow, QWidget#shell, QWidget#taskPage, QWidget#workspace, QScrollArea#workspaceScroll {{
            background: {CANVAS};
        }}
        QDialog, QFrame#sidebar, QFrame#surface {{ background: {PAPER}; }}
        QFrame#sidebar {{ border-right: 1px solid {STROKE}; }}
        QFrame#surface {{ border: 1px solid {STROKE}; border-radius: 12px; }}
        QFrame#separator {{ background: {STROKE}; min-height: 1px; max-height: 1px; }}
        QLabel[role="title"] {{ font-size: 24px; font-weight: 600; }}
        QLabel[role="brand"] {{ font-size: 19px; font-weight: 700; }}
        QLabel[role="section"] {{ font-size: 16px; font-weight: 600; }}
        QLabel[role="taskName"] {{ font-weight: 600; }}
        QLabel[role="field"] {{ font-weight: 400; }}
        QLabel[role="metric"] {{ font-size: 23px; font-weight: 600; }}
        QLabel[role="muted"], QLabel[role="small"] {{ color: {MUTED}; }}
        QLabel[role="small"], QLabel[role="error"] {{ font-size: 12px; }}
        QLabel[role="error"] {{ color: #B91C1C; }}
        QLabel[role="badge"] {{ border-radius: 7px; padding: 3px 8px; font-size: 12px; font-weight: 600; }}
        QLabel[tone="neutral"] {{ color: #475569; background: #F1F5F9; }}
        QLabel[tone="teal"] {{ color: {BRAND_DARK}; background: {BRAND_PALE}; }}
        QLabel[tone="amber"] {{ color: #854D0E; background: #FEF3C7; }}
        QLabel[tone="red"] {{ color: #B91C1C; background: #FEF2F2; }}
        QPushButton {{
            background: {PAPER}; color: {INK}; border: 1px solid {STROKE};
            border-radius: 8px; padding: 7px 13px; min-height: 20px; font-weight: 600;
        }}
        QPushButton:hover {{ background: #F8FAFC; border-color: #CBD5E1; }}
        QPushButton:pressed {{ background: #F1F5F9; }}
        QPushButton:focus {{ border-color: {BRAND}; }}
        QPushButton:disabled {{ color: #64748B; background: #F1F5F9; border-color: {STROKE}; }}
        QPushButton[variant="primary"] {{ color: white; background: {BRAND_DARK}; border-color: {BRAND_DARK}; }}
        QPushButton[variant="primary"]:hover {{ background: #115E59; border-color: #115E59; }}
        QPushButton[variant="primary"]:focus {{ border: 2px solid #2DD4BF; padding: 6px 12px; }}
        QPushButton[variant="danger"] {{ color: white; background: #B91C1C; border-color: #B91C1C; }}
        QPushButton[variant="danger"]:hover {{ background: #991B1B; }}
        QPushButton[variant="ghost"] {{
            background: transparent; border-color: transparent; color: #475569;
            padding: 4px 5px; min-height: 19px;
        }}
        QPushButton[variant="ghost"]:hover {{ background: #F1F5F9; color: {INK}; }}
        QPushButton[variant="ghost"]:focus {{ border-color: {BRAND}; }}
        QPushButton[variant="ghost"]:disabled {{ color: #64748B; background: transparent; }}
        QPushButton[variant="navigation"] {{
            background: transparent; color: #475569; border-color: transparent;
            text-align: left; padding: 8px 10px; font-weight: 500;
        }}
        QPushButton[variant="navigation"]:hover {{ background: #F1F5F9; }}
        QPushButton[variant="navigation"][selected="true"] {{
            color: {BRAND_DARK}; background: {BRAND_PALE}; font-weight: 600;
        }}
        QPushButton[variant="navigation"]:focus {{ border-color: {BRAND}; }}
        QPushButton[variant="taskAction"] {{
            color: #475569; padding: 4px 8px;
        }}
        QPushButton[variant="taskAction"][intent="start"] {{
            color: {BRAND_DARK}; background: {BRAND_PALE}; border-color: #B8DED6;
        }}
        QPushButton[variant="taskAction"][intent="delete"] {{ color: #B91C1C; }}
        QPushButton[variant="taskAction"][intent="start"]:hover {{ background: #D5F0E9; }}
        QPushButton[variant="taskAction"][intent="delete"]:hover {{
            background: #FEF2F2; border-color: #FECACA;
        }}
        QPushButton[variant="taskAction"]:disabled {{
            color: {MUTED}; background: #F1F5F9; border-color: {STROKE};
        }}
        QPushButton[variant="matchToggle"]:checked {{
            color: {BRAND_DARK}; background: {BRAND_PALE}; border-color: #B8DED6;
        }}
        QPushButton[variant="matchToggle"]:disabled {{ color: {MUTED}; background: #F1F5F9; }}
        QPushButton[variant="toggle"] {{
            text-align: left; padding: 10px 12px; background: #F8FAFC;
        }}
        QLineEdit, QComboBox {{
            background: {PAPER}; border: 1px solid {STROKE}; border-radius: 7px;
            min-height: 20px; padding: 7px 10px; selection-background-color: #CCFBF1;
            selection-color: {INK};
        }}
        QLineEdit:hover, QComboBox:hover {{ border-color: #CBD5E1; }}
        QLineEdit:focus, QComboBox:focus {{ border-color: {BRAND}; }}
        QLineEdit[invalid="true"], QComboBox[invalid="true"] {{ border-color: #DC2626; }}
        QComboBox {{ padding-right: 27px; }}
        QComboBox::drop-down {{ width: 27px; border: none; }}
        QComboBox QAbstractItemView, QMenu {{ background: {PAPER}; border: 1px solid {STROKE}; }}
        QMenu::item {{ padding: 8px 16px; }}
        QMenu::item:selected {{ background: {BRAND_PALE}; }}
        QTableWidget {{ background: {PAPER}; border: none; outline: 0; }}
        QTableWidget::item {{ border-bottom: 1px solid #EDF2F7; padding: 0 {TABLE_CELL_PADDING}px; }}
        QTableWidget::item:selected {{ background: {BRAND_PALE}; color: {INK}; }}
        QTabWidget::pane {{ background: {PAPER}; border: none; }}
        QTabBar::tab {{ padding: 9px 14px; color: {MUTED}; border-bottom: 2px solid transparent; }}
        QTabBar::tab:selected {{ color: {BRAND_DARK}; border-bottom: 2px solid {BRAND}; }}
        QTabBar::tab:focus {{ background: {BRAND_PALE}; }}
        QPlainTextEdit {{ background: {PAPER}; border: 1px solid {STROKE}; border-radius: 8px; padding: 8px; }}
        QHeaderView {{ background: #F8FAFC; }}
        QHeaderView::section {{
            background: #F8FAFC; color: #475569; border: none;
            border-bottom: 1px solid {STROKE}; padding: 0 10px;
            font-size: 12px; font-weight: 600;
        }}
        QScrollArea {{ background: {PAPER}; border: none; }}
        QScrollBar:vertical {{ width: 11px; background: transparent; margin: 2px; }}
        QScrollBar::handle:vertical {{ background: #CBD5E1; border-radius: 3px; min-height: 32px; }}
        QScrollBar:horizontal {{ height: 11px; background: transparent; margin: 2px; }}
        QScrollBar::handle:horizontal {{ background: #CBD5E1; border-radius: 3px; min-width: 32px; }}
        QScrollBar::add-line, QScrollBar::sub-line {{ height: 0px; width: 0px; }}
        QScrollBar::add-page, QScrollBar::sub-page {{ background: transparent; }}
        QToolTip {{ background: {INK}; color: white; padding: 5px; border: 0; }}
    """)


def label(text: str, role: str = "") -> QLabel:
    widget = QLabel(text)
    widget.setTextFormat(Qt.TextFormat.PlainText)
    widget.setProperty("role", role)
    return widget


def button(text: str, variant: str = "", glyph: str | None = None) -> QPushButton:
    widget = QPushButton(text)
    widget.setProperty("variant", variant)
    widget.setCursor(Qt.CursorShape.PointingHandCursor)
    widget.setAutoDefault(False)
    if glyph:
        color = PAPER if variant == "primary" else BRAND_DARK if variant == "navigation" else MUTED
        widget.setIcon(icon(glyph, color))
        widget.setIconSize(QSize(17, 17))
    return widget


def set_invalid(widget: QWidget, invalid: bool) -> None:
    set_style_property(widget, "invalid", invalid)


def set_style_property(widget: QWidget, name: str, value) -> None:
    widget.setProperty(name, value)
    widget.style().unpolish(widget)
    widget.style().polish(widget)


class ComboBox(QComboBox):
    def __init__(self) -> None:
        super().__init__()
        self._indicator = icon("down")

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        options = QStyleOptionComboBox()
        self.initStyleOption(options)
        handle = self.style().subControlRect(
            QStyle.ComplexControl.CC_ComboBox, options, QStyle.SubControl.SC_ComboBoxArrow, self,
        )
        indicator = QRect(0, 0, 15, 15)
        indicator.moveCenter(handle.center())
        painter = QPainter(self)
        self._indicator.paint(painter, indicator)
        painter.end()


def icon(name: str, color: str = MUTED) -> QIcon:
    result = QIcon()
    for scale in (1, 2):
        pixmap = QPixmap(24 * scale, 24 * scale)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.scale(scale, scale)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        pen = QPen(QColor(color))
        pen.setWidthF(1.65)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        pen.setJoinStyle(Qt.PenJoinStyle.RoundJoin)
        painter.setPen(pen)

        def line(x1: float, y1: float, x2: float, y2: float) -> None:
            painter.drawLine(QPointF(x1, y1), QPointF(x2, y2))

        if name == "logo":
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor(BRAND))
            painter.drawRoundedRect(QRectF(0, 0, 24, 24), 6, 6)
            painter.setPen(QPen(QColor(PAPER), 1.4))
            line(7, 15, 12, 8)
            line(12, 8, 17, 15)
            line(7, 15, 17, 15)
            painter.setBrush(QColor(PAPER))
            for x, y in ((7, 15), (12, 8), (17, 15)):
                painter.drawEllipse(QPointF(x, y), 1.4, 1.4)
        elif name == "tasks":
            painter.drawRoundedRect(QRectF(4, 5, 16, 14), 2, 2)
            for y in (9, 13):
                line(8, y, 8.5, y)
                line(11, y, 16, y)
        elif name == "search":
            painter.drawEllipse(QRectF(4.5, 4.5, 10.5, 10.5))
            line(13.5, 13.5, 19, 19)
        elif name == "activity":
            line(3, 12, 7, 12)
            line(7, 12, 10, 6)
            line(10, 6, 14, 17)
            line(14, 17, 17, 12)
            line(17, 12, 21, 12)
        elif name == "data":
            painter.drawRoundedRect(QRectF(4, 4, 16, 16), 2, 2)
            line(4, 9, 20, 9)
            line(10, 9, 10, 20)
            line(4, 14, 20, 14)
        elif name == "settings":
            for y, x in ((7, 8), (12, 16), (17, 11)):
                line(4, y, x - 2, y)
                line(x + 2, y, 20, y)
                painter.drawEllipse(QPointF(x, y), 2, 2)
        elif name == "plus":
            line(6, 12, 18, 12)
            line(12, 6, 12, 18)
        elif name in ("left", "right", "down", "up"):
            points = {"left": ((14, 7), (9, 12), (14, 17)), "right": ((10, 7), (15, 12), (10, 17)),
                      "down": ((7, 10), (12, 15), (17, 10)), "up": ((7, 14), (12, 9), (17, 14))}
            a, b, c = points[name]
            line(*a, *b)
            line(*b, *c)
        painter.end()
        pixmap.setDevicePixelRatio(scale)
        result.addPixmap(pixmap)
    return result
