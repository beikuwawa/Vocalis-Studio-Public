"""Shared project/tools proofreading and FMOD view; controllers own all I/O."""
from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import QSignalBlocker, Qt, Signal
from PySide6.QtWidgets import (
    QAbstractItemView, QFileDialog, QFrame, QGridLayout, QHBoxLayout, QHeaderView,
    QLabel, QLineEdit, QMessageBox, QPushButton, QScrollArea, QSizePolicy,
    QTableWidget, QTableWidgetItem, QTextEdit, QVBoxLayout, QWidget,
)

from voicepack_backend.ui_i18n import tr, localize_message
from . import theme
from .controls import ScrollSafeComboBox, WrappingPathLabel


_STATUSES = {
    'ready': '已就绪', 'missing': '缺失', 'misplaced': '路径错位',
    'unreadable': '不可读取', 'invalid': '格式不支持或文件无效',
    'unsupported': '格式不支持或文件无效', 'empty': '空文件',
    'extra': '多余文件', 'conflict': '目标冲突', 'error': '核对错误',
    'unstable': '文件正在变化',
}
_MESSAGES = {
    'aligned': '文件路径、名称及必要格式已对齐；尚未进行音质验收。',
    'wrong_route': '发现同名文件位于错误目录；未计入正确槽位，也未自动移动。',
    'extra_file': '此文件不在当前准确目标映射中；仅提示，未删除。',
    'linked_entry': '目标是链接或重解析点；未跟随读取。',
    'not_regular': '目标不是普通文件。',
    'directory_changed': '文件或目录在核对期间改变，请重新核对。',
    'pcm16_required': '当前音轨与分配入口需要单声道或双声道的 8～192kHz 整数 PCM16 / PCM24 / PCM32 WAV。',
    'missing_file': '准确目标路径缺少成品文件。',
    'empty_file': '准确目标路径中的文件为空。',
}


