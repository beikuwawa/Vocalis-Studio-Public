"""Audio-only workbench view; shared controllers own all file/audio operations.

No synthesizer, training screen, preloader or alternate processing backend is
constructed here. Signal names retain the existing land controller contract.
"""
from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message

import copy
from pathlib import Path

from PySide6.QtCore import QEvent, QModelIndex, QRect, QSize, Qt, Signal, QTimer, QSignalBlocker
from PySide6.QtGui import QIcon, QPainter, QPixmap
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QHBoxLayout, QHeaderView,
    QFormLayout, QLabel, QLineEdit, QMenu, QProgressBar, QPushButton, QScrollArea,
    QSizePolicy, QSplitter, QStyle, QStyledItemDelegate, QStyleOptionViewItem,
    QTabBar, QToolButton, QTreeView, QVBoxLayout, QWidget, QStackedWidget)

from voicepack_ui import theme
from voicepack_ui.air_waveform import WaveformEditor, native_track_timeline, paint_waveform
from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.export_controls import ExportPlaybackControls, ExportSettingsPanel
from voicepack_ui.land_workspace import LandTreeModel
from voicepack_ui.media_player import AudioPlayer
from voicepack_ui.tool_completion_widgets import ProjectCompletionBar
from voicepack_ui.tool_export_completion import ToolExportCompletionMonitor
from voicepack_ui.packaging_page import PackagingPage
from voicepack_backend.land_display_groups import (CATEGORY_ORDER, SECTION_LABELS,
    display_category, display_section, category_label)


# 页面样式：色值保持原浅色字面量，深色由 theme.apply_style 按角色映射；
# 字号/圆角/间距取 theme 令牌。白色一律写 6 位 #FFFFFF——映射器只认 6 位 hex，
# 3 位 #fff 会在深色下原样透传成浅色残块。导出主钮接本地 #primary 三档
# （四态由应用级样式表兜底），页面级只补分体按钮的拼角与配套箭头钮。
WORKBENCH_STYLE = '''QWidget#toolsWorkbench {background:#FFFFFF;color:#39342e;}
    QLineEdit,QPlainTextEdit {background:#FFFFFF;border:1px solid #e9e2da;border-radius:%(r_chip)dpx;padding:%(pad_xs)dpx;}
    QTreeView {border:0;background:#FFFFFF;alternate-background-color:#fcfaf8;}
    QTreeView::item {padding:%(pad_xs)dpx 0;}
    QTreeView::item:selected {background:#fff0e1;color:#b96522;}
    QLabel#muted {color:#93877c;}
    QSplitter::handle {background:#f2ede7;}
    QProgressBar {border:0;background:#f4eee7;max-height:4px;}
    QProgressBar::chunk {background:#e8893e;}
    QPushButton#primary {border-top-right-radius:0;border-bottom-right-radius:0;}
    QToolButton#exportSplitArrow {background:#E77926;color:#FFFFFF;border:1px solid #E77926;
        border-top-left-radius:0;border-bottom-left-radius:0;padding:%(pad_s)dpx;}
    QToolButton#exportSplitArrow:hover:enabled {background:#D66C20;border-color:#D66C20;}
    QToolButton#exportSplitArrow:pressed:enabled {background:#C7651E;border-color:#C7651E;}
    QToolButton#exportSplitArrow:disabled {background:#F5F3F0;color:#9B958E;border-color:#E8E2DA;}
''' % dict(
    r_chip=theme.radius("chip"), pad_xs=theme.space("xs"), pad_s=theme.space("s"),
)


class _ToolWaveform(WaveformEditor):
    def __init__(self, empty_label, parent=None):
        super().__init__(parent)
        self.empty_label = empty_label

    def paintEvent(self, event):
        painter = QPainter(self)
        paint_waveform(painter, self.rect(), self.peaks, self.selection, self.frames,
                       self.rate, empty_label=self.empty_label)


class _ToolTriggerModel(LandTreeModel):
    """Exact English navigation; audited meaning is tooltip-only."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._completion_icons = {}
        theme.on_theme_changed(self._refresh_completion_icons)

    def _refresh_completion_icons(self, _mode):
        """完成度圆点是主题相关自绘图标：换肤后清缓存并整树重发 DecorationRole。"""
        self._completion_icons.clear()
        for identity in self.slot_nodes:
            index = self.index_for_slot(identity)
            self.dataChanged.emit(index, index, [Qt.ItemDataRole.DecorationRole])

    def _completion_icon(self, completed):
        if completed not in self._completion_icons:
            pixmap = QPixmap(10, 10)
            pixmap.fill(Qt.GlobalColor.transparent)
            painter = QPainter(pixmap)
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(theme.qcolor('#D6A270') if completed else theme.qcolor('#E5E0DB'))
            painter.drawEllipse(3, 3, 5, 5)
            painter.end()
            self._completion_icons[completed] = QIcon(pixmap)
        return self._completion_icons[completed]

    def data(self, index, role=Qt.ItemDataRole.DisplayRole):
        if index.isValid():
            node = self.node(index)
            if role == Qt.ItemDataRole.CheckStateRole:
                return None
            if role == Qt.ItemDataRole.DecorationRole and node.kind == 'slot' and index.column() == 0:
                return self._completion_icon(node.identity in self.export_completion.get('completed', {}))
            if role == Qt.ItemDataRole.ToolTipRole and node.kind == 'slot':
                text = str(super().data(index, role) or '').replace(
                    tr('台词留空不会生成音频；需要空文件时请明确插入0.1秒静音。'),
                    tr('向当前触发逐条拖入音频，处理后可试听、编辑和导出；已有音轨不要求填写台词。'))
                identity = node.identity
                if identity in self.export_completion.get('completed', {}):
                    result = self.export_completion['completed'][identity]
                    status = tr('已完成：目标文件存在且头部有效；不代表音质验收。\n{value_1}', value_1=str(result.get('path', '')))
                elif identity in self.export_completion.get('unknown', {}):
                    status = tr('成品待核验：{value_1}', value_1=self.export_completion['unknown'][identity])
                elif identity in self.export_completion.get('incomplete', {}):
                    status = tr('待完成：{value_1}', value_1=self.export_completion['incomplete'][identity])
                else:
                    status = tr('成品尚未核验')
                return tr('{value_1}\n触发：{value_2}\n{value_3}', value_1=text, value_2=str(node.data.get('stem', '')), value_3=status)
            if role == Qt.ItemDataRole.ToolTipRole and node.kind == 'family':
                meaning = next((child.data.get('description', '') for child in node.children
                                if child.data.get('description')), '')
                return '\n'.join(filter(None, (node.data.get('source_key'), meaning)))
            if role == Qt.ItemDataRole.DisplayRole and index.column() == 0:
                if node.kind == 'slot':
                    return node.data.get('filename') or node.data.get('stem')
                if node.kind == 'family':
                    return node.data.get('source_key') or node.data.get('label') or super().data(index, role)
                if node.kind == 'group':
                    return node.identity.removeprefix('crew:')
        return super().data(index, role)

    def flags(self, index):
        return super().flags(index) & ~Qt.ItemFlag.ItemIsUserCheckable

    def state(self, item):
        if item.get('status') == 'stale' and (item.get('current_audio') or {}).get('source_kind') in ('external', 'silence', 'copy'):
            item = dict(item, status='completed')
        return super().state(item)


class _TriggerTree(QTreeView):
    """Reflow navigation text after splitter/viewport changes, not model reset."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._reflow = QTimer(self)
        self._reflow.setSingleShot(True)
        self._reflow.timeout.connect(self.doItemsLayout)

    def viewportEvent(self, event):  # noqa: N802 - Qt API
        result = super().viewportEvent(event)
        timer = getattr(self, '_reflow', None)
        if event.type() == QEvent.Type.Resize and timer is not None and not timer.isActive():
            timer.start(0)
        return result


