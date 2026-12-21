"""Shared Qt surfaces; presentation only, with native popup/keyboard behaviour.

No project, task manager or model is constructed here.  The startup installs the
theme once; standalone controls can use ``style_combo`` without starting an app.
"""
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPalette, QPen
from PySide6.QtWidgets import (
    QApplication, QMenu, QProxyStyle, QStyle, QStyledItemDelegate,
)


_ASSETS = Path(__file__).parent / "assets"
CHEVRON = (_ASSETS / "chevron_down.svg").as_posix()

COMBO_STYLE = """
QComboBox { background:#FFFEFC; color:#39342F; border:1px solid #DED8D1;
    border-radius:8px; padding:6px 32px 6px 10px; min-height:18px; combobox-popup:0; }
QComboBox:hover:enabled { border-color:#BEB1A4; background:#FFFFFF; }
QComboBox:focus, QComboBox:on { border-color:#E77926; }
QComboBox:disabled { background:#F5F3F0; color:#A49B92; border-color:#E8E2DA; }
QComboBox::drop-down { subcontrol-origin:padding; subcontrol-position:top right;
    border:0; width:28px; background:transparent; }
QComboBox::down-arrow { image:url('__CHEVRON__'); width:10px; height:7px; }
QComboBox QLineEdit { border:0; border-radius:0; padding:0; min-height:0; background:transparent; }
QComboBox QAbstractItemView { background:#FFFEFC; color:#39342F; border:1px solid #DED8D1;
    border-radius:9px; padding:4px; outline:0; selection-background-color:#FFF0E2; }
""".replace("__CHEVRON__", CHEVRON)

SHARED_STYLE = COMBO_STYLE + """
QToolTip { color:#51483F; background:#FFFEFC; border:1px solid #DED8D1; padding:5px 8px; }
QHeaderView::section { background:#FAF8F5; color:#817366; border:0; border-bottom:1px solid #E9E2DB; padding:7px; }
QTableView { background:white; alternate-background-color:#FCFAF7; border:1px solid #E9E2DB; border-radius:8px; gridline-color:#EFEAE4; }
QPushButton, QToolButton { color:#51483F; background:#FFFEFC; border:1px solid #E3DCD4;
    border-radius:8px; padding:6px 11px; min-height:18px; }
QPushButton:hover:enabled, QToolButton:hover:enabled { background:#F5F2ED; border-color:#CDBEAF; }
QPushButton:focus, QToolButton:focus { border-color:#E77926; }
QPushButton:pressed, QToolButton:pressed { background:#EEE8E0; }
QPushButton:disabled, QToolButton:disabled { color:#A79E95; background:#F7F5F2; border-color:#EBE6DF; }
QPushButton[uiRole="menu"] { padding-right:28px; }
QToolButton:checked { background:#FFF0E2; color:#A95920; border-color:#E8BD99; }
QToolButton#sectionDisclosure { text-align:left; border:0; background:transparent; font-weight:600; padding:5px 2px; }
QLabel#sectionSummary { color:#8B7E70; font-size:12px; }
QPushButton[uiRole="primary"], QPushButton#primaryExport { background:#E77926; color:#FFFFFF; border-color:#E77926; }
QPushButton[uiRole="primary"]:hover, QPushButton#primaryExport:hover { background:#D96D20; border-color:#D96D20; }
QPushButton[uiRole="primary"]:disabled, QPushButton#primaryExport:disabled { background:#F2E1D3; color:#AA9D91; border-color:#F2E1D3; }
QPushButton[uiRole="splitPrimary"] { background:#E77926; color:white; border-color:#E77926; border-top-right-radius:0; border-bottom-right-radius:0; }
QToolButton[uiRole="splitArrow"] { background:#E77926; color:white; border-color:#E77926; border-top-left-radius:0; border-bottom-left-radius:0; padding:6px; }
QPushButton[uiRole="splitPrimary"]:hover, QToolButton[uiRole="splitArrow"]:hover { background:#D96D20; }
QPushButton[uiRole="splitPrimary"]:disabled, QToolButton[uiRole="splitArrow"]:disabled { background:#F2E1D3; color:#AA9D91; border-color:#F2E1D3; }
QToolButton::menu-indicator { image:none; width:0; }
QPushButton::menu-indicator { image:url('__CHEVRON__'); width:10px; height:7px; subcontrol-position:right center; right:9px; }
QTabBar { background:transparent; qproperty-drawBase:0; }
QTabBar::tab { color:#807468; background:transparent; border:0; border-bottom:2px solid transparent;
    padding:8px 15px; margin-right:4px; }
QTabBar::tab:hover:enabled { color:#51463B; background:#F7F4EF; }
QTabBar::tab:selected { color:#AB5B22; border-bottom:2px solid #E77926; font-weight:600; }
QTabBar::tab:disabled { color:#B2A99F; }
QTabBar[uiRole="category"]::tab { padding:6px 12px; border:1px solid transparent; border-radius:7px; }
QTabBar[uiRole="category"]::tab:selected { background:#FFF0E2; border:1px solid #EFD6C2; color:#9B5726; }
QTabBar::scroller { width:30px; }
QTabBar QToolButton { border:0; border-radius:0; background:#FFFEFC; padding:3px; }
QMenu { color:#423A32; background:#FFFEFC; border:1px solid #DED8D1; border-radius:9px; padding:5px; }
QMenu::item { background:transparent; padding:8px 30px 8px 12px; border-radius:5px; margin:1px 0; }
QMenu::item:selected { background:#F2EEE8; color:#393129; }
QMenu::item:checked { color:#AB5B22; background:#FFF0E2; }
QMenu::item:disabled { color:#AAA096; }
QMenu::separator { height:1px; background:#EEE8E1; margin:5px 8px; }
QMenu::indicator { width:14px; height:14px; margin-left:4px; }
QMenu::indicator:checked { image:url('__CHECK__'); }
""".replace("__CHEVRON__", CHEVRON).replace("__CHECK__", (_ASSETS / "check.svg").as_posix())