class PackagingPage(QWidget):
    check_requested = Signal()
    distribution_requested = Signal()
    build_requested = Signal()
    build_cancel_requested = Signal()
    debug_requested = Signal()
    project_file_selected = Signal(str)
    platform_selected = Signal(str)
    open_path_requested = Signal(str)
    asset_sync_requested = Signal()
    external_sources_requested = Signal()

    def __init__(self, parent=None, *, manager=None, controller_factory=None):
        super().__init__(parent)
        self.project, self.config = None, {}
        self._audit, self._distribution, self._fmod, self._busy = {}, {}, {}, {}
        self._closed = False
        self.setObjectName('packagingPage')
        self.setMinimumWidth(0)
        # 浅色基线逐字节不变（vocalis-light 是 IDENTITY 主题，themed_qss 直通），
        # 其余主题按 HEX_ROLES 角色重映射；登记在 theme._bindings 里，换肤自动重放。
        # 字面量一律写满 6 位：三位缩写不被 theme._HEX 匹配，深色下会原样留成纯白底。
        theme.apply_style(self, '''
            QWidget#packagingPage,QWidget#packagingSurface {background:#fcfaf7;color:#43392f;}
            QFrame#packagingCard {background:#ffffff;border:1px solid #e8e1d8;border-radius:12px;}
            QLabel#packagingTitle {font-size:22px;font-weight:600;}
            QLabel#packagingCardTitle {font-size:16px;font-weight:600;}
            QLabel#packagingHint {color:#8c7e70;}
            QLabel#packagingStatus {color:#a75d27;}
            QTableWidget {background:#ffffff;border:1px solid #eee7df;border-radius:6px;gridline-color:#f1eae2;}
            QTableWidget::item:selected {background:#fff0e2;color:#9b5726;}
            QHeaderView::section {background:#faf6f0;border:0;padding:7px;color:#756657;}
        ''')
        self._build()
        if controller_factory is None:
            from .packaging_controller import PackagingController
            controller_factory = PackagingController
        self.controller = controller_factory(self, manager)

    @staticmethod
    def _label(text='', *, hint=False):
        label = QLabel(text)
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setMinimumWidth(0)
        if hint:
            label.setObjectName('packagingHint')
        return label

    def _card(self, title):
        card = QFrame()
        card.setObjectName('packagingCard')
        layout = QVBoxLayout(card)
        layout.setContentsMargins(19, 17, 19, 17)
        layout.setSpacing(12)
        label = self._label(title)
        label.setObjectName('packagingCardTitle')
        layout.addWidget(label)
        return card, layout

    def _build(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        scroll = QScrollArea()
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        holder = QWidget()
        holder.setObjectName('packagingSurface')
        layout = QVBoxLayout(holder)
        layout.setContentsMargins(22, 20, 22, 22)
        layout.setSpacing(16)
        self.title = self._label(tr('校对打包'))
        self.title.setObjectName('packagingTitle')
        layout.addWidget(self.title)
        self.steps = self._label('', hint=True)
        layout.addWidget(self.steps)
        self.columns = QGridLayout()
        self.columns.setHorizontalSpacing(16)
        self.columns.setVerticalSpacing(16)
        self.left = QWidget()
        left = QVBoxLayout(self.left)
        left.setContentsMargins(0, 0, 0, 0)
        left.setSpacing(16)

        audit_card, audit = self._card(tr('成品核对'))
        self.audit_summary = self._label(tr('尚未核对成品'))
        audit.addWidget(self.audit_summary)
        audit.addWidget(self._label(tr('文件对齐核对不代表音质、响度或游戏加载验收。'), hint=True))
        row = QHBoxLayout()
        self.check_button = QPushButton(tr('重新核对'))
        self.check_button.setProperty('uiRole', 'primary')
        self.check_button.clicked.connect(self.check_requested)
        row.addWidget(self.check_button)
        row.addStretch()
        self.section_filter = ScrollSafeComboBox()
        self.section_filter.addItem(tr('全部分类'), '')
        self.section_filter.currentIndexChanged.connect(self._section_changed)
        self.result_filter = ScrollSafeComboBox()
        self.result_filter.addItem(tr('仅看问题'), 'issues')
        self.result_filter.addItem(tr('查看全部'), 'all')
        self.result_filter.currentIndexChanged.connect(self._render_audit)
        row.addWidget(self.result_filter)
        audit.addLayout(row)
        self.category_filter = ScrollSafeComboBox()
        self.category_filter.addItem(tr('全部子分类'), '')
        self.category_filter.currentIndexChanged.connect(self._render_audit)
        self.category_row = QWidget()
        category_row = QHBoxLayout(self.category_row)
        category_row.setContentsMargins(0, 0, 0, 0)
        category_row.addWidget(self.section_filter)
        category_row.addWidget(self.category_filter, 1)
        audit.addWidget(self.category_row)
        self.audit_table = QTableWidget(0, 3)
        self.audit_table.setHorizontalHeaderLabels([tr('状态'), tr('分类'), tr('触发 / 文件名')])
        self.audit_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.audit_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.audit_table.setSelectionMode(QAbstractItemView.SelectionMode.SingleSelection)
        self.audit_table.setWordWrap(True)
        self.audit_table.verticalHeader().hide()
        self.audit_table.horizontalHeader().setSectionResizeMode(0, QHeaderView.ResizeMode.ResizeToContents)
        self.audit_table.horizontalHeader().setSectionResizeMode(1, QHeaderView.ResizeMode.ResizeToContents)
        self.audit_table.horizontalHeader().setSectionResizeMode(2, QHeaderView.ResizeMode.Stretch)
        self.audit_table.setMinimumHeight(245)
        self.audit_table.setMaximumHeight(440)
        self.audit_table.itemSelectionChanged.connect(self._show_problem)
        audit.addWidget(self.audit_table)
        self.problem_details = self._label(tr('选择条目查看期望路径和当前文件。'), hint=True)
        self.problem_details.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        audit.addWidget(self.problem_details)
        self.open_problem = QPushButton(tr('打开所在目录'))
        self.open_problem.setEnabled(False)
        self.open_problem.clicked.connect(self._open_problem)
        audit.addWidget(self.open_problem, 0, Qt.AlignmentFlag.AlignLeft)
        left.addWidget(audit_card)

        self.distribution_card, distribution = self._card(tr('空战成品分配'))
        self.distribution_summary = self._label(tr('仅适用已确认的中文空战规则；先核对，再预览来源、目标和覆盖清单。'), hint=True)
        distribution.addWidget(self.distribution_summary)
        self.distribution_button = QPushButton(tr('预览空战分配'))
        self.distribution_button.setProperty('uiRole', 'primary')
        self.distribution_button.clicked.connect(self.distribution_requested)
        distribution.addWidget(self.distribution_button, 0, Qt.AlignmentFlag.AlignLeft)
        self.external_sources_button = QPushButton(tr('按外部成品采用冲突项'))
        self.external_sources_button.clicked.connect(self.external_sources_requested)
        self.external_sources_button.hide()
        distribution.addWidget(self.external_sources_button, 0, Qt.AlignmentFlag.AlignLeft)
        left.addWidget(self.distribution_card)
        left.addStretch()

        self.fmod_card, fmod = self._card(tr('FMOD 工程'))
        fmod.addWidget(self._label(tr('本机 FMOD 程序（设置 → 常规）'), hint=True))
        self.executable_label = WrappingPathLabel(tr('尚未配置'))
        self.executable_label.setTextFormat(Qt.TextFormat.PlainText)
        self.executable_label.setWordWrap(True)
        self.executable_label.setMinimumWidth(0)
        fmod.addWidget(self.executable_label)
        self.fmod_version = self._label('', hint=True)
        fmod.addWidget(self.fmod_version)
        fmod.addWidget(self._label(tr('当前项目关联的 FMOD 工程'), hint=True))
        self.project_edit = QLineEdit()
        self.project_edit.setReadOnly(True)
        self.project_edit.setMinimumWidth(0)
        self.project_edit.setPlaceholderText(tr('选择实际 .fspro 工程'))
        fmod.addWidget(self.project_edit)
        self.choose_project_button = QPushButton(tr('关联 FMOD 工程'))
        self.choose_project_button.clicked.connect(self._choose_project)
        fmod.addWidget(self.choose_project_button, 0, Qt.AlignmentFlag.AlignLeft)
        fmod.addWidget(self._label(tr('以所选 .fspro 所在目录为工程根目录；关联路径仅用于当前项目。'), hint=True))
        fmod.addWidget(self._label(tr('构建目标平台'), hint=True))
        self.platform_combo = ScrollSafeComboBox()
        self.platform_combo.currentIndexChanged.connect(self._platform_changed)
        fmod.addWidget(self.platform_combo)
        self.output_label = self._label('', hint=True)
        self.output_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        fmod.addWidget(self.output_label)
        self.asset_label = self._label('', hint=True)
        self.asset_label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        fmod.addWidget(self.asset_label)
        self.fmod_message = self._label(tr('关联工程及保存路径不会自动启动或构建。'), hint=True)
        fmod.addWidget(self.fmod_message)
        self.build_hint = self._label('', hint=True)
        fmod.addWidget(self.build_hint)
        self.build_button = QPushButton(tr('构建 .bank'))
        self.build_button.setProperty('uiRole', 'primary')
        self.build_button.clicked.connect(self._build_clicked)
        fmod.addWidget(self.build_button)
        self.debug_button = QPushButton(tr('打开 FMOD 调试'))
        self.debug_button.clicked.connect(self.debug_requested)
        fmod.addWidget(self.debug_button)
        fmod.addWidget(self._label(tr('调试仅打开关联工程；不会同步素材或启动构建。'), hint=True))
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setAcceptRichText(False)
        self.log.setMinimumHeight(125)
        self.log.setMaximumHeight(245)
        fmod.addWidget(self.log)
        self.columns.addWidget(self.left, 0, 0)
        self.columns.addWidget(self.fmod_card, 0, 1, Qt.AlignmentFlag.AlignTop)
        self.columns.setColumnStretch(0, 3)
        self.columns.setColumnStretch(1, 2)
        layout.addLayout(self.columns)

        aimer_card, aimer = self._card(tr('AimerWT 识别信息'))
        aimer.addWidget(self._label(tr('编辑作品资料、封面与试听，检查本地适配包；原音轨与构建流程保持独立。'), hint=True))
        self.author_button = QPushButton(tr('AimerWT 适配'))
        self.author_button.clicked.connect(self._open_author_adaptation)
        aimer.addWidget(self.author_button)
        layout.addWidget(aimer_card)
        self.status = self._label('')
        self.status.setObjectName('packagingStatus')
        layout.addWidget(self.status)
        layout.addStretch()
        scroll.setWidget(holder)
        outer.addWidget(scroll)
        self._refresh_actions()

    def set_context(self, project, config):
        from .author_adaptation_host import author_context_change_allowed
        if not author_context_change_allowed(self, project, config):
            return False
        previous_project, previous_config = self.project, self.config
        self.project, self.config = Path(project).resolve(), copy.deepcopy(config)
        previous_busy = self._busy
        if (previous_project, previous_config) != (self.project, self.config):
            self._busy = {}
        accepted = self.controller.set_context(self.project, self.config)
        if accepted is False:
            self.project, self.config = previous_project, previous_config
            self._busy = previous_busy
        else:
            self._closed = False
        self.title.setText(tr('{name} · 校对打包', name=self.config.get('name', self.project.name if self.project else '')))
        air = self.config.get('category') == 'air'
        self.build_hint.setText(tr('陆战构建会清除所选工程的车组和无线电目录内的旧音频，再复制本项目成品并构建。')
            if self.config.get('category') == 'land' else
            tr('构建会先检查成品与素材映射，备份并替换关联工程中的对应素材，然后构建 .bank；不会改动无关素材。'))
        self.distribution_card.setVisible(air)
        self.category_row.setVisible(not air)
        with QSignalBlocker(self.section_filter):
            self.section_filter.clear()
            self.section_filter.addItem(tr('全部分类'), '')
            if not air:
                self.section_filter.addItem(tr('车组'), 'crew')
                self.section_filter.addItem(tr('无线电'), 'radio')
        self._update_categories()
        self._refresh_actions()
        return accepted is not False

    def _refresh_actions(self):
        busy = any(self._busy.values())
        self.author_button.setEnabled(bool(self.project) and not self._closed
            and not getattr(self.controller, '_closing', False))
        building = bool(self._busy.get('fmod_build'))
        self.check_button.setEnabled(bool(self.project) and not busy)
        applicable = self.config.get('category') == 'air' and self.config.get('language') == 'zh'
        self.distribution_button.setEnabled(applicable and bool(self._audit.get('alignment_ok')) and not busy)
        self.external_sources_button.setEnabled(applicable and not busy)
        valid_fmod = bool(self._fmod.get('executable') and self._fmod.get('project_path')
                          and not self._fmod.get('executable_error') and not self._fmod.get('project_error'))
        self.build_button.setText(tr('取消构建') if building else tr('构建 .bank'))
        self.build_button.setEnabled(building or bool(self._fmod.get('can_build', False)) and not busy)
        self.debug_button.setEnabled(bool(self._fmod.get('can_debug', valid_fmod)) and not busy)
        self.choose_project_button.setEnabled(not busy)
        self.platform_combo.setEnabled(not busy and bool(self._fmod.get('platforms')))
        aligned = self._audit.get('alignment_ok')
        check = tr('已对齐') if aligned else tr('待核对 / 有问题')
        self.steps.setText(tr('成品核对：{status} → 空战分配 → FMOD', status=check)
                           if self.config.get('category') == 'air' else tr('成品核对：{status} → FMOD', status=check))

    def _build_clicked(self):
        if self._busy.get('fmod_build'):
            self.build_cancel_requested.emit()
        elif not any(self._busy.values()) and self._fmod.get('can_build'):
            self.build_requested.emit()

    def set_audit(self, snapshot):
        self._audit = copy.deepcopy(snapshot or {})
        self.audit_summary.setText(tr('文件对齐：已就绪 {ready} / 应有 {total}',
                                     ready=self._audit.get('ready', 0), total=self._audit.get('total', 0)))
        self._update_categories()
        self._render_audit()
        self._refresh_actions()

    def _render_audit(self, *_):
        previous = self._selected_problem() or {}
        previous_key = tuple(previous.get(field, '') for field in ('item_id', 'expected_path', 'current_path'))
        rows = list(self._audit.get('items' if self.result_filter.currentData() == 'all' else 'issues', []) or [])
        if self.result_filter.currentData() == 'all':
            # Extra files and directory-read errors have no expected slot, but
            # remain visible in the all-results view as well as issue view.
            def key(row):
                return tuple(str(row.get(field, '')) for field in ('status', 'expected_path', 'current_path', 'trigger'))
            seen = {key(row) for row in rows}
            for row in self._audit.get('issues', []) or []:
                if key(row) not in seen:
                    rows.append(row)
                    seen.add(key(row))
        section = self.section_filter.currentData()
        if section:
            rows = [row for row in rows if self._section(row) == section]
        category = self.category_filter.currentData()
        if category:
            rows = [row for row in rows if row.get('category') == category]
        self.audit_table.setRowCount(len(rows))
        for index, row in enumerate(rows):
            status = row.get('status', 'error')
            label = tr(_STATUSES[status]) if status in _STATUSES else localize_message(str(status))
            trigger = row.get('filename') or row.get('trigger') or row.get('item_id') or ''
            values = [label, self._category(row), str(trigger)]
            for column, value in enumerate(values):
                cell = QTableWidgetItem(value)
                cell.setToolTip(self._message(row.get('message', '')))
                cell.setData(Qt.ItemDataRole.UserRole, row)
                self.audit_table.setItem(index, column, cell)
        self.audit_table.resizeRowsToContents()
        matching = next((index for index, row in enumerate(rows) if previous and
            tuple(row.get(field, '') for field in ('item_id', 'expected_path', 'current_path')) == previous_key), None)
        if matching is not None:
            self.audit_table.selectRow(matching)
            self._show_problem()
        else:
            self.problem_details.setText(tr('选择条目查看期望路径和当前文件。'))
            self.open_problem.setEnabled(False)

    def _update_categories(self):
        groups = self._audit.get('groups') or []
        section = self.section_filter.currentData()
        category = self.category_filter.currentData()
        with QSignalBlocker(self.section_filter):
            self.section_filter.clear()
            self.section_filter.addItem(tr('全部分类'), '')
            for key, title in (('crew', '车组'), ('radio', '无线电')):
                entries = [entry for entry in groups if entry.get('section') == key]
                total = sum(entry.get('total', 0) for entry in entries)
                ready = sum(entry.get('ready', 0) for entry in entries)
                self.section_filter.addItem(tr('{category} · {ready}/{total}', category=tr(title), ready=ready, total=total), key)
            self.section_filter.setCurrentIndex(max(0, self.section_filter.findData(section)))
        with QSignalBlocker(self.category_filter):
            self.category_filter.clear()
            self.category_filter.addItem(tr('全部子分类'), '')
            for entry in groups:
                key = entry.get('category')
                if key and (not section or entry.get('section') == section):
                    label = self._category_name(key)
                    self.category_filter.addItem(tr('{category} · {ready}/{total}', category=label,
                        ready=entry.get('ready', 0), total=entry.get('total', 0)), key)
            self.category_filter.setCurrentIndex(max(0, self.category_filter.findData(category)))

    def _section_changed(self, *_):
        self._update_categories()
        self._render_audit()

    @staticmethod
    def _message(message):
        message = str(message or '')
        return tr(_MESSAGES[message]) if message in _MESSAGES else localize_message(message)

    @staticmethod
    def _category_name(category):
        if category == 'information':
            return tr('信息') + ' / information'
        if category == 'situation':
            return tr('态势') + ' / situation'
        return str(category)

    @staticmethod
    def _section(row):
        section = str(row.get('section') or '')
        return 'radio' if section in ('radio', 'information', 'situation', 'additional_01') else section

    def _category(self, row):
        section = self._section(row)
        category = str(row.get('category') or '')
        if section in ('crew', 'radio'):
            title = tr('车组') if section == 'crew' else tr('无线电')
            category = self._category_name(category)
            return title + (' / ' + category if category else '')
        return category

    def _selected_problem(self):
        selected = self.audit_table.selectedItems()
        return selected[0].data(Qt.ItemDataRole.UserRole) if selected else None

    def _show_problem(self):
        row = self._selected_problem()
        if not row:
            return
        self.problem_details.setText(tr('触发：{trigger}\n期望路径：{expected}\n当前文件：{current}\n说明：{message}',
            trigger=row.get('trigger') or row.get('filename') or '',
            expected=row.get('expected_path') or tr('不适用'),
            current=row.get('current_path') or tr('无'), message=self._message(row.get('message') or '')))
        self.open_problem.setEnabled(bool(row.get('current_path') or row.get('expected_path')))

    def _open_problem(self):
        row = self._selected_problem() or {}
        path = row.get('current_path') or row.get('expected_path')
        if path:
            self.open_path_requested.emit(str(path))

    def set_distribution(self, result):
        self._distribution = copy.deepcopy(result or {})
        conflicts = any(issue.get('code') in ('registered_export_conflict', 'stale_registered_export')
                        for issue in (self._distribution.get('issues') or []) if isinstance(issue, dict))
        self.external_sources_button.setVisible(bool(conflicts or self._distribution.get('can_accept_external')))
        message = self._distribution.get('message')
        if not message:
            if self.config.get('language') != 'zh':
                message = tr('当前语言没有已确认的空战分配规则；成品核对和 FMOD 操作仍可使用。')
            else:
                counts = self._distribution.get('counts') or self._distribution.get('expected_counts')
                if not counts and self._distribution.get('targets'):
                    counts = {target['name']: target['expected'] for target in self._distribution['targets']}
                message = tr('适用数量：{counts}', counts=' · '.join('%s %s' % item for item in counts.items())) if counts else tr('先核对，再预览来源、目标及覆盖清单；all 和无关文件保留。')
                if self._distribution.get('already_satisfied'):
                    message += '\n' + tr('现有分配结果已满足映射，无需重复复制。')
        self.distribution_summary.setText(localize_message(str(message)))
        self._refresh_actions()

    def set_fmod(self, info):
        self._fmod = copy.deepcopy(info or {})
        self.executable_label.setText(str(self._fmod.get('executable') or tr('尚未配置')))
        self.project_edit.setText(str(self._fmod.get('project_path') or ''))
        self.project_edit.setToolTip(self.project_edit.text())
        self.fmod_version.setText(tr('FMOD 版本：{version}', version=self._fmod.get('version') or tr('尚未确认')))
        with QSignalBlocker(self.platform_combo):
            self.platform_combo.clear()
            self.platform_combo.addItem(tr('工程全部平台'), '')
            for platform in self._fmod.get('platforms', []):
                self.platform_combo.addItem(str(platform), str(platform))
            current = self.platform_combo.findData(self._fmod.get('platform', ''))
            if current >= 0:
                self.platform_combo.setCurrentIndex(current)
        outputs = self._fmod.get('output_paths') or []
        self.output_label.setText(tr('工程配置的输出位置：\n{paths}', paths='\n'.join(map(str, outputs))) if outputs else tr('输出位置由 FMOD 工程配置决定；尚未确认。'))
        mapping = self._fmod.get('asset_mapping') or {}
        assets = []
        if mapping.get('assets_root'):
            assets.append(tr('工程素材根目录：{path}', path=mapping['assets_root']))
        if 'registered_count' in mapping:
            assets.append(tr('工程已登记素材：{count}', count=mapping['registered_count']))
        if 'required_count' in mapping:
            scope = mapping.get('scope')
            if scope == 'air_roles':
                assets.append(tr('当前素材核对范围：空战适用角色成品 {count} 项；all 仅作分配来源。', count=mapping['required_count']))
            elif scope == 'formal_products':
                assets.append(tr('当前素材核对范围：全部正式槽位成品 {count} 项。', count=mapping['required_count']))
            else:
                assets.append(tr('当前素材核对范围：{count} 项；范围尚未确认。', count=mapping['required_count']))
        if mapping.get('message'):
            assets.append(localize_message(str(mapping['message'])))
        self.asset_label.setText('\n'.join(assets))
        messages = list(dict.fromkeys(self._fmod.get(key) for key in
            ('executable_error', 'project_error', 'build_error', 'message') if self._fmod.get(key)))
        if (self._fmod.get('selection') or {}).get('source') == 'global':
            messages.insert(0, tr('当前使用设置中的默认 FMOD 工程；未写入本项目关联。'))
        self.fmod_message.setText('\n'.join(localize_message(str(message)) for message in messages))
        self._refresh_actions()

    def _choose_project(self):
        filename, _ = QFileDialog.getOpenFileName(self, tr('选择 FMOD Studio 工程'), self.project_edit.text(), 'FMOD Studio (*.fspro)')
        if filename:
            self.project_file_selected.emit(filename)

    def _platform_changed(self, _):
        value = self.platform_combo.currentData()
        if value is not None:
            self.platform_selected.emit(value)

    def set_busy(self, operation, busy):
        self._busy[str(operation)] = bool(busy)
        self._refresh_actions()

    def show_status(self, text):
        self.status.setText(localize_message(str(text or '')))

    def append_log(self, text):
        # Logs, filenames and user data are preserved verbatim, never translated.
        cursor = self.log.textCursor()
        cursor.movePosition(cursor.MoveOperation.End)
        cursor.insertText(str(text))
        if text and not str(text).endswith('\n'):
            cursor.insertText('\n')
        self.log.setTextCursor(cursor)

    def confirm_distribution(self, plan):
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr('确认空战成品分配'))
        dialog.setText(tr('确认后按既有规则复制成品；保留 all、原始文件和无关文件，覆盖目标先备份。'))
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        summary, sections = self.distribution_preview_text(plan)
        dialog.setInformativeText(summary)
        dialog.setDetailedText(sections)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        return dialog.exec() == QMessageBox.StandardButton.Yes

    def confirm_land_missing(self, count):
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr('陆战成品缺失'))
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setText(tr('有 {count} 个目标缺少成品，是否用 0.1 秒静音补齐？', count=count))
        dialog.setInformativeText(tr('继续构建会先清除所选工程车组和无线电素材目录内的全部旧音频。'))
        silence = dialog.addButton(tr('静音补齐并构建'), QMessageBox.ButtonRole.AcceptRole)
        leave_empty = dialog.addButton(tr('留空并构建'), QMessageBox.ButtonRole.ActionRole)
        cancel = dialog.addButton(QMessageBox.StandardButton.Cancel)
        cancel.setText(tr('取消'))
        dialog.setDefaultButton(cancel)
        dialog.setEscapeButton(cancel)
        dialog.exec()
        button = dialog.clickedButton()
        if button is silence:
            return 'silence'
        if button is leave_empty:
            return 'empty'
        return 'cancel'

    @staticmethod
    def distribution_preview_text(plan):
        source = str(plan.get('source_root') or plan.get('source') or '')
        summary = [tr('来源：{path}', path=source)]
        details = []
        for target in plan.get('targets', []):
            summary.append(tr('{name} → {path}\n适用 {expected} 项 · 缺失 {missing} · 覆盖 {overwrites} · 保持不变 {unchanged} · 多余 {extras}',
                name=target.get('name', ''), path=target.get('path', ''), expected=target.get('expected', 0),
                missing=len(target.get('missing', [])), overwrites=len(target.get('overwrites', [])),
                unchanged=len(target.get('unchanged', [])), extras=len(target.get('extras', []))))
            target_details = [str(target.get('name', '')) + ' → ' + str(target.get('path', ''))]
            for key, label in (('missing', '缺失文件'), ('overwrites', '覆盖清单'),
                               ('unchanged', '保持不变'), ('extras', '多余文件')):
                lines = []
                for item in target.get(key, []):
                    if isinstance(item, dict):
                        origin = item.get('source') or item.get('source_path')
                        destination = item.get('destination') or item.get('destination_path') or item.get('path') or item.get('expected_path')
                        filename = item.get('filename') or item.get('name') or ''
                        line = ('%s → %s' % (origin, destination)) if origin and destination else str(destination or origin or filename)
                        if item.get('reason'):
                            line += ' · ' + localize_message(str(item['reason']))
                    else:
                        line = str(item)
                    lines.append(line)
                target_details.append(tr(label) + '\n' + ('\n'.join(lines) if lines else tr('无')))
            details.append('\n\n'.join(target_details))
        return '\n\n'.join(summary), '\n\n'.join(details)

    def confirm_asset_sync(self, plan):
        summary, details = self.asset_sync_preview_text(plan)
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr('确认同步 FMOD 素材'))
        dialog.setText(tr('仅复制已经核实的精确素材映射；覆盖前保留备份，不修改未知素材，不自动构建。'))
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setInformativeText(summary)
        dialog.setDetailedText(details)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        return dialog.exec() == QMessageBox.StandardButton.Yes

    def confirm_external_sources(self, plan):
        summary, details = self.external_sources_preview_text(plan)
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr('确认采用外部成品来源'))
        dialog.setText(tr('仅登记这些文件的外部来源证明，保留旧生成与导出历史；不复制文件、不处理声音，也不代表台词或听感验收。'))
        dialog.setTextFormat(Qt.TextFormat.PlainText)
        dialog.setInformativeText(summary)
        dialog.setDetailedText(details)
        dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
        dialog.setDefaultButton(QMessageBox.StandardButton.No)
        return dialog.exec() == QMessageBox.StandardButton.Yes

    @staticmethod
    def external_sources_preview_text(plan):
        receipts = plan.get('receipts') or []
        summary = tr('将采用 {count} 项外部成品；请确认它们是你明确选择的当前成果。', count=len(receipts))
        details = '\n\n'.join('%s\n%s' % (row.get('trigger_id', ''), row.get('path', '')) for row in receipts)
        return summary, details

    @staticmethod
    def asset_sync_preview_text(plan):
        rows = plan.get('items') or plan.get('mappings') or []
        copies = [row for row in rows if row.get('action') != 'same' and not row.get('unchanged')]
        replacements = [row for row in copies if row.get('action') == 'overwrite' or row.get('overwrite')]
        summary = tr('素材根目录：{root}\n将复制 {copies} 项 · 其中覆盖 {overwrites} 项 · 保持不变 {unchanged} 项',
            root=plan.get('assets_root', ''), copies=len(copies), overwrites=len(replacements), unchanged=len(rows)-len(copies))
        lines = []
        for row in rows:
            action = (tr('保持不变') if row.get('action') == 'same' or row.get('unchanged') else
                      tr('覆盖并备份') if row.get('action') == 'overwrite' or row.get('overwrite') else tr('复制'))
            lines.append('%s\n%s → %s' % (action, row.get('source_path', ''), row.get('target_path', '')))
        if plan.get('backup_root'):
            lines.append(tr('备份目录：{path}', path=plan['backup_root']))
        return summary, '\n\n'.join(lines)

    def resizeEvent(self, event):
        super().resizeEvent(event)
        narrow = event.size().width() < 1000
        self.columns.removeWidget(self.fmod_card)
        self.columns.addWidget(self.fmod_card, 1 if narrow else 0, 0 if narrow else 1, Qt.AlignmentFlag.AlignTop)
        self.columns.setColumnStretch(0, 1 if narrow else 3)
        self.columns.setColumnStretch(1, 0 if narrow else 2)

    def showEvent(self, event):
        super().showEvent(event)
        if not self._closed and hasattr(self.controller, 'activate'):
            self.controller.activate()

    def hideEvent(self, event):
        if hasattr(self.controller, 'deactivate'):
            self.controller.deactivate()
        super().hideEvent(event)

    def can_shutdown(self):
        """Check-only mirror of shutdown(): no deactivation, no _closed flip."""
        if hasattr(self.controller, 'refuse_shutdown'):
            return not self.controller.refuse_shutdown()
        return True

    def _open_author_adaptation(self):
        from .author_adaptation_host import open_author_adaptation
        try:
            return open_author_adaptation(self)
        except (OSError, ValueError, RuntimeError, ImportError) as exc:
            self.show_status(tr('作者适配无法打开：{error}', error=localize_message(str(exc))))
            return None

    def prepare_shutdown(self):
        if self._closed:
            return True
        if not self.controller.prepare_shutdown():
            return False
        from .author_adaptation_host import prepare_author_close
        if not prepare_author_close(self):
            self.controller.abort_shutdown()
            return False
        return True

    def abort_shutdown(self):
        if not self._closed:
            self.controller.abort_shutdown()

    def commit_shutdown(self):
        if self._closed:
            return
        self.controller.commit_shutdown()
        self._closed = True

    def shutdown(self):
        if not self.prepare_shutdown():
            return False
        self.commit_shutdown()
        return True