class _TriggerDelegate(QStyledItemDelegate):
    """Render the exact full identifier, wrapping without changing stored text."""
    def sizeHint(self, option, index):  # noqa: N802 - Qt API
        view = self.parent()
        depth, parent = 1, index.parent()
        while parent.isValid():
            depth += 1
            parent = parent.parent()
        width = max(24, view.viewport().width() - depth * view.indentation() - 30)
        height = option.fontMetrics.boundingRect(QRect(0, 0, width, 4096),
            Qt.TextFlag.TextWrapAnywhere, str(index.data() or '')).height()
        # Reserve a stable small summary line, so later directory observations
        # do not jump the scroll position or require a model reset.
        summary_height = option.fontMetrics.height() + 3 if index.data(Qt.ItemDataRole.UserRole + 1) == 'slot' else 0
        return QSize(width, max(30, height + 14 + summary_height))

    def paint(self, painter, option, index):
        styled = QStyleOptionViewItem(option)
        self.initStyleOption(styled, index)
        view = self.parent()
        text = styled.text
        area = view.style().subElementRect(QStyle.SubElement.SE_ItemViewItemText, styled, view)
        styled.text = ''
        view.style().drawControl(QStyle.ControlElement.CE_ItemViewItem, styled, painter, view)
        painter.save()
        painter.setFont(styled.font)
        painter.setPen(theme.qcolor('#AB602A') if styled.state & QStyle.StateFlag.State_Selected
                       else theme.qcolor('#61564B'))
        is_slot = index.data(Qt.ItemDataRole.UserRole + 1) == 'slot'
        summary_height = option.fontMetrics.height() + 3 if is_slot else 0
        painter.drawText(area.adjusted(2, 5, -5, -5 - summary_height),
            Qt.AlignmentFlag.AlignVCenter | Qt.TextFlag.TextWrapAnywhere, text)
        summary = str(index.data(Qt.ItemDataRole.UserRole + 3) or '')
        if summary:
            painter.setPen(theme.qcolor('#9A8D80'))
            painter.drawText(area.adjusted(2, area.height() - summary_height - 3, -5, -3),
                Qt.AlignmentFlag.AlignVCenter, summary)
        painter.restore()