class ThinArrowStyle(QProxyStyle):
    """Retain Qt's interaction and metrics, replace only filled arrow primitives."""

    def drawPrimitive(self, element, option, painter, widget=None):
        directions = {QStyle.PrimitiveElement.PE_IndicatorArrowDown: 0,
                      QStyle.PrimitiveElement.PE_IndicatorArrowRight: 1,
                      QStyle.PrimitiveElement.PE_IndicatorArrowUp: 2,
                      QStyle.PrimitiveElement.PE_IndicatorArrowLeft: 3}
        if element not in directions:
            return super().drawPrimitive(element, option, painter, widget)
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(QRectF(option.rect).center())
        painter.rotate(-90 * directions[element])
        color = option.palette.buttonText().color()
        painter.setPen(QPen(color, 1.4, Qt.PenStyle.SolidLine,
                            Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        painter.drawPolyline([QPointF(-3.5, -1.75), QPointF(0, 1.75), QPointF(3.5, -1.75)])
        painter.restore()


class ComboItemDelegate(QStyledItemDelegate):
    """One-line, DPI-aware rows with a persistent current-value check."""

    def __init__(self, combo):
        super().__init__(combo)
        self.combo = combo

    def sizeHint(self, option, index):
        size = super().sizeHint(option, index)
        return QSize(size.width() + 34, max(32, option.fontMetrics.height() + 14))

    def paint(self, painter, option, index):
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        rect = QRectF(option.rect).adjusted(1, 1, -1, -1)
        enabled = bool(index.flags() & Qt.ItemFlag.ItemIsEnabled)
        current = index.row() == self.combo.currentIndex()
        highlighted = bool(option.state & (QStyle.StateFlag.State_Selected | QStyle.StateFlag.State_MouseOver))
        if current or highlighted:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(QColor("#FFF0E2" if current else "#F3F0EB"))
            painter.drawRoundedRect(rect, 5, 5)
        color = QColor("#A65B25" if current and enabled else "#443B32" if enabled else "#AEA49A")
        painter.setPen(QPen(color, 1.5, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        if current:
            x, y = rect.left() + 12, rect.center().y()
            check = QPainterPath(QPointF(x - 3, y))
            check.lineTo(x, y + 3)
            check.lineTo(x + 5, y - 3)
            painter.drawPath(check)
        text_rect = option.rect.adjusted(31, 0, -9, 0)
        text = option.fontMetrics.elidedText(str(index.data() or ""), Qt.TextElideMode.ElideRight, text_rect.width())
        painter.setFont(option.font)
        painter.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, text)
        painter.restore()


def style_combo(combo):
    """A local rule wins over legacy panel QSS; signals and wheel logic stay Qt."""
    combo.setStyleSheet(COMBO_STYLE)
    combo.setItemDelegate(ComboItemDelegate(combo))
    combo.view().setSpacing(0)
    combo.view().setMouseTracking(True)
    combo.setAttribute(Qt.WidgetAttribute.WA_Hover)


class _MenuHints(QObject):
    def eventFilter(self, watched, event):  # noqa: N802 - Qt API
        if isinstance(watched, QMenu) and event.type() == QEvent.Type.Polish:
            # QAction reasons remain accessible without extra persistent labels.
            watched.setToolTipsVisible(True)
        return False


def apply_theme(app=None):
    """Install once per QApplication, using a new owned Fusion proxy style."""
    app = app or QApplication.instance()
    if app is None or getattr(app, "_vocalis_theme_installed", False):
        return
    style = ThinArrowStyle("Fusion")
    app.setStyle(style)
    app._vocalis_arrow_style = style
    palette = QPalette(app.palette())
    for role, value in ((QPalette.ColorRole.Window, '#FAF9F6'),
                        (QPalette.ColorRole.WindowText, '#39342F'),
                        (QPalette.ColorRole.Base, '#FFFFFF'),
                        (QPalette.ColorRole.AlternateBase, '#FCFAF7'),
                        (QPalette.ColorRole.Text, '#39342F'),
                        (QPalette.ColorRole.Button, '#FFFEFC'),
                        (QPalette.ColorRole.ButtonText, '#51483F'),
                        (QPalette.ColorRole.Highlight, '#FFF0E2'),
                        (QPalette.ColorRole.HighlightedText, '#9B5726'),
                        (QPalette.ColorRole.PlaceholderText, '#9F9387')):
        palette.setColor(role, QColor(value))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.Text, QColor('#A79E95'))
    palette.setColor(QPalette.ColorGroup.Disabled, QPalette.ColorRole.ButtonText, QColor('#A79E95'))
    app.setPalette(palette)
    app.setStyleSheet(app.styleSheet() + "\n" + SHARED_STYLE)
    app._vocalis_menu_hints = _MenuHints(app)
    app.installEventFilter(app._vocalis_menu_hints)
    app._vocalis_theme_installed = True