class _AudioDrop(QFrame):
    fileDropped = Signal(str)
    rejected = Signal(str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.allowed = False
        self.setAcceptDrops(True)

    @staticmethod
    def local_file(mime):
        urls = mime.urls() if mime.hasUrls() else []
        return urls[0].toLocalFile() if len(urls) == 1 and urls[0].isLocalFile() else ''

    def dragEnterEvent(self, event):
        if self.allowed and self.local_file(event.mimeData()):
            event.acceptProposedAction()
        else:
            event.ignore()

    def dropEvent(self, event):
        path = self.local_file(event.mimeData())
        if not self.allowed or not path or not Path(path).is_file():
            self.rejected.emit(tr('请选择当前槽位，并且只拖入一个本地音频文件。'))
            event.ignore()
            return
        self.fileDropped.emit(path)
        event.acceptProposedAction()


class _ToolsExportSettingsPanel(ExportSettingsPanel):
    """Presentation-only reflow of the same settings and persistence."""
    def __init__(self, parent=None):
        super().__init__(parent)
        outer = self.layout()
        disclosure = outer.takeAt(0).layout()
        while disclosure.count():
            disclosure.takeAt(0)
        disclosure.deleteLater()
        outer.insertWidget(0, self.processing_toggle)
        outer.insertWidget(2, self.toggle)
        content = self.processing_details.widget()
        form = content.layout()
        levels = self.target.parentWidget()
        removed = form.takeRow(levels)
        for control in (self.target, self.tolerance, self.peak):
            levels.layout().removeWidget(control)
            control.setParent(content)
        if removed.labelItem and removed.labelItem.widget():
            removed.labelItem.widget().deleteLater()
        levels.deleteLater()
        for index, (label, control) in enumerate(((tr('目标响度'), self.target), (tr('容差'), self.tolerance), (tr('最大真峰值'), self.peak)), 1):
            form.insertRow(index, label, control)
        specs = self.rate.parentWidget()
        detail = self.details.widget()
        removed = detail.layout().takeRow(specs)
        for control in (self.rate, self.channels):
            specs.layout().removeWidget(control)
            control.setParent(detail)
        if removed.labelItem and removed.labelItem.widget():
            removed.labelItem.widget().deleteLater()
        specs.deleteLater()
        detail.layout().insertRow(1, tr('采样率'), self.rate)
        detail.layout().insertRow(2, tr('声道'), self.channels)
        for layout in (form, detail.layout()):
            layout.setRowWrapPolicy(QFormLayout.RowWrapPolicy.WrapLongRows)
        self.processing_details.setMaximumHeight(300)
        self.details.setMaximumHeight(320)
        self.processing_hint.setText(tr('导入时处理一次；剪辑与导出不重复处理。设置修改后需明确应用到当前项。'))
        self._summary()

    def _summary(self, *_):
        super()._summary()
        if hasattr(self, 'loudness'):
            text = (tr('导入后处理 · %g LUFS') % self.target.value()) if self.loudness.isChecked() else tr('导入后处理 · 响度关闭')
            self.processing_toggle.setText(text)
            self.processing_toggle.setToolTip(tr('最大真峰值 %g dBTP；导入时处理一次。') % self.peak.value())
            self.toggle.setText(tr('导出设置 · WAV / {encoding}', encoding=self.encoding.currentText()))

    def _done(self, token, result, error):
        super()._done(token, result, error)
        self.status.setText(self.status.text().replace(tr('之后生成的音轨'), tr('之后导入的音轨')))


class ToolsWorkbench(QWidget):
    """Single page for importing, listening, editing and safely exporting audio."""
    # Existing controller protocol. generate_requested has no UI affordance.
    generate_requested = Signal(str)
    task_submitted = Signal(str)
    text_changed = Signal(str, str)
    slot_selected = Signal(str)
    playback_requested = Signal(str, str, bool)
    playback_source_changed = Signal(str)
    import_requested = Signal(str, str)
    silence_requested = Signal(str)
    allocation_requested = Signal(str, str)
    undo_allocation_requested = Signal()
    edit_requested = Signal(str, str, object)
    export_requested = Signal(list)
    retry_requested = Signal(str)
    remedy_requested = Signal(str)
    open_table_requested = Signal()
    # 共享的 LandWorkspaceController._connect 无条件接这两个信号（工具台复用其控制器），
    # 工具台自身没有保存入口，但信号必须存在，否则控制器在构造时 AttributeError。
    save_table_requested = Signal()
    save_table_as_requested = Signal()
    reload_table_requested = Signal()
    retry_text_requested = Signal()
    cancel_requested = Signal()
    open_output_requested = Signal()
    language_changed = Signal(str)
    apply_processing_requested = Signal(str)
    locate_export_requested = Signal(str)
    air_distribution_requested = Signal()

    def __init__(self, parent=None, *, player=None, manager=None, **_unused):
        super().__init__(parent)
        self.project, self.config, self.project_id, self.speaker_id = None, {}, '', ''
        self.manager, self.controller = manager, None
        self.store, self._descriptors, self._tracks = {}, {}, {}
        self._active_slot, self._busy, self._closed = '', False, False
        self._closing, self._shutdown_prepared = False, False
        self._close_pages_enabled = None
        self._context_generation = 0
        self._expanded, self._scroll_positions = set(), {}
        self._player_identity = None
        self._wave_identity = None
        self._loading_text, self._text_dirty = False, False
        self._sidebar_requested = False
        self._completion_key, self._completion_snapshot = None, {}
        self.setObjectName('toolsWorkbench')
        self.setMinimumSize(760, 540)
        theme.apply_style(self, WORKBENCH_STYLE)
        self._build(player)
        self.completion_monitor = ToolExportCompletionMonitor(self, include_air=True)
        self.completion_monitor.changed.connect(self._completion_changed)
        self.export_settings_panel.settings_changed.connect(self._configure_completion)

    def _build(self, player):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(16, 12, 16, 12)
        outer.setSpacing(9)
        header = QHBoxLayout()
        self.project_title = QLabel(tr('音频制作工作台'))
        theme.apply_style(self.project_title,
                          'font-size:%dpx;font-weight:600;' % theme.font_size("page"))
        self.project_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.category_label = QLabel()
        self.category_label.setObjectName('muted')
        header.addWidget(self.project_title, 1)
        header.addWidget(self.category_label)
        self.open_output = QPushButton(tr('打开成品'))
        self.open_output.clicked.connect(self.open_output_requested)
        self.settings_toggle = QPushButton(tr('处理与导出设置'))
        self.settings_toggle.setCheckable(True)
        self.settings_toggle.toggled.connect(self._toggle_sidebar)
        header.addWidget(self.open_output)
        self.distribute_air = QPushButton(tr('分配已有成品'))
        self.distribute_air.setToolTip(tr('复用已确认的空战中文正式成品规则；先核对65项，不生成或补造音频。'))
        self.distribute_air.clicked.connect(self.air_distribution_requested)
        self.distribute_air.hide()
        header.addWidget(self.distribute_air)
        header.addWidget(self.settings_toggle)
        outer.addLayout(header)
        self.completion_bar = ProjectCompletionBar(self)
        outer.addWidget(self.completion_bar)
        self.tabs = QTabBar()
        self.tabs.addTab(tr('项目制作'))
        self.tabs.addTab(tr('校对打包'))
        self.tabs.setExpanding(False)
        outer.addWidget(self.tabs)
        self.workspace_pages = QStackedWidget()
        outer.addWidget(self.workspace_pages, 1)
        self.production_page = QWidget()
        self.workspace_pages.addWidget(self.production_page)
        outer = QVBoxLayout(self.production_page)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(9)
        # Per-operation progress remains distinct from actual project products.
        self.progress = QProgressBar(self)
        self.progress.setTextVisible(False)
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.hide()
        self.splitter = QSplitter(Qt.Orientation.Horizontal)
        self.splitter.setChildrenCollapsible(False)
        self.left = QWidget()
        self.left.setMinimumWidth(170)
        left_layout = QVBoxLayout(self.left)
        left_layout.setContentsMargins(0, 0, 8, 0)
        left_layout.setSpacing(7)
        self.language = ScrollSafeComboBox()
        for label, code in ((tr('中文'), 'zh'), (tr('日语'), 'jp'), (tr('英语'), 'en')):
            self.language.addItem(label, code)
        self.language.currentIndexChanged.connect(self._language_changed)
        self.sections = ScrollSafeComboBox()
        for code in ('crew', 'radio'):
            self.sections.addItem(tr(SECTION_LABELS[code]), code)
        self.sections.currentIndexChanged.connect(self._section_changed)
        self.categories = ScrollSafeComboBox()
        self.categories.setMinimumContentsLength(10)
        self.categories.setSizeAdjustPolicy(ScrollSafeComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.categories.currentIndexChanged.connect(self._category_changed)
        classify = QVBoxLayout()
        classify.setSpacing(6)
        classify.addWidget(self.language)
        classify.addWidget(self.sections)
        classify.addWidget(self.categories, 1)
        left_layout.addLayout(classify)
        self.search = QLineEdit()
        self.search.setPlaceholderText(tr('搜索触发或说明'))
        self.search.textChanged.connect(self._filter_changed)
        left_layout.addWidget(self.search)
        self.model = _ToolTriggerModel(self)
        self.model.textEdited.connect(self.text_changed)
        self.tree = _TriggerTree()
        self.tree.setModel(self.model)
        self.tree.setItemDelegate(_TriggerDelegate(self.tree))
        self.tree.setTextElideMode(Qt.TextElideMode.ElideNone)
        self.tree.setWordWrap(True)
        self.tree.setHeaderHidden(True)
        self.tree.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.tree.header().setSectionResizeMode(0, QHeaderView.ResizeMode.Stretch)
        self.tree.header().setStretchLastSection(False)
        self.tree.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.tree.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.tree.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        for column in (1, 2, 3):
            self.tree.setColumnHidden(column, True)
        self.tree.selectionModel().currentChanged.connect(self._selection_changed)
        self.tree.expanded.connect(lambda index: self._remember_expansion(index, True))
        self.tree.collapsed.connect(lambda index: self._remember_expansion(index, False))
        left_layout.addWidget(self.tree, 1)
        self.retry_load = QPushButton(tr('重试载入'))
        self.retry_load.clicked.connect(self.reload_table_requested)
        self.retry_load.hide()
        left_layout.addWidget(self.retry_load)
        self.splitter.addWidget(self.left)
        self.center = _AudioDrop()
        self.center.setMinimumWidth(300)
        self.center.fileDropped.connect(self._drop)
        self.center.rejected.connect(self.set_error)
        central = QVBoxLayout(self.center)
        central.setContentsMargins(12, 0, 8, 0)
        central.setSpacing(6)
        title = QHBoxLayout()
        self.edit_title = QLabel(tr('选择一个触发槽位'))
        theme.apply_style(self.edit_title,
                          'font-size:%dpx;font-weight:600;' % theme.font_size("section"))
        self.edit_title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        title.addWidget(self.edit_title, 1)
        self.import_button = QPushButton(tr('导入音频'))
        self.import_button.setToolTip(tr('选择单个PCM WAV文件导入当前槽位；不做批量或自动匹配。'))
        self.import_button.clicked.connect(lambda: self._import(''))
        title.addWidget(self.import_button)
        central.addLayout(title)
        self.drop_note = QLabel(tr('拖入单个PCM WAV到当前槽位；不会自动匹配其他槽位。'))
        self.drop_note.setObjectName('muted')
        self.drop_note.setWordWrap(True)
        central.addWidget(self.drop_note)
        self.wave = _ToolWaveform(tr('向当前触发拖入一个音频文件'))
        self.waveform = self.wave
        self.wave.setMinimumHeight(120)
        self.wave.selectionChanged.connect(lambda _selection: self._refresh_actions())
        central.addWidget(self.wave, 1)
        # 试听播放器惰性构造：QtMultimedia 后端首次初始化约 0.8s（2026-10-26 剖析，
        # QMediaPlayer 545ms + QAudioOutput 217ms，进程内只付一次）。它不参与
        # 页面填充，所以打开工作台与“校对打包”都不该为它付冷启动税；首次真正
        # 需要试听（选中已有音轨的槽位）或显式播放时才建。
        self._center_layout = central
        self._player_slot = central.count()
        self._player = player
        if player is not None:
            self._attach_player(player)
        self.playback_controls = ExportPlaybackControls()
        self.playback_controls.source_changed.connect(self._source_changed)
        self.playback_controls.retry_requested.connect(lambda: self.retry_requested.emit(self._active_slot))
        central.addWidget(self.playback_controls)
        trim = QHBoxLayout()
        self.keep, self.remove, self.reselect = QPushButton(tr('保留选区')), QPushButton(tr('删除选区')), QPushButton(tr('重选'))
        self.undo, self.restore = QPushButton(tr('撤销')), QPushButton(tr('还原音轨'))
        for button, operation in ((self.keep, 'keep'), (self.remove, 'remove'), (self.undo, 'undo'), (self.restore, 'restore')):
            button.clicked.connect(lambda _checked=False, value=operation: self._edit(value))
        self.reselect.clicked.connect(self.clear_selection)
        for button in (self.keep, self.remove, self.reselect, self.undo, self.restore):
            trim.addWidget(button)
        central.addLayout(trim)
        self.remedy_button = QPushButton(tr('手动处理音轨'))
        self.remedy_button.clicked.connect(lambda: self.remedy_requested.emit(self._active_slot))
        self.remedy_button.hide()
        central.addWidget(self.remedy_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.family_tools = QWidget()
        allocation = QHBoxLayout(self.family_tools)
        allocation.setContentsMargins(0, 0, 0, 0)
        self.fill_button = QPushButton(tr('补齐空位'))
        self.rearrange_button = QPushButton(tr('重排分配'))
        self.undo_allocation_button = QPushButton(tr('撤销分配'))
        self.silence_button = QPushButton(tr('0.1秒静音'))
        self.fill_button.clicked.connect(lambda: self._allocate('fill'))
        self.rearrange_button.clicked.connect(lambda: self._allocate('rearrange'))
        self.undo_allocation_button.clicked.connect(self.undo_allocation_requested)
        self.silence_button.clicked.connect(lambda: self.silence_requested.emit(self._active_slot))
        for button in (self.fill_button, self.rearrange_button, self.undo_allocation_button, self.silence_button):
            allocation.addWidget(button)
        allocation.addStretch(1)
        central.addWidget(self.family_tools)
        self.splitter.addWidget(self.center)
        self.sidebar = QScrollArea()
        self.sidebar.setWidgetResizable(True)
        self.sidebar.setFrameShape(QFrame.Shape.NoFrame)
        self.sidebar.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.sidebar.setMinimumWidth(0)
        self.sidebar.setMaximumWidth(350)
        sidebar_content = QWidget()
        side_layout = QVBoxLayout(sidebar_content)
        side_layout.setContentsMargins(8, 0, 0, 0)
        self.export_settings_panel = _ToolsExportSettingsPanel()
        self.export_settings_panel.set_scroll_area(self.sidebar)
        side_layout.addWidget(self.export_settings_panel)
        self.apply_processing = QPushButton(tr('应用到当前项'))
        self.apply_processing.setToolTip(tr('从当前原始来源建立新的处理版本；旧音轨和历史保留。'))
        self.apply_processing.clicked.connect(lambda: self.apply_processing_requested.emit(self._active_slot))
        side_layout.addWidget(self.apply_processing)
        side_layout.addStretch(1)
        self.sidebar.setWidget(sidebar_content)
        self.splitter.addWidget(self.sidebar)
        self.sidebar.hide()
        self.splitter.setStretchFactor(0, 0)
        self.splitter.setStretchFactor(1, 1)
        self.splitter.setStretchFactor(2, 0)
        self.splitter.setSizes([235, 700, 300])
        outer.addWidget(self.splitter, 1)
        self.summary = QLabel(tr('正在载入触发…'))
        self.summary.setObjectName('muted')
        self.summary.setWordWrap(True)
        outer.addWidget(self.summary)
        footer = QHBoxLayout()
        self.task_status = QLabel(tr('导入当前槽位音频后，沿现有处理、音轨和安全导出流程继续。'))
        self.task_status.setWordWrap(True)
        self.task_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        footer.addWidget(self.task_status, 1)
        self.cancel_button = QPushButton(tr('取消处理'))
        self.cancel_button.clicked.connect(self.cancel_requested)
        footer.addWidget(self.cancel_button)
        self.locate_export = QPushButton(tr('定位文件'))
        self.locate_export.clicked.connect(lambda: self.locate_export_requested.emit(self._active_slot))
        footer.addWidget(self.locate_export)
        self.export_button = QPushButton(tr('导出当前'))
        self.export_button.setObjectName('primary')
        self.export_button.clicked.connect(lambda: self._export('current'))
        self.export_more = QToolButton()
        self.export_more.setObjectName('exportSplitArrow')
        self.export_more.setArrowType(Qt.ArrowType.DownArrow)
        self.export_more.setPopupMode(QToolButton.ToolButtonPopupMode.InstantPopup)
        self.export_more.setAccessibleName(tr('导出范围'))
        self.export_more.setToolTip(tr('选择当前分类或整包已完成项的导出范围。'))
        export_menu = QMenu(self.export_more)
        export_menu.addAction(tr('导出当前分类'), lambda: self._export('group'))
        export_menu.addAction(tr('导出整包已完成项'), lambda: self._export('all'))
        self.export_more.setMenu(export_menu)
        export_actions = QHBoxLayout()
        export_actions.setContentsMargins(0, 0, 0, 0)
        export_actions.setSpacing(0)
        export_actions.addWidget(self.export_button)
        export_actions.addWidget(self.export_more)
        footer.addLayout(export_actions)
        outer.addLayout(footer)
        self._refresh_actions()
        self.packaging_page = PackagingPage(self.workspace_pages, manager=self.manager)
        self.workspace_pages.addWidget(self.packaging_page)
        self.tabs.currentChanged.connect(self._tab_changed)

    def _attach_player(self, player):
        player.setParent(self.center)
        self._center_layout.insertWidget(self._player_slot, player)

    @property
    def player(self):
        """试听播放器（惰性）：首次访问才构造 QtMultimedia 后端（~0.8s）。"""
        if self._player is None:
            from voicepack_backend.tool_paths import get_tool_paths
            self._player = AudioPlayer(self.center, compact=True, time_precision_ms=True,
                                       ffmpeg_path=get_tool_paths().export_ffmpeg)
            self._center_layout.insertWidget(self._player_slot, self._player)
        return self._player

    def _stop_player(self):
        if self._player is not None:
            self._player.stop()
            self._player.set_audio(None)

    def stop_playback(self):
        """控制器/离开路径的停播入口：播放器没建就没有声音可停，不触发构造。"""
        if self._player is not None:
            self._player.stop()

    def _tab_changed(self, index):
        if index == 1:
            self.commit_active_editor()
            if ((self.controller and not self.controller.flush_pending())
                    or not self.export_settings_panel.flush()):
                with QSignalBlocker(self.tabs):
                    self.tabs.setCurrentIndex(0)
                return
            if self.project:
                config = dict(self.config)
                if config.get('category') == 'air':
                    config['language'] = self.language.currentData()
                if not self.packaging_page.set_context(self.project, config):
                    with QSignalBlocker(self.tabs):
                        self.tabs.setCurrentIndex(0)
                    return
            self._stop_player()
            self.completion_monitor.stop()
            self._completion_key = None
        self.workspace_pages.setCurrentIndex(index)
        self.settings_toggle.setVisible(index == 0)
        if index == 0:
            self._configure_completion()
            self.completion_monitor.refresh()

    def set_context(self, project, config, project_id='', speaker_id='', *_unused):
        self.completion_monitor.stop()
        self._completion_key, self._completion_snapshot = None, {}
        self.model.set_export_completion({})
        self.commit_active_editor()
        self._stop_player()
        self._context_generation += 1
        self.project, self.config = Path(project).resolve(), copy.deepcopy(config)
        self.project_id = project_id or config.get('project_id', '')
        self.speaker_id = speaker_id
        self._active_slot, self._player_identity = '', None
        self._wave_identity = None
        self.store = {}
        self.model.states.clear()
        self.model.waves.clear()
        self.model.set_store({})
        self._descriptors.clear()
        self._tracks.clear()
        self.project_title.setText(config.get('name') or tr('音频制作工作台'))
        air = config.get('category') == 'air'
        self.completion_bar.show()
        self.completion_bar.set_snapshot(0, 0, checking=True)
        self.category_label.setText(tr('空战 · 音频工作台') if air else tr('陆战 · 音频工作台'))
        self.language.setVisible(air)
        self.sections.setVisible(not air)
        self.categories.setVisible(not air)
        self.family_tools.setVisible(not air)
        # All distribution entry points now live on the shared packaging page.
        self.distribute_air.hide()
        self.language.blockSignals(True)
        self.language.setCurrentIndex(max(0, self.language.findData(config.get('language', 'zh'))))
        self.language.blockSignals(False)
        self.export_settings_panel.set_context(self.project, config)
        self.clear_playback()
        self.packaging_page.set_context(self.project, config)

    def _adapt_store(self, store):
        if self.config.get('category') != 'air':
            return copy.deepcopy(store)
        section = store.get('languages', {}).get(self.language.currentData(), store)
        items = copy.deepcopy(section.get('items') or {})
        for identity, row in items.items():
            row.update(item_id=identity, group_id='air', section='crew', family_id=identity)
            row.setdefault('stem', row.get('trigger_id', identity))
        return {'items': items, 'order': list(section.get('order') or items),
            'groups': [{'group_id': 'air', 'label': tr('空战触发')}], 'families': []}

    def set_store(self, store):
        self.store = copy.deepcopy(store)
        old_scroll = self.tree.verticalScrollBar().value()
        shown = self._adapt_store(store)
        if self.config.get('category') == 'air':
            self.model.section, self.model.category = 'crew', ''
        self.model.set_store(shown)
        if self.model.items:
            self.retry_load.hide()
        self._populate_categories()
        for index in range(self.model.rowCount()):
            self.tree.setExpanded(self.model.index(index, 0), True)
        for identity in self._expanded:
            node = self.model.family_nodes.get(identity)
            if node:
                self.tree.setExpanded(self.model.createIndex(node.parent_node.children.index(node), 0, node), True)
        self.tree.verticalScrollBar().setValue(old_scroll)
        if self._active_slot in self.model.items and not self._text_dirty:
            self._load_text(self.model.items[self._active_slot].get('text', ''))
        self._summary()
        self._refresh_actions()
        self._configure_completion()

    def _populate_categories(self):
        if self.config.get('category') == 'air':
            return
        current = self.model.category
        self.categories.blockSignals(True)
        self.categories.clear()
        for category in CATEGORY_ORDER.get(self.model.section, ()):
            self.categories.addItem(category.removeprefix('crew:'), category)
            self.categories.setItemData(self.categories.count() - 1,
                category_label(category, self.model.groups), Qt.ItemDataRole.ToolTipRole)
        found = self.categories.findData(current)
        self.categories.setCurrentIndex(max(0, found))
        self.categories.blockSignals(False)
        category = self.categories.currentData() or ''
        if category != self.model.category:
            self.model.category = category
            self.model.rebuild()

    def _summary(self):
        visible = sum(self.model.in_category(row) for row in self.model.items.values())
        ready = sum(self.model.ready(row) for row in self.model.items.values())
        available = sum(bool(row.get('current_audio')) for row in self.model.items.values())
        text = tr('当前分类 {value_1} 项 · 共 {value_2} 个槽位 · 已有音频 {value_3} · 已核验就绪 {value_4}', value_1=visible, value_2=len(self.model.items), value_3=available, value_4=ready)
        if self.config.get('category') in ('land', 'air'):
            snapshot = self._completion_snapshot
            completed, incomplete = snapshot.get('completed', {}), snapshot.get('incomplete', {})
            current = sum(identity in completed for identity, row in self.model.items.items() if self.model.in_category(row))
            unknown = max(0, len(self.model.items) - len(completed) - len(incomplete))
            text += tr(' · 已完成 {value_1} · 待完成 {value_2} · 当前分类成品 {value_3}/{value_4}', value_1=len(completed), value_2=len(incomplete), value_3=current, value_4=visible)
            if unknown:
                text += tr(' · 待核验 {value_1}', value_1=unknown)
        self.summary.setText(text)

    def _configure_completion(self, *_):
        if (self._closed or not self.isVisible() or not self.production_page.isVisible()
                or not self.project or not self.model.items):
            return
        try:
            settings = self.export_settings_panel.values()  # No flush or filesystem I/O on the GUI thread.
        except ValueError as exc:
            self.completion_bar.set_snapshot(0, len(self.model.items), len(self.model.items), message=str(exc))
            return
        rows = [self.model.items[identity] for identity in self.model.order]
        mapping = tuple(tuple(row.get(field) for field in ('item_id', 'group_id', 'section', 'stem', 'filename', 'trigger_id'))
                        for row in rows)
        language = self.language.currentData() if self.config.get('category') == 'air' else None
        key = (str(self.project), settings.get('export_root'), language, mapping)
        if key != self._completion_key:
            self._completion_key = key
            self.completion_monitor.set_context(self.project, settings, rows,
                dict(self.config, language=language) if language else self.config)

    def _completion_changed(self, snapshot):
        if self._closed:
            return
        self._completion_snapshot = snapshot
        self.model.set_export_completion(snapshot)
        done = len(snapshot.get('completed', {}))
        total = snapshot.get('total', 0)
        unknown = max(0, total - done - len(snapshot.get('incomplete', {})))
        messages = list(snapshot.get('errors', {}).values()) + list(snapshot.get('unknown', {}).values())[:3]
        self.completion_bar.set_snapshot(done, total, unknown, snapshot.get('checking', False), '\n'.join(messages))
        self._summary()

    def _section_changed(self, _index):
        if not hasattr(self, 'model'):
            return
        self.commit_active_editor()
        self.model.section, self.model.category = self.sections.currentData(), ''
        self._clear_active()
        self.set_store(self.store)

    def _category_changed(self, _index):
        if not hasattr(self, 'model'):
            return
        self.commit_active_editor()
        self.model.category = self.categories.currentData() or ''
        self._clear_active()
        self.set_store(self.store)

    def _filter_changed(self, *_):
        self.model.query = self.search.text().strip()
        self.set_store(self.store)

    def _language_changed(self, _index):
        self.commit_active_editor()
        self.completion_monitor.stop()
        self._completion_key, self._completion_snapshot = None, {}
        self.model.set_export_completion({})
        self.completion_bar.set_snapshot(0, 0, checking=True)
        self._context_generation += 1
        self._descriptors.clear()
        self._tracks.clear()
        self.model.states.clear()
        self.model.waves.clear()
        self._clear_active()
        self.language_changed.emit(self.language.currentData())

    def _remember_expansion(self, index, expanded):
        if index.data(Qt.ItemDataRole.UserRole + 1) == 'family':
            identity = index.data(Qt.ItemDataRole.UserRole + 2)
            self._expanded.add(identity) if expanded else self._expanded.discard(identity)

    def _selection_changed(self, current, _previous):
        self.commit_active_editor()
        if current.data(Qt.ItemDataRole.UserRole + 1) != 'slot':
            self._clear_active()
            self._refresh_actions()
            return
        identity = current.data(Qt.ItemDataRole.UserRole + 2)
        if identity != self._active_slot:
            self._stop_player()
            self._player_identity = None
        self._active_slot = identity
        row = self.model.items[identity]
        self.edit_title.setText(row.get('filename') or row.get('stem') or row.get('trigger_id') or identity)
        self._load_text(row.get('text', ''))
        self._apply_playback(identity)
        self._refresh_actions()
        self.slot_selected.emit(identity)

    def _load_text(self, text):
        # Historical dialogue stays in the authoritative store. The tools view
        # has no editor and never saves an empty widget over existing content.
        self._text_dirty = False

    def commit_active_editor(self):
        return True

    def _clear_active(self):
        self._active_slot = ''
        self.edit_title.setText(tr('选择一个触发槽位'))
        self._load_text('')
        self.clear_playback()

    def clear_playback(self):
        self._stop_player()
        self._player_identity = None
        self._wave_identity = None
        self.wave.set_wave({})
        self.playback_controls.message(tr('选择槽位后载入已处理音轨；不会自动播放。'))
        self._refresh_actions()

    def set_playback(self, identity, descriptor, track=None):
        if identity not in self.model.items:
            return
        value = copy.deepcopy(descriptor or {})
        value['message'] = str(value.get('message', '')).replace(tr('GSV生成音频'), tr('导入音频')).replace(
            tr('检查生成任务'), tr('检查导入和处理状态')).replace(tr('当前生成结果'), tr('当前音频来源')).replace(tr('重新生成'), tr('重新导入'))
        self._descriptors[identity] = value
        if track is not None:
            self._tracks[identity] = copy.deepcopy(track)
        if identity == self._active_slot:
            self._apply_playback(identity)

    def set_track(self, identity, track, wave=None, *, audio_path=None, sha256='', context_token=None):
        if context_token is not None and context_token != self._context_generation:
            return
        descriptor = {'source': 'prepared', 'path': audio_path or track.get('audio_path'),
            'sha256': sha256 or track.get('export_sha256', ''), 'state': track.get('state', 'ready'),
            'message': tr('当前音轨 · 不会自动播放'), 'wave': wave or {}}
        self.set_playback(identity, descriptor, track)

    def _apply_playback(self, identity):
        descriptor = self._descriptors.get(identity, {})
        mode = 'prepared'
        path = descriptor.get('path') or descriptor.get('audio_path')
        if descriptor.get('source') and descriptor['source'] != mode:
            path = None
        track = self._tracks.get(identity) or {}
        signature = (identity, mode, str(path or ''), descriptor.get('sha256'), track.get('base_id'), track.get('edit_revision'))
        data = copy.deepcopy(descriptor.get('wave') or {})
        frames, rate = native_track_timeline(track)
        if frames and rate:
            data.update(frames=frames, sample_rate=rate)
        wave_identity = (signature, data.get('frames'), data.get('sample_rate'),
            tuple(tuple(pair) for pair in data.get('peaks', [])))
        if signature != self._player_identity:
            # 有音轨才需要播放器；空路径只清掉已存在的实例，不为此付后端冷启动。
            player = self.player if path else self._player
            if player is not None:
                player.stop()
                player.set_audio(path, expected_sha256=descriptor.get('sha256', ''), private_copy=bool(descriptor.get('private_copy')))
            self._player_identity = signature
        if wave_identity != self._wave_identity:
            self.wave.set_wave(data if path else {})
            self._wave_identity = wave_identity
        self.playback_controls.message(descriptor.get('message') or (tr('已处理音轨') if path else tr('音轨尚未就绪')))
        self.playback_controls.set_retry_state(descriptor.get('preparation'), enabled=not self._busy)
        self.remedy_button.setVisible(descriptor.get('state') in {'needs_manual', 'confirmation_required'})
        self._refresh_actions()

    def _source_changed(self, _source):
        # The only visible/editor source is the coordinator-verified current
        # track. Legacy source callbacks cannot select a second preview lane.
        source = 'prepared'
        self.clear_playback()
        self.playback_source_changed.emit(source)
        if self._active_slot:
            self.playback_requested.emit(self._active_slot, source, False)

    def clear_selection(self):
        self.wave.clear_selection()

    def _refresh_actions(self):
        if not hasattr(self, 'keep'):
            return
        slot = bool(self._active_slot and self._active_slot in self.model.items)
        descriptor = self._descriptors.get(self._active_slot, {}) if slot else {}
        selected_path = descriptor.get('path') or descriptor.get('audio_path')
        audio = bool(slot and selected_path and descriptor.get('state') == 'ready'
            and self._player is not None
            and str(getattr(self._player, 'audio_path', '') or '') == str(selected_path)
            and descriptor.get('source', 'prepared') == 'prepared'
            and not self._busy)
        selection = bool(self.wave.selection and self.wave.selection[1] > self.wave.selection[0])
        self.keep.setEnabled(audio and selection)
        self.remove.setEnabled(audio and selection)
        self.reselect.setEnabled(selection)
        self.undo.setEnabled(audio)
        self.restore.setEnabled(audio)
        self.import_button.setEnabled(slot and not self._busy)
        self.center.allowed = slot and not self._busy
        family = self.current_family_id()
        count = sum(row.get('family_id') == family for row in self.model.items.values()) if family else 0
        self.fill_button.setEnabled(count > 1 and not self._busy)
        self.rearrange_button.setEnabled(count > 1 and not self._busy)
        self.undo_allocation_button.setEnabled(bool(self.store.get('undo')) and not self._busy)
        self.silence_button.setEnabled(slot and not self._busy)
        # Only show family allocation when this selection has repeat slots.
        # The underlying actions/signals and allocation algorithm stay intact.
        self.fill_button.setVisible(count > 1)
        self.rearrange_button.setVisible(count > 1)
        self.undo_allocation_button.setVisible(bool(self.store.get('undo')))
        self.silence_button.setVisible(slot)
        self.family_tools.setVisible(self.config.get('category') != 'air' and
            (count > 1 or slot or bool(self.store.get('undo'))))
        self.export_button.setEnabled(audio)
        self.export_button.setToolTip(tr('导出当前已确认的音轨。') if audio else tr('当前槽位尚无就绪音轨，请先拖入音频并完成处理。'))
        self.apply_processing.setEnabled(slot and not self._busy)
        self.locate_export.setEnabled(slot)
        self.export_more.setEnabled(bool(self.model.items) and not self._busy)
        self.cancel_button.setEnabled(self._busy)
        self.remedy_button.setEnabled(slot and not self._busy)
        self.playback_controls.retry_button.setEnabled(not self._busy)

    def _edit(self, operation):
        if self._busy or not self._active_slot:
            return
        selection = self.wave.selection
        if operation in ('keep', 'remove') and not selection:
            return
        self.edit_requested.emit(self._active_slot, operation, selection)

    def _import(self, path):
        if self._active_slot and not self._busy:
            self.commit_active_editor()
            self.import_requested.emit(self._active_slot, path)

    def _drop(self, path):
        self._import(path)

    def _allocate(self, mode):
        self.commit_active_editor()
        if not self._busy and self.current_family_id():
            self.allocation_requested.emit(self.current_family_id(), mode)

    def _export(self, scope):
        self.commit_active_editor()
        if self._busy:
            return
        if scope == 'current':
            ids = [self._active_slot] if self._active_slot else []
        elif scope == 'group':
            ids = [identity for identity in self.model.order if self.model.in_category(self.model.items[identity])]
        else:
            ids = list(self.model.order)
        if ids:
            self.export_requested.emit(ids)

    def current_family_id(self):
        index = self.tree.currentIndex()
        node = self.model.node(index)
        return node.identity if node.kind == 'family' else node.data.get('family_id', '') if node.kind == 'slot' else ''

    def current_slot_id(self):
        return self._active_slot

    def select_slot(self, identity):
        if identity not in self.model.items:
            return False
        row = self.model.items[identity]
        if self.config.get('category') != 'air':
            section, category = display_section(row), display_category(row)
            self.sections.setCurrentIndex(max(0, self.sections.findData(section)))
            self._populate_categories()
            self.categories.setCurrentIndex(max(0, self.categories.findData(category)))
        index = self.model.index_for_slot(identity)
        if not index.isValid():
            return False
        parent = index.parent()
        while parent.isValid():
            self.tree.setExpanded(parent, True)
            parent = parent.parent()
        self.tree.setCurrentIndex(index)
        self.tree.scrollTo(index, QAbstractItemView.ScrollHint.EnsureVisible)
        return True

    def set_slot_state(self, identity, state, message=''):
        self.model.update_state(identity, state, message)
        self._summary()

    update_slot_state = set_slot_state

    def set_busy(self, busy):
        self._busy = bool(busy)
        self.retry_load.setEnabled(not self._busy)
        self.language.setEnabled(not self._busy)
        self.distribute_air.setEnabled(not self._busy)
        self._refresh_actions()

    def set_error(self, error):
        self.task_status.setText(localize_message(error or ''))
        theme.apply_style(self.task_status, 'color:#b25529;' if error else '')

    def set_load_error(self, error):
        self.retry_load.show()
        self.set_error(error)

    def set_progress(self, value, text=''):
        if value is None:
            self.progress.setRange(0, 0)
        else:
            self.progress.setRange(0, 100)
            self.progress.setValue(max(0, min(100, round(value))))
        if text:
            self.task_status.setText(text)

    def _toggle_sidebar(self, checked):
        self._sidebar_requested = bool(checked)
        self.sidebar.setVisible(bool(checked))
        self.left.setVisible(not checked or self.width() >= 1000)
        if checked and self.width() < 1000:
            self.splitter.setSizes([0, max(300, self.width() - 370), 330])
        elif not checked:
            self.splitter.setSizes([235, max(300, self.width() - 275), 0])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self.width() < 1000 and event.size().width() < event.oldSize().width():
            # Shrinking starts in the uncluttered view. An explicit subsequent
            # click still gives access to settings at this same small width.
            self._sidebar_requested = False
            self.settings_toggle.blockSignals(True)
            self.settings_toggle.setChecked(False)
            self.settings_toggle.blockSignals(False)
        self.sidebar.setVisible(self._sidebar_requested)
        self.left.setVisible(not self._sidebar_requested or self.width() >= 1000)

    def showEvent(self, event):
        super().showEvent(event)
        if hasattr(self, 'completion_monitor'):
            self._configure_completion()
            self.completion_monitor.refresh()

    def hideEvent(self, event):
        if hasattr(self, 'completion_monitor'):
            self.completion_monitor.stop()
            self._completion_key = None
        super().hideEvent(event)

    def prepare_shutdown(self):
        """Resolve every veto before any child disconnects or becomes closed."""
        if self._closed:
            return True
        if self._shutdown_prepared:
            return True
        if self._closing:
            # A nested event loop may dispatch a second close/switch request.
            return False
        self._closing = True
        self._close_pages_enabled = self.workspace_pages.isEnabled()
        self.workspace_pages.setEnabled(False)
        try:
            if not self.packaging_page.prepare_shutdown():
                return False
            self.commit_active_editor()
            if self.controller is not None and not self.controller.prepare_shutdown():
                return False
            if not self.export_settings_panel.prepare_shutdown():
                return False
            # Earlier preparations stay quiescent while a later one pumps Qt.
            self._shutdown_prepared = True
            return True
        finally:
            if not self._shutdown_prepared:
                self.abort_shutdown()

    def abort_shutdown(self):
        if self._closed:
            return
        self.export_settings_panel.abort_shutdown()
        if self.controller is not None:
            self.controller.abort_shutdown()
        self.packaging_page.abort_shutdown()
        self._closing = self._shutdown_prepared = False
        if self._close_pages_enabled is not None:
            self.workspace_pages.setEnabled(self._close_pages_enabled)
            self._close_pages_enabled = None
        self._refresh_actions()

    def commit_shutdown(self):
        """No waiting or refusal remains after all children prepared."""
        if self._closed:
            return
        if not self._shutdown_prepared:
            raise RuntimeError('Tool workbench close was not prepared')
        self.packaging_page.commit_shutdown()
        if self.controller is not None:
            self.controller.commit_shutdown()
        self.export_settings_panel.commit_shutdown()
        # 播放器是惰性构造的：从未用过就没有实例，不能为了关闭而现造一个。
        if self._player is not None:
            self._player.shutdown()
        self.completion_monitor.stop()
        self._closed = True
        self._closing = False
        self._context_generation += 1

    def shutdown(self):
        if not self.prepare_shutdown():
            return False
        self.commit_shutdown()
        return True

    def closeEvent(self, event):
        if self.shutdown():
            super().closeEvent(event)
        else:
            event.ignore()
