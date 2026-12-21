"""Project-local training controls and a view of real background tasks."""

from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message, stage_label

from voicepack_backend.project_paths import speaker_path, generated_root, audio_path, owned_generated_path, protected_project_roots, project_layout, trained_export_directory
import json
import copy
import threading
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, QTimer, Qt, Signal
from PySide6.QtGui import QDesktopServices, QTextCursor
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (
    QAbstractSpinBox, QCheckBox, QFileDialog, QFormLayout, QFrame, QHBoxLayout,
    QLabel, QLineEdit, QMessageBox, QProgressBar, QPushButton, QScrollArea,
    QSpinBox, QDoubleSpinBox, QStackedWidget, QTabBar, QTextEdit, QVBoxLayout, QSizePolicy,
    QWidget,
)

from voicepack_ui.training_drafts import (
    DraftError, TrainingDraftStore, VERSIONS, default_profile, inspect_list,
    V5_VERSIONS, V5TrainingDraftStore, default_v5_profile, new_training_profile,
)
from voicepack_ui.project_store import INVALID_NAME_CHARS, RESERVED_NAMES
from voicepack_ui.controls import ScrollSafeComboBox, WrappingPathLabel
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest
from voicepack_ui.gsv_task_manager import get_task_manager
from voicepack_ui.asr_controls import AsrControls, gsv_root
from voicepack_ui.audio_workspace import AudioWorkspace, AudioDraftStore
from voicepack_ui.air_workspace import AudioPageRouter
from voicepack_ui.packaging_page import PackagingPage
from voicepack_ui.device_controls import DeviceControls, TaskDeviceSummaryLabel
from voicepack_ui.reference_cards import ReferenceCardManagerDialog
from voicepack_backend.tool_paths import get_tool_paths, portable_model_paths, resolve_models, resolve_tool_reference
from voicepack_backend.version_policy import SUPPORTED_VERSIONS, require_supported_version, version_unavailable_reason
from voicepack_ui.version_controls import restore_version_choice
from voicepack_backend.training_presets import PRESET_VERSIONS, preset_parameter_definitions


TASK_NAMES = {
    "asr": tr('ASR 自动识别'),
    "dataset_1a": tr('1A 文本／BERT'), "dataset_1b": "1B SSL／WAV",
    "dataset_1c": tr('1C 语义 token'), "dataset_all": tr('一键格式化'),
    "sovits_train": tr('SoVITS 训练'), "gpt_train": tr('GPT 训练'),
    "inference": tr('语音合成'),
}
STATUS_NAMES = {"queued": tr('排队'), "preflighting": tr('预检'), "running": tr('运行中'),
                "cancelling": tr('取消中'), "cancelled": tr('已取消'), "succeeded": tr('成功'),
                "failed": tr('失败'), "interrupted": tr('中断'), "partial": tr('部分完成'), "paused": tr('已暂停')}


class _CheckSignals(QObject):
    checked = Signal(int, str, object)
    completed = Signal(int, object)


class _InputCheck(QRunnable):
    """File checks stay off the GUI thread; no torch or GSV imports."""
    def __init__(self, generation: int, payloads: dict, signals: _CheckSignals, cancelled=None) -> None:
        super().__init__()
        self.generation, self.payloads, self.signals = generation, payloads, signals
        self.cancelled = cancelled or threading.Event()

    def run(self) -> None:
        from voicepack_backend.preflight import inspect_request
        results = {}
        # Training readiness is independent of later formatting/ASR checks.
        kinds = sorted(self.payloads, key=lambda kind: (kind not in ("sovits_train", "gpt_train"),
                                                       kind == "gpt_train"))
        for kind in kinds:
            if self.cancelled.is_set():
                break
            try:
                results[kind] = inspect_request(self.payloads[kind], decode=False)
            except Exception as exc:
                results[kind] = {"ok": False, "errors": [str(exc)]}
            try:
                self.signals.checked.emit(self.generation, kind, results[kind])
            except RuntimeError:
                return
        if not self.cancelled.is_set() and self.payloads:
            first = next(iter(self.payloads.values()))
            try:
                results["_annotation"] = inspect_list(first["inputs"]["list_path"], first["inputs"]["audio_dir"])
            except Exception as exc:
                results["_annotation"] = (False, localize_message(str(exc)))
        try:
            self.signals.completed.emit(self.generation, results)
        except RuntimeError:
            pass  # Its window may have closed while a filesystem read finished.


class _InventorySignals(QObject):
    completed = Signal(object, object, str)
    progress = Signal(int, int)


class _Inventory(QRunnable):
    def __init__(self, payload: dict, signals, cancelled):
        super().__init__()
        self.payload, self.signals, self.cancelled = payload, signals, cancelled

    def run(self):
        def progress(processed, total):
            if self.cancelled.is_set():
                raise ValueError('输入准备已取消；未提交识别任务。')
            try:
                self.signals.progress.emit(processed, total)
            except RuntimeError:
                self.cancelled.set()
                raise ValueError('制作窗口已关闭；输入准备已取消。')
        try:
            from voicepack_backend.annotations import prepare_asr_inventory
            inventory = prepare_asr_inventory(self.payload["inputs"]["audio_dir"], progress=progress)
            progress(len(inventory.get("items", [])), len(inventory.get("items", [])))
            result, error = inventory, ""
        except Exception as exc:
            result, error = None, str(exc)
        try:
            self.signals.completed.emit(self.payload, result, error)
        except RuntimeError:
            pass


STYLE = """
QWidget#trainingWorkspace, QWidget#trainingScrollContent { background: #FAF9F6; }
QFrame#flowCard, QFrame#taskCard, QFrame#subCard { background: white;
    border: 1px solid #EAE5DE; border-radius: 13px; }
QLabel#trainingTitle { color: #2F2B27; font-size: 18px; font-weight: 700; }
QLabel#sectionTitle { color: #33302D; font-size: 17px; font-weight: 700; }
QLabel#subTitle { color: #554B43; font-size: 14px; font-weight: 700; }
QLabel#hint, QLabel#outputHint, QLabel#taskMeta { color: #817970; font-size: 12px; }
QLabel#outputHint { color: #655D54; }
QLabel#statusHint { color: #AE6128; font-size: 12px; }
QFrame#dashedDivider { border: 0; border-top: 1px dashed #D9CFC5; }
QLineEdit, QSpinBox, QDoubleSpinBox { background: white; color: #302B26;
    border: 1px solid #DED8D0; border-radius: 7px; padding: 7px 9px; min-height: 21px; }
QLineEdit:focus, QSpinBox:focus, QDoubleSpinBox:focus {
    border: 1px solid #E77926; }
QAbstractSpinBox::up-button, QAbstractSpinBox::down-button { width: 0; border: 0; }
QPushButton#saveDraft { background: #E77926; color: white; border-color: #E77926;
    font-weight: 700; padding: 9px 17px; }
QPushButton#saveDraft:hover { background: #D86C20; }
QTextEdit#taskLog { background: #FBFAF8; border: 1px solid #EBE5DF;
    border-radius: 8px; color: #817970; padding: 8px; }
"""


class TrainingWorkspace(QWidget):
    """Keeps the tab bars and task panel visible while the workflow scrolls."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("trainingWorkspace")
        chevron = (Path(__file__).parent / "assets" / "chevron_down.svg").as_posix()
        self.setStyleSheet(STYLE.replace("__CHEVRON__", chevron))
        self.project_dir: Path | None = None
        self.config: dict | None = None
        self.draft_store: TrainingDraftStore | None = None
        self.document: dict | None = None
        self._speaker_id: str | None = None
        self._active_version: str | None = None
        self._loading = False
        self.dirty = False
        self._baseline = None
        self._editors = []
        self._reference_managers = []
        self._inventory_cancelled = threading.Event()
        self._inventory_busy = False
        self._closed = False
        self.task_manager = get_task_manager()
        from voicepack_ui.annotation_coordinator import get_annotation_coordinator
        self.annotations = get_annotation_coordinator(manager=self.task_manager)
        self.annotations.annotation_changed.connect(self._annotation_changed)
        self.annotations.candidate_added.connect(self._annotation_candidate)
        self.annotations.apply_error.connect(self._annotation_apply_error)
        self._inventory_signals = _InventorySignals(self)
        self._inventory_signals.completed.connect(self._inventory_done)
        self._inventory_signals.progress.connect(self._inventory_progress)
        self.destroyed.connect(lambda: self._inventory_cancelled.set())
        self._task_id: str | None = None
        self._check_generation = 0
        self._check_results: dict = {}
        self._check_job = None
        self._check_next = None
        self._terminal_checks = set()
        self._last_device_check = None
        self._checks = _CheckSignals(self)
        self._checks.checked.connect(self._check_partial)
        self._checks.completed.connect(self._checks_finished)
        self._check_timer = QTimer(self)
        self._check_timer.setSingleShot(True)
        self._check_timer.setInterval(220)
        self._check_timer.timeout.connect(self._check_inputs)
        self._log_pending: list[str] = []
        self._log_timer = QTimer(self)
        self._log_timer.setInterval(100)
        self._log_timer.timeout.connect(self._flush_logs)
        self._log_timer.start()

        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        self.main_tabs = QTabBar(self)
        self.main_tabs.setObjectName("mainTabs")
        for title in (tr('模型训练'), tr('音频制作'), tr('校对打包')):
            self.main_tabs.addTab(title)
        self.main_tabs.setExpanding(False)
        self.main_tabs.setUsesScrollButtons(True)
        self.main_tabs.setFixedHeight(44)
        outer.addWidget(self.main_tabs)
        self.main_pages = QStackedWidget(self)
        outer.addWidget(self.main_pages, 1)
        self.main_tabs.currentChanged.connect(self._main_tab_changed)

        training_page = QWidget(self.main_pages)
        training_layout = QVBoxLayout(training_page)
        training_layout.setContentsMargins(22, 17, 22, 18)
        training_layout.setSpacing(12)
        title_row = QHBoxLayout()
        self.project_title = QLabel(tr('模型训练'))
        self.project_title.setObjectName("trainingTitle")
        title_row.addWidget(self.project_title)
        title_row.addStretch()
        self.save_status = self._hint("", "hint")
        title_row.addWidget(self.save_status)
        self.save_button = QPushButton(tr('保存草稿'))
        self.save_button.setObjectName("saveDraft")
        self.save_button.clicked.connect(self.save_current)
        title_row.addWidget(self.save_button)
        training_layout.addLayout(title_row)
        self.speaker_tabs = QTabBar(training_page)
        self.speaker_tabs.setObjectName("speakerTabs")
        self.speaker_tabs.setProperty("uiRole", "category")
        self.speaker_tabs.setExpanding(False)
        self.speaker_tabs.setUsesScrollButtons(True)
        self.speaker_tabs.setFixedHeight(39)
        self.speaker_tabs.currentChanged.connect(self._speaker_changed)
        training_layout.addWidget(self.speaker_tabs)
        content_row = QHBoxLayout()
        content_row.setSpacing(17)
        training_layout.addLayout(content_row, 1)
        self.workflow_scroll = QScrollArea(training_page)
        self.workflow_scroll.setWidgetResizable(True)
        self.workflow_scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.workflow_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.workflow_scroll.setMinimumWidth(455)
        content_row.addWidget(self.workflow_scroll, 1)
        self.workflow_content = QWidget()
        self.workflow_content.setObjectName("trainingScrollContent")
        self.workflow_scroll.setWidget(self.workflow_content)
        self.flow = QVBoxLayout(self.workflow_content)
        self.flow.setContentsMargins(0, 0, 5, 14)
        self.flow.setSpacing(14)
        self._build_annotation()
        self._divider()
        self._build_formatting()
        self._divider()
        self._build_training()
        self.flow.addStretch()

        self.task_panel = self._build_task_panel(training_page)
        # Keep the established compact panel, while allowing localized action
        # labels to set the minimum usable width instead of clipping them.
        self.task_panel.setFixedWidth(max(286, self.task_panel.minimumSizeHint().width()))
        content_row.addWidget(self.task_panel)
        self.main_pages.addWidget(training_page)
        self.audio_workspace = AudioPageRouter(self.main_pages, manager=self.task_manager,
                                               ensure_identity=self._ensure_audio_identity)
        self.audio_workspace.speaker_requested.connect(self._audio_speaker_requested)
        self.audio_workspace.task_submitted.connect(self._audio_task_submitted)
        self.main_pages.addWidget(self.audio_workspace)
        self.packaging_page = PackagingPage(self.main_pages, manager=self.task_manager)
        self.main_pages.addWidget(self.packaging_page)
        self.task_manager.record_changed.connect(self._task_changed)
        self.task_manager.task_event.connect(self._task_event)

    def _card(self, title: str, parent: QWidget | None = None, sub: bool = False) -> tuple[QFrame, QVBoxLayout]:
        card = QFrame(parent or self.workflow_content)
        card.setObjectName("subCard" if sub else "flowCard")
        layout = QVBoxLayout(card)
        layout.setContentsMargins(18, 17, 18, 18)
        layout.setSpacing(10)
        heading = QLabel(title)
        heading.setObjectName("subTitle" if sub else "sectionTitle")
        layout.addWidget(heading)
        return card, layout

    def _divider(self) -> None:
        divider = QFrame(self.workflow_content)
        divider.setObjectName("dashedDivider")
        divider.setFixedHeight(1)
        self.flow.addWidget(divider)

    @staticmethod
    def _hint(text: str, name: str = "hint") -> QLabel:
        label = WrappingPathLabel(text) if name == "outputHint" else QLabel(text)
        label.setObjectName(name)
        label.setWordWrap(True)
        # Long project/model paths must not force the scroll content wider than its viewport.
        label.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        return label

    def _path_row(self, layout: QVBoxLayout, label: str, *, directory: bool = False,
                  extension: str = "") -> QLineEdit:
        layout.addWidget(self._hint(label, "outputHint"))
        row = QHBoxLayout()
        edit = QLineEdit()
        edit.setPlaceholderText(tr('尚未选择'))
        edit.setAccessibleName(label)
        edit.textChanged.connect(self._mark_dirty)
        row.addWidget(edit, 1)
        browse = QPushButton(tr('浏览…'))
        browse.setAccessibleName(tr('选择{value0}', value0=(label)))
        browse.clicked.connect(lambda: self._browse(edit, directory, extension))
        row.addWidget(browse)
        layout.addLayout(row)
        return edit

    def _browse(self, edit: QLineEdit, directory: bool, extension: str) -> None:
        initial = edit.text() or str(self.project_dir or Path.home())
        if directory:
            chosen = QFileDialog.getExistingDirectory(self, tr('选择目录'), initial)
        else:
            chosen, _ = QFileDialog.getOpenFileName(
                self, tr('选择文件'), initial,
                tr('GSV 标注 (*.list)') if extension == ".list" else tr('所有文件 (*)'))
        if chosen:
            edit.setText(chosen)

    @staticmethod
    def _disabled_action(text: str, reason: str) -> QPushButton:
        button = QPushButton(text)
        button.setEnabled(False)
        button.setToolTip(localize_message(reason))
        button.setAccessibleDescription(localize_message(reason))
        return button

    def _build_annotation(self) -> None:
        card, body = self._card(tr('01  数据集打标 · 可选'))
        body.addWidget(self._hint(tr('自动识别 → .list → 试听校对；已有合格标注可直接继续格式化。')))
        self.audio_edit = self._path_row(body, tr('音频文件目录'), directory=True)
        self.asr_output = self._hint(tr('标注输出位置：打开项目后自动预设'), "outputHint")
        body.addWidget(self.asr_output)
        self.asr_controls = AsrControls(card)
        self.asr_controls.changed.connect(self._mark_dirty)
        body.addWidget(self.asr_controls)
        self.asr_reason = self._hint(tr('请选择输入并配置本地模型。'), "statusHint")
        body.addWidget(self.asr_reason)
        asr_row = QHBoxLayout()
        self.asr_action = QPushButton(tr('开启语音识别'))
        self.asr_action.setObjectName("saveDraft")
        self.asr_action.setEnabled(False)
        self.asr_action.clicked.connect(self._start_asr)
        asr_row.addWidget(self.asr_action)
        self.cancel_inventory = QPushButton(tr('取消输入准备'))
        self.cancel_inventory.hide()
        self.cancel_inventory.clicked.connect(lambda: self._inventory_cancelled.set())
        asr_row.addWidget(self.cancel_inventory)
        asr_row.addStretch()
        body.addLayout(asr_row)
        self.list_edit = self._path_row(body, tr('.list 标注文件'), extension=".list")
        row = QHBoxLayout()
        self.inspect_button = QPushButton(tr('检查已有标注'))
        self.inspect_button.clicked.connect(self._inspect_annotations)
        row.addWidget(self.inspect_button)
        row.addStretch()
        body.addLayout(row)
        self.annotation_status = self._hint(tr('尚未检查标注。'), "statusHint")
        body.addWidget(self.annotation_status)
        self.annotation_ready = QCheckBox(tr('已有标注，继续格式化'))
        self.annotation_ready.setEnabled(False)
        self.annotation_ready.toggled.connect(self._mark_dirty)
        body.addWidget(self.annotation_ready)
        actions = QHBoxLayout()
        self.annotation_action = QPushButton(tr('开启音频标注／文本校对'))
        self.annotation_action.clicked.connect(self._open_annotation_editor)
        actions.addWidget(self.annotation_action)
        self.accept_annotation = QPushButton(tr('采用待确认结果…'))
        self.accept_annotation.clicked.connect(self._accept_annotation_result)
        self.accept_annotation.hide()
        actions.addWidget(self.accept_annotation)
        actions.addStretch()
        body.addLayout(actions)
        self.review_candidate = QPushButton(tr('校对待确认ASR结果'))
        self.review_candidate.clicked.connect(lambda: self._open_annotation_editor(candidate=True))
        self.review_candidate.hide()
        body.addWidget(self.review_candidate, 0, Qt.AlignmentFlag.AlignLeft)
        self.flow.addWidget(card)

    def _build_formatting(self) -> None:
        card, body = self._card(tr('02  数据集格式化'))
        self.format_card = card
        body.addWidget(self._hint(tr('1A → 1B → 1C。执行前由后台核验输入、模型与产物；ASR 不是前置步骤。')))
        form = QFormLayout()
        self.experiment_edit = QLineEdit()
        self.experiment_edit.textChanged.connect(self._mark_dirty)
        form.addRow(tr('实验名称'), self.experiment_edit)
        self.speaker_value = QLabel("—")
        form.addRow(tr('当前说话人'), self.speaker_value)
        self.version_combo = ScrollSafeComboBox()
        self.version_combo.addItems(VERSIONS + V5_VERSIONS)
        self.version_combo.currentTextChanged.connect(self._version_changed)
        form.addRow(tr('训练版本'), self.version_combo)
        body.addLayout(form)
        self.device_controls = DeviceControls(self, manager=self.task_manager,
            ensure_identity=self._ensure_audio_identity, task_kind="training")
        self.device_controls.selection_changed.connect(self._device_changed)
        self.device_controls.inventory_changed.connect(self._device_changed)
        body.addWidget(self.device_controls)
        self.format_inputs = self._hint(tr('标注与音频路径：未选择'), "outputHint")
        body.addWidget(self.format_inputs)
        self.pretrained_g = self._path_row(body, tr('SoVITS G 底模路径'))
        self.pretrained_d = self._path_row(body, tr('SoVITS D 底模路径'))
        self.pretrained_d_label = body.itemAt(body.count() - 2).widget()
        self.pretrained_d_row = body.itemAt(body.count() - 1).layout()
        self.pretrained_gpt = self._path_row(body, tr('GPT 底模路径'))
        self.pretrained_status = self._hint("", "outputHint")
        body.addWidget(self.pretrained_status)
        self.advanced_toggle = QPushButton(tr('高级路径与设备（展开）'))
        self.advanced_toggle.setCheckable(True)
        self.advanced_toggle.toggled.connect(self._toggle_advanced)
        body.addWidget(self.advanced_toggle)
        self.advanced = QWidget(card)
        advanced_layout = QVBoxLayout(self.advanced)
        advanced_layout.setContentsMargins(0, 0, 0, 0)
        self.bert_edit = self._path_row(advanced_layout, tr('1A BERT 模型目录'), directory=True)
        self.ssl_edit = self._path_row(advanced_layout, tr('1B SSL 模型目录'), directory=True)
        advanced_layout.addWidget(self._hint(tr('旧GPU字段仅用于迁移核对；任务使用上方公共设备选择。重任务串行执行。')))
        gpu_form = QFormLayout()
        self.gpu_edits: dict[str, QLineEdit] = {}
        for key, label in (("gpu_1a", "1A GPU"), ("gpu_1b", "1B GPU"),
                           ("gpu_1c", "1C GPU"), ("gpu_sovits", "SoVITS GPU"),
                           ("gpu_gpt", "GPT GPU")):
            edit = QLineEdit()
            edit.setPlaceholderText(tr('旧保存值（只读）'))
            edit.setReadOnly(True)
            edit.setToolTip(tr('原字段保留；请在上方计算设备选择当前任务设备。'))
            gpu_form.addRow(label, edit)
            self.gpu_edits[key] = edit
        advanced_layout.addLayout(gpu_form)
        self.advanced.hide()
        body.addWidget(self.advanced)
        self.output_root = self._hint(tr('计划产物目录：—'), "outputHint")
        body.addWidget(self.output_root)
        self.dataset_combo = ScrollSafeComboBox()
        self.dataset_combo.setAccessibleName(tr('本次使用的数据集产物'))
        self.dataset_combo.currentIndexChanged.connect(self._schedule_check)
        body.addWidget(self._hint(tr('数据集产物（训练与 1C 引用同一份已验证结果）'), "outputHint"))
        body.addWidget(self.dataset_combo)
        self.format_all_action = self._disabled_action(tr('一键格式化'), tr('等待输入预检。'))
        self.format_all_action.clicked.connect(lambda: self._submit_task("dataset_all"))
        body.addWidget(self.format_all_action, 0, Qt.AlignmentFlag.AlignLeft)
        self.format_actions = []
        for index, (title, explanation) in enumerate((
            (tr('1A 文本／BERT 特征'), tr('读取 .list 与音频路径，输出 2-name2text.txt、3-bert。')),
            (tr('1B SSL／WAV 特征'), tr('输出 4-cnhubert、5-wav32k；Pro 另有 7-sv_cn。')),
            (tr('1C 语义 token'), tr('读取前两阶段产物，输出 6-name2semantic.tsv。')),
        )):
            sub, inner = self._card(title, card, sub=True)
            hint = self._hint(explanation, "outputHint")
            inner.addWidget(hint)
            button = self._disabled_action(tr('执行'), tr('等待输入预检。'))
            button.clicked.connect(lambda _checked=False, stage=index + 1: self._submit_task(
                ("dataset_1a", "dataset_1b", "dataset_1c")[stage - 1]))
            inner.addWidget(button, 0, Qt.AlignmentFlag.AlignLeft)
            body.addWidget(sub)
            self.format_actions.append(button)
        self.pro_output_hint = self._hint("", "outputHint")
        body.addWidget(self.pro_output_hint)
        self.flow.addWidget(card)

    def _toggle_advanced(self, expanded: bool) -> None:
        self.advanced.setVisible(expanded)
        self.advanced_toggle.setText(tr('高级路径与设备（收起）') if expanded else tr('高级路径与设备（展开）'))

    @staticmethod
    def _spin(minimum: int, maximum: int, *, automatic: bool = False) -> QSpinBox:
        spin = QSpinBox()
        spin.setRange(0 if automatic else minimum, maximum)
        spin.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        if automatic:
            spin.setSpecialValueText(tr('自动'))
        return spin

    def _build_training(self) -> None:
        card, body = self._card(tr('03  模型训练'))
        self.train_card = card
        body.addWidget(self._hint(tr('使用选定数据集启动真实训练。最后一轮始终保存检查点并导出推理权重。')))
        self.training_readiness = self._hint(tr('等待当前输入检查。'), "statusHint")
        body.addWidget(self.training_readiness)
        self.batch_hint = self._hint("", "outputHint")
        body.addWidget(self.batch_hint)
        sovits, s = self._card(tr('SoVITS 训练'), card, sub=True)
        sf = QFormLayout()
        self.sovits_batch = self._spin(1, 999, automatic=True)
        self.sovits_epochs = self._spin(1, 25)
        self.sovits_save = self._spin(1, 25)
        self.sovits_lr = QDoubleSpinBox()
        self.sovits_lr.setRange(0.2, 0.6)
        self.sovits_lr.setSingleStep(0.05)
        self.sovits_lr.setButtonSymbols(QAbstractSpinBox.ButtonSymbols.NoButtons)
        self.sovits_lora = ScrollSafeComboBox()
        self.sovits_lora.addItems(("16", "32", "64", "128"))
        sf.addRow(tr('每卡批大小'), self.sovits_batch)
        sf.addRow(tr('总轮数'), self.sovits_epochs)
        sf.addRow(tr('保存间隔（轮）'), self.sovits_save)
        self.lr_label = QLabel(tr('文本学习率权重'))
        self.lora_label = QLabel(tr('LoRA 秩'))
        sf.addRow(self.lr_label, self.sovits_lr)
        sf.addRow(self.lora_label, self.sovits_lora)
        s.addLayout(sf)
        self.sovits_latest = QCheckBox(tr('本次运行只保留最新检查点'))
        self.sovits_weights = QCheckBox(tr('按保存间隔导出小模型'))
        s.addWidget(self.sovits_latest)
        s.addWidget(self.sovits_weights)
        self.sovits_action = self._disabled_action(tr('开始 SoVITS 训练'), tr('等待数据集与模型预检。'))
        self.sovits_action.clicked.connect(lambda: self._submit_task("sovits_train"))
        s.addWidget(self.sovits_action, 0, Qt.AlignmentFlag.AlignLeft)
        body.addWidget(sovits)
        gpt, g = self._card(tr('GPT 训练'), card, sub=True)
        gf = QFormLayout()
        self.gpt_batch = self._spin(1, 40, automatic=True)
        self.gpt_epochs = self._spin(2, 50)
        self.gpt_save = self._spin(1, 50)
        self.gpt_precision = ScrollSafeComboBox()
        for label, value in ((tr('FP16（混合精度）'), "16-mixed"), (tr('BF16（混合精度）'), "bf16-mixed"),
                             ("FP32", "32"), ("FP32（32-true）", "32-true")):
            self.gpt_precision.addItem(label, value)
        self.gpt_precision.setToolTip(
            tr('仅影响新提交的GPT训练任务；后台验证所选GPU是否支持。CPU实际使用FP32。\nFP16可能因梯度溢出跳过更新；可明确选择BF16或FP32后点击“开始GPT训练”。\n历史任务“重试”仍使用原参数快照，不会悄悄改精度。'))
        gf.addRow(tr('每卡批大小'), self.gpt_batch)
        gf.addRow(tr('训练精度'), self.gpt_precision)
        gf.addRow(tr('总轮数'), self.gpt_epochs)
        gf.addRow(tr('保存间隔（轮）'), self.gpt_save)
        g.addLayout(gf)
        self.gpt_precision_hint = self._hint("", "outputHint")
        g.addWidget(self.gpt_precision_hint)
        self.gpt_latest = QCheckBox(tr('本次运行只保留最新检查点'))
        self.gpt_weights = QCheckBox(tr('按保存间隔导出小模型'))
        self.gpt_dpo = QCheckBox(tr('DPO（实验性）'))
        for control in (self.gpt_latest, self.gpt_weights, self.gpt_dpo):
            g.addWidget(control)
        self.gpt_action = self._disabled_action(tr('开始 GPT 训练'), tr('等待数据集与模型预检。'))
        self.gpt_action.clicked.connect(lambda: self._submit_task("gpt_train"))
        g.addWidget(self.gpt_action, 0, Qt.AlignmentFlag.AlignLeft)
        body.addWidget(gpt)
        self.flow.addWidget(card)
        optional = QHBoxLayout()
        self.reference_card_hint = self._hint(tr('可选：保存自己的参考音频和对应文本；也可稍后在音频制作中配置。'))
        optional.addWidget(self.reference_card_hint, 1)
        self.reference_cards_action = QPushButton(tr('配置参考音频卡片'))
        self.reference_cards_action.setEnabled(False)
        self.reference_cards_action.clicked.connect(self._manage_reference_cards)
        optional.addWidget(self.reference_cards_action)
        self.flow.addLayout(optional)
        for control in (
            self.sovits_batch, self.sovits_epochs, self.sovits_save, self.sovits_lr,
            self.gpt_batch, self.gpt_epochs, self.gpt_save,
        ):
            control.valueChanged.connect(self._mark_dirty)
        self.sovits_lora.currentTextChanged.connect(self._mark_dirty)
        self.gpt_precision.currentIndexChanged.connect(self._mark_dirty)
        self.gpt_precision.currentIndexChanged.connect(self._update_gpt_precision_hint)
        for control in (self.sovits_latest, self.sovits_weights,
                        self.gpt_latest, self.gpt_weights, self.gpt_dpo):
            control.toggled.connect(self._mark_dirty)

    def _build_task_panel(self, parent: QWidget) -> QFrame:
        panel, layout = self._card(tr('任务状态与日志'), parent)
        panel.setObjectName("taskCard")
        layout.setContentsMargins(12, 12, 12, 12)
        layout.setSpacing(6)
        self.task_status = self._hint(tr('尚无任务'), "statusHint")
        layout.addWidget(self.task_status)
        self.task_selector = ScrollSafeComboBox()
        self.task_selector.setPlaceholderText(tr('尚无任务记录'))
        self.task_selector.setAccessibleName(tr('当前说话人的任务记录'))
        self.task_selector.currentIndexChanged.connect(self._select_task)
        layout.addWidget(self.task_selector)
        self.task_name = self._hint(tr('任务名称：—'), "taskMeta")
        self.task_stage = self._hint(tr('阶段：—'), "taskMeta")
        layout.addWidget(self.task_name)
        layout.addWidget(self.task_stage)
        self.task_device_summary = TaskDeviceSummaryLabel(panel, compact=True)
        layout.addWidget(self.task_device_summary)
        self.task_counts = self._hint("", "taskMeta")
        self.task_counts.hide()
        layout.addWidget(self.task_counts)
        self.task_file = self._hint("", "taskMeta")
        self.task_file.hide()
        layout.addWidget(self.task_file)
        self.task_progress = QProgressBar(panel)
        self.task_progress.hide()
        layout.addWidget(self.task_progress)
        layout.addWidget(self._hint(tr('日志'), "outputHint"))
        self.task_log = QTextEdit(panel)
        self.task_log.setObjectName("taskLog")
        self.task_log.setReadOnly(True)
        self.task_log.setMinimumHeight(40)
        self.task_log.document().setMaximumBlockCount(1000)
        self.task_log.setPlaceholderText(tr('尚无日志'))
        layout.addWidget(self.task_log, 1)
        self.task_error = self._hint("", "statusHint")
        self.task_error.setMaximumHeight(58)
        layout.addWidget(self.task_error)
        self.cancel_action = self._disabled_action(tr('取消任务'), tr('当前没有任务。'))
        self.cancel_action.clicked.connect(self._cancel_task)
        primary_actions = QHBoxLayout()
        primary_actions.addWidget(self.cancel_action)
        self.open_output_action = self._disabled_action(tr('任务文件夹'), tr('当前没有任务。'))
        self.open_output_action.clicked.connect(self._open_task_folder)
        primary_actions.addWidget(self.open_output_action)
        layout.addLayout(primary_actions)
        task_buttons = QHBoxLayout()
        self.retry_action = self._disabled_action(tr('重试'), tr('先选择失败、取消或中断的任务。'))
        self.retry_action.clicked.connect(lambda: self._restart_task(False))
        self.resume_action = self._disabled_action(tr('续训'), tr('需要可恢复且兼容的检查点。'))
        self.resume_action.clicked.connect(lambda: self._restart_task(True))
        task_buttons.addWidget(self.retry_action)
        task_buttons.addWidget(self.resume_action)
        layout.addLayout(task_buttons)
        self.result_hint = self._hint("", "outputHint")
        self.result_hint.linkActivated.connect(self._show_task_outputs)
        layout.addWidget(self.result_hint)
        return panel

    def set_project(self, project_dir: Path, config: dict) -> None:
        if hasattr(self, 'packaging_page') and not self.packaging_page.shutdown():
            raise DraftError(tr('校对打包任务尚未结束，未切换项目。'))
        if not self._close_reference_managers():
            raise DraftError('参考卡片编辑尚未关闭，未切换项目。')
        self._closed = False
        store = TrainingDraftStore(project_dir, config)
        document = store.load()  # Load before changing the currently displayed project.
        v5_store = V5TrainingDraftStore(project_dir, config, document["project_id"])
        v5_document = v5_store.load()
        AudioDraftStore(project_dir, document["project_id"], config["speakers"][0]["id"]).load()
        self._loading = True
        try:
            self.project_dir, self.config = Path(project_dir), config
            self.draft_store, self.document = store, document
            self.v5_store, self.v5_document = v5_store, v5_document
            self._v5_baseline = copy.deepcopy(v5_document)
            self._baseline = copy.deepcopy(document)
            self._speaker_id = None
            self._active_version = None
            self.project_title.setText(tr('{value0} · 模型训练', value0=(config['name'])))
            while self.speaker_tabs.count():
                self.speaker_tabs.removeTab(0)
            for speaker in config["speakers"]:
                self.speaker_tabs.addTab(speaker["name"])
            self.speaker_tabs.setCurrentIndex(0)
            self._speaker_id = config["speakers"][0]["id"]
            self._load_speaker()
            self.main_tabs.setCurrentIndex(0)
            self.workflow_scroll.verticalScrollBar().setValue(0)
            self.dirty = False
            self.save_status.setText("")
        finally:
            self._loading = False
        self._update_batch_hint()
        self._refresh_datasets()
        self._refresh_tasks()
        self._schedule_check()

    def _main_tab_changed(self, index):
        if index == 2 and self.project_dir:
            if not self.audio_workspace.save_current():
                self.main_tabs.setCurrentIndex(1)
                return
            config = dict(self.config)
            if config.get('category') == 'air' and self.audio_workspace.air is not None:
                config['language'] = self.audio_workspace.air._active_language
            if not self.packaging_page.set_context(self.project_dir, config):
                self.main_tabs.setCurrentIndex(1)
                return
        self.main_pages.setCurrentIndex(index)

    def _speaker_data(self) -> dict:
        return self.document["speakers"][self._speaker_id]

    def _profile(self, version: str) -> dict:
        if version in V5_VERSIONS:
            profiles = self.v5_document["speakers"][self._speaker_id]["profiles"]
            if version not in profiles:
                profiles[version] = new_training_profile(version)
            saved = profiles[version]
            return {**default_v5_profile(version), **saved}
        profiles = self._speaker_data()["profiles"]
        if version not in profiles:
            profiles[version] = new_training_profile(version)
        saved = profiles[version]
        return {**default_profile(version), **saved}

    def _load_speaker(self) -> None:
        self.reference_cards_action.setEnabled(self.project_dir is not None and self._speaker_id is not None)
        saved = self._speaker_data()
        self._loading = True
        try:
            self.audio_edit.setText(saved["audio_dir"])
            self.list_edit.setText(saved["list_path"])
            from voicepack_ui.training_drafts import default_asr
            self.asr_controls.load(saved.get("asr") or default_asr(self.config["language"]))
            self.experiment_edit.setText(saved["experiment_name"])
            self.annotation_ready.setChecked(bool(saved["annotation_ready"]))
            self.annotation_ready.setEnabled(False)
            self.annotation_status.setText(tr('检查输入中…') if saved["list_path"] else tr('尚未检查标注。'))
            version = self.v5_document["speakers"][self._speaker_id].get("selected_version") or saved["selected_version"]
            restore_version_choice(self.version_combo, version)
            self._active_version = version
            self.speaker_value.setText(next(s["name"] for s in self.config["speakers"] if s["id"] == self._speaker_id))
            self._load_profile(version)
            self._update_paths()
            self._update_annotation_controls()
            self.audio_workspace.set_context(self.project_dir, self.config, self.document["project_id"],
                self._speaker_id, preferred_version=version)
        finally:
            self._loading = False

    def _load_profile(self, version: str) -> None:
        profile = self._profile(version)
        self._loading = True
        try:
            lora = version == "v4" or version in V5_VERSIONS
            if version in PRESET_VERSIONS:
                definitions = preset_parameter_definitions(version)
                for control, field in (
                    (self.sovits_batch, "batch_sovits"), (self.sovits_epochs, "sovits_epochs"),
                    (self.sovits_save, "sovits_save_every"), (self.gpt_batch, "batch_gpt"),
                    (self.gpt_epochs, "gpt_epochs"), (self.gpt_save, "gpt_save_every"),
                ):
                    definition = definitions[field]
                    control.setRange(0 if definition["automatic"] else definition["minimum"],
                                     definition["maximum"])
            else:
                self.sovits_epochs.setMaximum(16 if lora else 25)
                self.sovits_save.setMaximum(10 if lora else 25)
            for control, field in (
                (self.pretrained_g, "pretrained_g"), (self.pretrained_d, "pretrained_d"),
                (self.pretrained_gpt, "pretrained_gpt"), (self.bert_edit, "bert_path"),
                (self.ssl_edit, "ssl_path"),
            ):
                control.setText(profile[field])
            for key, edit in self.gpu_edits.items():
                edit.setText(profile[key])
            for control, field in (
                (self.sovits_batch, "batch_sovits"), (self.sovits_epochs, "sovits_epochs"),
                (self.sovits_save, "sovits_save_every"), (self.gpt_batch, "batch_gpt"),
                (self.gpt_epochs, "gpt_epochs"), (self.gpt_save, "gpt_save_every"),
            ):
                value = profile[field]
                control.setValue(0 if value is None else value)
            self.sovits_lr.setValue(profile["text_low_lr_rate"])
            self.sovits_lora.setCurrentText(str(profile["lora_rank"]))
            legacy_precision = "16-mixed" if profile.get("is_half", True) else "32"
            self.gpt_precision.setCurrentIndex(self.gpt_precision.findData(profile.get("gpt_precision", legacy_precision)))
            for control, field in (
                (self.sovits_latest, "sovits_save_latest"),
                (self.sovits_weights, "sovits_save_weights"),
                (self.gpt_latest, "gpt_save_latest"),
                (self.gpt_weights, "gpt_save_weights"), (self.gpt_dpo, "gpt_dpo"),
            ):
                control.setChecked(bool(profile[field]))
            self.lr_label.setVisible(not lora)
            self.sovits_lr.setVisible(not lora)
            self.lora_label.setVisible(lora)
            self.sovits_lora.setVisible(lora)
            self.pretrained_d_label.setVisible(not lora)
            for index in range(self.pretrained_d_row.count()):
                widget = self.pretrained_d_row.itemAt(index).widget()
                if widget:
                    widget.setVisible(not lora)
            self.pro_output_hint.setText(version_unavailable_reason(version) or
                (tr('v2ProPlus 的 1B 还生成 7-sv_cn。') if version == "v2ProPlus" else ""))
            self.device_controls.set_context(self.project_dir, self.document["project_id"], self._speaker_id, version)
            self._update_gpt_precision_hint()
            self._update_paths()
        finally:
            self._loading = False

        self._update_batch_hint()

    def _collect_profile(self, version: str) -> None:
        if not version:
            return
        profile = self._profile(version)
        for control, field in (
            (self.pretrained_g, "pretrained_g"), (self.pretrained_d, "pretrained_d"),
            (self.pretrained_gpt, "pretrained_gpt"), (self.bert_edit, "bert_path"),
            (self.ssl_edit, "ssl_path"),
        ):
            profile[field] = control.text().strip()
        # Legacy GPU fields stay exactly as saved; the public device preference
        # is the task's selection and this form only displays migration evidence.
        for control, field in (
            (self.sovits_batch, "batch_sovits"), (self.gpt_batch, "batch_gpt"),
        ):
            profile[field] = control.value() or None
        for control, field in (
            (self.sovits_epochs, "sovits_epochs"), (self.sovits_save, "sovits_save_every"),
            (self.gpt_epochs, "gpt_epochs"), (self.gpt_save, "gpt_save_every"),
        ):
            profile[field] = control.value()
        profile["text_low_lr_rate"] = self.sovits_lr.value()
        profile["lora_rank"] = int(self.sovits_lora.currentText())
        profile["gpt_precision"] = self.gpt_precision.currentData()
        for control, field in (
            (self.sovits_latest, "sovits_save_latest"),
            (self.sovits_weights, "sovits_save_weights"),
            (self.gpt_latest, "gpt_save_latest"),
            (self.gpt_weights, "gpt_save_weights"), (self.gpt_dpo, "gpt_dpo"),
        ):
            profile[field] = control.isChecked()
        target = (self.v5_document["speakers"][self._speaker_id] if version in V5_VERSIONS else self._speaker_data())
        target["profiles"][version] = portable_model_paths(profile)

    def _device_changed(self):
        if hasattr(self, "gpt_precision_hint"):
            self._update_gpt_precision_hint()
        self._update_batch_hint()
        if not self._loading and self.document is not None:
            # A repeated inventory notification/free-memory update changes the
            # device gate, not the dataset's filesystem prerequisites.
            context = (str(self.project_dir), self._speaker_id, self._active_version,
                       self.device_controls.request_values(), self.device_controls.effective_cpu())
            if context != self._last_device_check:
                self._last_device_check = copy.deepcopy(context)
                self._schedule_check()
            self._apply_gates()

    def _collect_current(self) -> None:
        if self._speaker_id is None:
            return
        saved = self._speaker_data()
        saved["audio_dir"] = self.audio_edit.text().strip()
        saved["list_path"] = self.list_edit.text().strip()
        saved["experiment_name"] = self.experiment_edit.text().strip()
        saved["annotation_ready"] = self.annotation_ready.isChecked()
        saved["asr"] = self.asr_controls.settings()
        version = self.version_combo.currentText()
        if version in V5_VERSIONS:
            self.v5_document["speakers"][self._speaker_id]["selected_version"] = version
        else:
            saved["selected_version"] = version
            self.v5_document["speakers"][self._speaker_id]["selected_version"] = ""
        self._collect_profile(self._active_version)

    def _mark_dirty(self, *_args) -> None:
        if not self._loading and self.document is not None:
            self.dirty = True
            self.save_status.setText(tr('未保存'))
            if self.sender() in (self.audio_edit, self.list_edit):
                self.annotation_ready.setChecked(False)
                self.annotation_ready.setEnabled(False)
                self.annotation_status.setText(tr('路径已更改，请重新检查已有标注。'))
                self.annotations.set_editing(self.project_dir, self._speaker_id, True, owner=self)
                if self.sender() is self.list_edit:
                    self.dataset_combo.setCurrentIndex(0)
            if hasattr(self, "format_inputs"):
                self._update_paths()
            self._schedule_check()

    def _update_paths(self) -> None:
        if self.project_dir is None or self._speaker_id is None:
            return
        self.format_inputs.setText(tr('标注：{value0}   ·   音频：{value1}', value0=(self.list_edit.text() or tr('未选择')), value1=(self.audio_edit.text() or tr('未选择'))))
        speaker = next(s for s in self.config["speakers"] if s["id"] == self._speaker_id)
        version = self.version_combo.currentText()
        root = self.project_dir / speaker["dataset_path"] / "gsv" / version
        shown_root = Path(speaker["dataset_path"]) / "gsv" / version
        self.output_root.setText(tr('数据集位置：项目/{value0}/<数据集 ID>\n1A：2-name2text.txt、3-bert  ·  1B：4-cnhubert、5-wav32k  ·  1C：6-name2semantic.tsv\n训练检查点与推理权重：项目/{value1}/{value2}/<任务 ID>', value0=(shown_root), value1=(speaker['models_path']), value2=(version)))
        self.output_root.setToolTip(str(root))
        root = get_tool_paths().gsv_root
        if not root.is_dir():
            self.pretrained_status.setText(tr('应用内 GSV 工具目录缺失：{value0}', value0=(str(root))))
        else:
            model_paths = [self.pretrained_g.text(), self.pretrained_gpt.text(), self.bert_edit.text(), self.ssl_edit.text()]
            if self.version_combo.currentText() not in ("v4",) + V5_VERSIONS:
                model_paths.append(self.pretrained_d.text())
            try:
                missing = [value for value in model_paths if not value or not Path(resolve_tool_reference(value)).exists()]
            except ValueError as exc:
                self.pretrained_status.setText(localize_message(str(exc)))
                return
            self.pretrained_status.setText(tr('底模路径存在性：所示文件／目录均可找到；未加载模型。') if not missing else
                                            tr('底模路径存在性：{value0} 项未找到；未加载模型。', value0=(len(missing))))

    def _version_changed(self, version: str) -> None:
        if self._loading or not self._speaker_id or not self._active_version or version == self._active_version:
            return
        self._collect_profile(self._active_version)
        require_supported_version(version)
        self._active_version = version
        restore_version_choice(self.version_combo, version)
        if version in V5_VERSIONS:
            self.v5_document["speakers"][self._speaker_id]["selected_version"] = version
        else:
            self._speaker_data()["selected_version"] = version
            self.v5_document["speakers"][self._speaker_id]["selected_version"] = ""
        self._load_profile(version)
        self.dirty = True
        self.save_status.setText(tr('未保存'))
        self._refresh_datasets()
        self._schedule_check()

    def _speaker_changed(self, index: int) -> None:
        if self._loading or self.config is None or index < 0:
            return
        target = self.config["speakers"][index]["id"]
        if target == self._speaker_id:
            return
        previous = self._speaker_id
        if not self._close_reference_managers():
            self.speaker_tabs.blockSignals(True)
            self.speaker_tabs.setCurrentIndex(next(i for i, speaker in enumerate(self.config["speakers"])
                if speaker["id"] == previous))
            self.speaker_tabs.blockSignals(False)
            return
        if previous is not None and not self.save_current():
            self._loading = True
            try:
                old_index = next(i for i, speaker in enumerate(self.config["speakers"]) if speaker["id"] == previous)
                self.speaker_tabs.setCurrentIndex(old_index)
            finally:
                self._loading = False
            return
        try:
            AudioDraftStore(self.project_dir, self.document["project_id"], target).load()
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('音频草稿无法打开'), localize_message(str(exc)))
            self._loading = True
            try:
                old_index = next(i for i, speaker in enumerate(self.config["speakers"]) if speaker["id"] == previous)
                self.speaker_tabs.setCurrentIndex(old_index)
            finally:
                self._loading = False
            return
        self._speaker_id = target
        self._active_version = None
        self._load_speaker()
        self.save_status.setText("")
        self.workflow_scroll.verticalScrollBar().setValue(0)
        self._refresh_datasets()
        self._refresh_tasks()
        self._schedule_check()

    def _audio_speaker_requested(self, identifier):
        if self.config:
            index = next((i for i, speaker in enumerate(self.config["speakers"])
                          if speaker["id"] == identifier), -1)
            if index >= 0:
                self.speaker_tabs.setCurrentIndex(index)

    def _ensure_audio_identity(self):
        # Saving an audio draft is an explicit write. Persist the initial stable
        # project ID even when the user has not saved the training form yet.
        from voicepack_backend.annotations import _lock
        with _lock(self.draft_store.path):
            if self.draft_store.path.exists():
                if self.draft_store.load()["project_id"] != self.document["project_id"]:
                    raise DraftError('项目草稿身份已改变，请重新打开项目后保存音频草稿。')
            else:
                self.draft_store.save(copy.deepcopy(self._baseline))

    def _manage_reference_cards(self):
        if not self.project_dir or not self._speaker_id:
            return
        context = (self.project_dir.resolve(), self.document["project_id"], self._speaker_id)
        dialog = next((item for item in self._reference_managers if not item._closed and
            (item.project, item.project_id, item.speaker_id) == context), None)
        if dialog is None:
            dialog = ReferenceCardManagerDialog(*context, self._active_version,
                manager=self.task_manager, ensure_identity=self._ensure_audio_identity, parent=self.window())
            self._reference_managers.append(dialog)
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()

    def _close_reference_managers(self):
        for dialog in self._reference_managers:
            if not dialog._closed:
                dialog.close()
                if not dialog._closed:
                    return False
        return True

    def _audio_task_submitted(self, identifier):
        self._task_id = identifier
        self._refresh_tasks()

    def _inspect_annotations(self) -> None:
        self.annotation_status.setText(tr('检查输入中…'))
        self._schedule_check()
        self._check_timer.stop()
        self._check_inputs()

    def _payload(self, kind: str) -> dict:
        self._collect_current()
        profile = self._profile(self._active_version)
        dataset_id = self.dataset_combo.currentData() or ""
        if kind == "dataset_all":
            dataset_id = ""
        elif kind == "dataset_1a":
            # Normally 1A starts a new dataset. A user may have run 1B first;
            # only its still-missing 1A can be added to that selected dataset.
            try:
                from voicepack_backend.storage import dataset_directory
                base = speaker_path(self.project_dir, self._speaker_id, "formatted") / self._active_version
                path = dataset_directory(base, dataset_id) / "manifest.json" if dataset_id else None
                stages = json.loads(path.read_text(encoding="utf-8"))["stages"] if dataset_id else {}
            except (OSError, ValueError, KeyError):
                stages = {}
            if not stages.get("1b", {}).get("validated") or stages.get("1a", {}).get("validated"):
                dataset_id = ""
        return {"protocol_version": 1, "kind": kind,
                "project_id": self.document["project_id"], "project_path": str(self.project_dir),
                "speaker_id": self._speaker_id, "gsv_version": self._active_version,
                "inputs": {"gsv_root": str(get_tool_paths().gsv_root),
                    "audio_dir": self.audio_edit.text().strip(), "list_path": self.list_edit.text().strip()},
                "parameters": {**resolve_models(profile), "experiment_name": self.experiment_edit.text().strip(),
                    **self.device_controls.request_values(),
                    "is_half": False if self.device_controls.effective_cpu() else profile.get("is_half", True)},
                "dataset_id": dataset_id,
                "backend_bundle_id": "official-v5-a3035089" if self._active_version in V5_VERSIONS else "legacy-20250604"}

    def _buttons(self) -> dict:
        return {"dataset_1a": self.format_actions[0], "dataset_1b": self.format_actions[1],
                "dataset_1c": self.format_actions[2], "dataset_all": self.format_all_action,
                "sovits_train": self.sovits_action, "gpt_train": self.gpt_action}

    def _schedule_check(self, *_args) -> None:
        if self._closed or self._loading or self.document is None:
            return
        self._check_generation += 1
        # No event may enable buttons using a previous input revision.
        self._check_results = {}
        for button in self._buttons().values():
            button.setEnabled(False)
            button.setToolTip(tr('正在检查当前输入…'))
        self.asr_action.setEnabled(False)
        self.training_readiness.setText(tr('正在检查当前数据集、模型与训练参数…'))
        self._check_timer.start()

    def _check_inputs(self) -> None:
        if self._closed or self.document is None:
            return
        payloads = {kind: self._payload(kind) for kind in self._buttons()}
        try:
            payloads["_asr"] = self._asr_payload(preview=True)
        except (OSError, ValueError, TypeError) as exc:
            self.asr_reason.setText(localize_message(str(exc)))
            self.asr_action.setEnabled(False)
        if self._check_job is not None:
            job = self._check_job
            if job["payloads"] == payloads and not job["cancelled"].is_set():
                job["consumer"] = self._check_generation
                self._check_results = dict(job["results"])
                self._apply_gates()
            else:
                job["cancelled"].set()
                self._check_next = (self._check_generation, payloads)
            return
        self._start_check(self._check_generation, payloads)

    def _start_check(self, generation, payloads):
        cancelled = threading.Event()
        self._check_job = {"generation": generation, "consumer": generation,
                           "payloads": payloads, "results": {}, "cancelled": cancelled}
        QThreadPool.globalInstance().start(_InputCheck(generation, payloads, self._checks, cancelled))

    def _check_partial(self, generation, kind, result):
        job = self._check_job
        if job is None or generation != job["generation"]:
            return
        job["results"][kind] = result
        if not self._closed and job["consumer"] == self._check_generation and not job["cancelled"].is_set():
            self._check_results[kind] = result
            self._apply_gates()

    def _checks_finished(self, generation: int, results: dict) -> None:
        job = self._check_job
        if job is None or generation != job["generation"]:
            return
        self._check_job = None
        pending, self._check_next = self._check_next, None
        if pending and pending[0] == self._check_generation and not self._closed:
            self._start_check(*pending)
        if (self._closed or self.document is None or job["consumer"] != self._check_generation
                or job["cancelled"].is_set()):
            return
        self._check_results = dict(results)
        annotation = results.get("_annotation")
        if annotation:
            valid, message = annotation
            self.annotation_status.setText(localize_message(message))
            self.annotation_ready.setEnabled(valid)
            if not valid:
                # Inspection must not accidentally save or mark a draft dirty.
                self.annotation_ready.blockSignals(True)
                self.annotation_ready.setChecked(False)
                self.annotation_ready.blockSignals(False)
            self.annotation_action.setEnabled(valid)
        self._apply_gates()

    def _apply_gates(self) -> None:
        if self.document is None:
            return
        active = [r for r in self.task_manager.records(self.project_dir, self._speaker_id)
                  if str(r.status.value if hasattr(r.status, "value") else r.status)
                  in {"queued", "preflighting", "running", "cancelling"}]
        for kind, button in self._buttons().items():
            result = self._check_results.get(kind, {})
            duplicate = any(str(r.request.kind.value if hasattr(r.request.kind, "value") else r.request.kind) == kind
                            and r.request.gsv_version == self._active_version for r in active)
            stages = result.get("resolved", {}).get("dataset_manifest", {}).get("stages", {})
            completed = kind in {"dataset_1a", "dataset_1b", "dataset_1c"} and stages.get(kind[-2:], {}).get("validated")
            device_reason = self.device_controls.gate_reason(kind)
            version_reason = version_unavailable_reason(self._active_version)
            allowed = bool(result.get("ok")) and not duplicate and not completed and not device_reason and not version_reason
            button.setEnabled(allowed)
            errors = result.get("errors", [])
            reason = (version_reason or device_reason or (tr('正在检查当前输入、模型和产物…') if not result else
                      tr('该说话人的同类任务已在队列中。') if duplicate else
                      tr('所选数据集的此阶段已完成；如需重新执行，请新建格式化运行。') if completed else
                      "\n".join(localize_message(str(error)) for error in errors) or
                      tr('可提交；后台将在执行前完成解码、资源与产物严格预检。')))
            button.setToolTip(localize_message(reason))
            button.setAccessibleDescription(localize_message(reason))
        self.training_readiness.setText("\n".join(
            tr('{model}：{status}', model=('SoVITS' if kind == 'sovits_train' else 'GPT'), status=(tr('前置检查通过，可提交') if self._buttons()[kind].isEnabled() else self._buttons()[kind].toolTip()))
            for kind in ("sovits_train", "gpt_train")))
        asr = self._check_results.get("_asr", {})
        duplicate = any(record.request.kind == TaskKind.ASR for record in active)
        self.asr_action.setEnabled(bool(asr.get("ok")) and not duplicate and not self._inventory_busy)
        errors = asr.get("errors", [])
        reason = (tr('正在冻结音频清单，尚未提交任务。') if self._inventory_busy else
                  tr('此说话人的识别任务已在队列中。') if duplicate else
                  "\n".join(localize_message(str(error)) for error in errors) or
                  tr('可识别；执行前检查设备、解码与模型。中文不会隐式切换后端。'))
        self.asr_reason.setText(localize_message(reason))
        self.asr_action.setToolTip(localize_message(reason))
        self._update_annotation_controls()

    def _update_gpt_precision_hint(self, *_args) -> None:
        if self.device_controls.effective_cpu():
            text = tr('CPU实际使用FP32。此选择只影响新GPT训练，历史重试沿用原快照。')
        elif self.gpt_precision.currentData() == "16-mixed":
            text = (tr('V4 FP16可能因梯度溢出整轮零更新；出现此错误时，请明确选择BF16或FP32后开始新训练。')
                    if self._active_version == "v4" else
                    tr('FP16溢出跳步不算实际更新；整轮零更新仍会失败。'))
            text += tr('历史重试沿用原精度，不采用当前表单。')
        else:
            text = tr('精度仅用于新GPT训练，后台仍核验设备支持和实际更新；历史重试沿用原精度。')
        self.gpt_precision_hint.setText(text)

    def _update_batch_hint(self):
        if not hasattr(self, "batch_hint"):
            return
        from voicepack_backend.configuration import effective_batch, training_capacity_bytes
        from voicepack_backend.devices import resolve_device
        rules = (tr('自动按所选卡总显存预设：仅与上一个8 GiB倍数容量档相差不超过256 MiB时归档；其余按比例向下取整，SoVITS每8 GiB一条、GPT每4 GiB一条，最低1。保留实测总量，不使用空闲量、不累加多卡。手动值保持不变，不保证不会显存不足。'))
        try:
            if not self.device_controls.inventory:
                raise ValueError('等待设备检测')
            device = resolve_device(self.device_controls.selection(), self.device_controls.inventory)
            runtime = {"resolved_device": device}
            s = effective_batch({"batch_sovits": None}, "batch_sovits", runtime, self._active_version)
            g = effective_batch({"batch_gpt": None}, "batch_gpt", runtime, self._active_version)
            total = device.get("total_bytes", 0)
            capacity = training_capacity_bytes(total)
            label = tr('CPU／未知显存') if device["mode"] == "cpu" or not capacity else tr('所选卡 %.2f GiB') % (total / 1024 ** 3)
            if device["mode"] == "cuda" and capacity != total:
                label += tr('，按%g GiB档') % (capacity / 1024 ** 3)
            self.batch_hint.setText(tr('自动预设：SoVITS {value0}／GPT {value1}（{value2}）。仅批大小为“自动”时使用。', value0=(s), value1=(g), value2=(label)))
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self.batch_hint.setText(tr('自动批大小：{value0}；无可用GPU时为1。手动值不变。', value0=(localize_message(str(exc)))))
        self.batch_hint.setToolTip(rules)
        for spin in (self.sovits_batch, self.gpt_batch):
            spin.setToolTip(rules)

    def _confirm_v4_gpt_fp16(self, version, precision, *, cpu=False, historical=False) -> bool:
        if version != "v4" or precision != "16-mixed" or cpu:
            return True
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr('V4 GPT FP16训练风险'))
        dialog.setIcon(QMessageBox.Icon.Warning)
        dialog.setText(tr('FP16可能因梯度溢出跳过本轮全部优化器操作，导致没有实际参数更新。'))
        dialog.setInformativeText(
            tr('{value0}可返回，在训练精度中明确选择BF16（设备支持时）或FP32，再点击“开始 GPT 训练”提交新任务。继续FP16不保证成功，也不会降低实际更新验收条件。', value0=(tr("本次重试仍使用原FP16参数快照，不会采用当前表单的新精度。\n") if historical else "")))
        proceed = dialog.addButton(tr('仍用FP16'), QMessageBox.ButtonRole.AcceptRole)
        back = dialog.addButton(tr('返回改精度'), QMessageBox.ButtonRole.RejectRole)
        dialog.setDefaultButton(back)
        dialog.setEscapeButton(back)
        dialog.exec()
        return dialog.clickedButton() is proceed

    def _submit_task(self, kind: str) -> None:
        if not self._buttons()[kind].isEnabled():
            return
        if (kind == "gpt_train" and not self._confirm_v4_gpt_fp16(
                self._active_version, self.gpt_precision.currentData(), cpu=self.device_controls.effective_cpu())):
            return
        if not self.save_current():
            return
        payload = self._payload(kind)
        try:
            require_supported_version(payload["gsv_version"])
            reason = self.device_controls.gate_reason(kind)
            if reason:
                raise DraftError(reason)
            request = TaskRequest.from_dict(payload)
            self._task_id = self.task_manager.submit(request)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, tr('任务未提交'), localize_message(str(exc)))
            return
        self._refresh_tasks()
        self._schedule_check()

    def _refresh_datasets(self, preferred: str | None = None) -> None:
        if self.project_dir is None or self._speaker_id is None:
            return
        previous = preferred or self.dataset_combo.currentData()
        root = speaker_path(self.project_dir, self._speaker_id, "formatted") / self._active_version
        manifests = []
        if root.is_dir():
            from voicepack_backend.storage import iter_dataset_dirs
            for directory in iter_dataset_dirs(root):
                path = directory / "manifest.json"
                try:
                    data = json.loads(path.read_text(encoding="utf-8"))
                    manifests.append((path.stat().st_mtime, data.get("dataset_id") or directory.name, data))
                except (OSError, ValueError):
                    continue
        self.dataset_combo.blockSignals(True)
        self.dataset_combo.clear()
        self.dataset_combo.addItem(tr('新数据集／尚未选择'), "")
        for _, identifier, data in sorted(manifests, reverse=True):
            stages = data.get("stages", {})
            text = " / ".join(str(key).upper().replace("DATASET_", "") for key in stages) or tr('产物')
            self.dataset_combo.addItem(f"{identifier[:8]} · {text}", identifier)
        chosen = self.dataset_combo.findData(previous)
        self.dataset_combo.setCurrentIndex(chosen if chosen >= 0 else (1 if manifests else 0))
        self.dataset_combo.blockSignals(False)

    def _task_changed(self, task_id: str) -> None:
        record = self.task_manager.get(task_id)
        if record is None or self.project_dir is None or record.request.project_path.resolve() != self.project_dir.resolve():
            return
        if record.request.speaker_id == self._speaker_id:
            self._refresh_tasks()
            state = str(record.status.value if hasattr(record.status, "value") else record.status)
            terminal = state not in {"queued", "preflighting", "running", "cancelling"}
            identity = (task_id, state)
            if terminal and identity not in self._terminal_checks:
                self._terminal_checks.add(identity)
                if record.request.kind in {TaskKind.SOVITS_TRAIN, TaskKind.GPT_TRAIN}:
                    if state == "succeeded":
                        self.reference_card_hint.setText(tr('训练产物已保存。可选配置参考音频卡片，也可直接进入音频制作试听。'))
                if (record.request.kind in {TaskKind.DATASET_ALL, TaskKind.DATASET_1A, TaskKind.DATASET_1B, TaskKind.DATASET_1C}
                        and record.request.gsv_version == self._active_version):
                    self._refresh_datasets(record.result_data.get("dataset_id"))
                    self._schedule_check()
            self._apply_gates()

    def _refresh_tasks(self) -> None:
        if self.project_dir is None or self._speaker_id is None:
            return
        records = self.task_manager.records(self.project_dir, self._speaker_id)
        self.task_selector.blockSignals(True)
        self.task_selector.clear()
        for record in records:
            kind = record.request.kind.value
            state = record.status.value
            label = tr('参考文本识别') if record.request.kind == TaskKind.ASR and record.request.parameters.get("purpose") == "reference_text" else TASK_NAMES.get(kind, kind)
            self.task_selector.addItem(f"{label} · {STATUS_NAMES.get(state, state)} · {record.task_id[:6]}", record.task_id)
        index = self.task_selector.findData(self._task_id)
        self.task_selector.setCurrentIndex(index if index >= 0 else (0 if records else -1))
        self.task_selector.setEnabled(bool(records))
        self.task_selector.blockSignals(False)
        self._select_task()

    def _select_task(self, *_args) -> None:
        identifier = self.task_selector.currentData()
        record = self.task_manager.get(identifier) if identifier else None
        self.task_device_summary.set_record(record)
        changed = identifier != getattr(self, "_shown_log_task", None)
        self._task_id = identifier
        if changed:
            self._log_pending.clear()
            self.task_log.clear()
            if record and record.log_path.is_file():
                try:
                    with record.log_path.open("rb") as handle:
                        handle.seek(0, 2)
                        length = handle.tell()
                        handle.seek(max(0, length - 256_000))
                        lines = handle.read().decode("utf-8", errors="replace").splitlines()
                    self.task_log.setPlainText("\n".join(lines[-1000:]))
                except OSError:
                    pass
            self._shown_log_task = identifier
        if record is None:
            self.task_status.setText(tr('尚无任务'))
            self.task_name.setText(tr('任务名称：—'))
            self.task_stage.setText(tr('阶段：—'))
            self.task_counts.hide()
            self.task_file.hide()
            self.task_progress.hide()
            self.task_error.clear()
            self.result_hint.clear()
            for button in (self.cancel_action, self.retry_action, self.resume_action, self.open_output_action):
                button.setEnabled(False)
            return
        state = record.status.value
        self.task_status.setText(STATUS_NAMES.get(state, state))
        reference_asr = (record.request.kind == TaskKind.ASR
                         and record.request.parameters.get("purpose") == "reference_text")
        task_label = tr('参考文本识别') if reference_asr else TASK_NAMES.get(record.request.kind.value, record.request.kind.value)
        self.task_name.setText(f"{task_label} · {record.request.gsv_version}")
        self.task_name.setToolTip(tr('任务 {value0}', value0=(identifier)))
        self.task_stage.setText(tr('阶段：{value0}', value0=(stage_label(record.stage) if record.stage else tr('等待执行'))))
        stats = record.result_data.get("stats", {})
        self.task_counts.setVisible(bool(stats))
        if stats:
            self.task_counts.setText(tr('总数 {total} · 已处理 {processed}\n成功 {succeeded} · 失败 {failed} · 跳过 {skipped}').format(
                **{key: stats.get(key, 0) for key in ("total", "processed", "succeeded", "failed", "skipped")}))
        current_file = record.result_data.get("current_file", "")
        self.task_file.setVisible(bool(current_file))
        self.task_file.setText(tr('当前文件：{value0}', value0=(Path(current_file).name)) if current_file else "")
        self.task_file.setToolTip(current_file)
        error = localize_message(record.error or "")
        summary = error.splitlines()[0] if error else ""
        self.task_error.setText((summary[:100] + "…") if len(summary) > 100 else summary)
        self.task_error.setToolTip(error)
        self.task_progress.setVisible(state in {"preflighting", "running", "cancelling"})
        if record.progress is None:
            self.task_progress.setRange(0, 0)
        else:
            self.task_progress.setRange(0, 100)
            self.task_progress.setValue(round(record.progress * 100))
        self.cancel_action.setEnabled(state in {"queued", "preflighting", "running"})
        self.cancel_action.setToolTip(tr('取消此任务及其子进程；实际退出后更新状态。'))
        multi_synthesis = record.request.kind == TaskKind.INFERENCE and not AudioWorkspace._is_single_request(record)
        executable = record.request.kind == TaskKind.ASR or record.request.gsv_version in SUPPORTED_VERSIONS
        self.retry_action.setEnabled(executable and not multi_synthesis and state in {"failed", "cancelled", "interrupted", "partial", "paused"})
        self.retry_action.setText(tr('重试失败项') if record.request.kind == TaskKind.ASR else tr('重试'))
        self.retry_action.setToolTip(tr('使用当前 ASR 设置，只重试原冻结清单中的失败及未完成音频。') if record.request.kind == TaskKind.ASR else
                                    tr('使用原参数快照创建新的重试任务。'))
        if record.request.kind == TaskKind.GPT_TRAIN:
            precision = record.request.parameters.get("gpt_precision") or (
                "16-mixed" if record.request.parameters.get("is_half", True) else "32")
            self.retry_action.setToolTip(tr('沿用原GPT精度 %s 和完整参数快照；更改表单精度后请用“开始 GPT 训练”新建任务。') % precision)
        if multi_synthesis:
            self.retry_action.setToolTip(tr('历史多条合成任务不再提供批量重试，请到音频制作页逐条生成。'))
        self.resume_action.setEnabled(executable and self.task_manager.can_resume(identifier))
        self.resume_action.setToolTip(tr('沿用原任务的数据与参数；使用当前草稿的总轮数续训至更高轮次。后台会验证检查点。'))
        if not executable:
            reason = version_unavailable_reason(record.request.gsv_version)
            self.retry_action.setToolTip(localize_message(reason))
            self.resume_action.setToolTip(localize_message(reason))
        self.open_output_action.setEnabled(True)
        self.open_output_action.setToolTip(str(record.task_dir))
        outputs = record.outputs
        self.result_hint.setText(tr('<a href="outputs">已验证产物：{value0} 项 · 查看</a>', value0=(len(outputs)))
                                if outputs and state in {"succeeded", "partial"} else "")
        self.result_hint.setToolTip("\n".join(str(path) for path in outputs))

    def _task_event(self, event) -> None:
        if event.task_id == self._task_id and event.kind.value == "log":
            self._log_pending.append(event.message)

    def _flush_logs(self) -> None:
        if self._log_pending:
            cursor = self.task_log.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertText("\n".join(self._log_pending) + "\n")
            self.task_log.setTextCursor(cursor)
            self._log_pending.clear()

    def _cancel_task(self) -> None:
        if self._task_id:
            self.task_manager.cancel(self._task_id)

    def _restart_task(self, resume: bool) -> None:
        if not self._task_id:
            return
        try:
            record = self.task_manager.get(self._task_id)
            if record and record.request.kind != TaskKind.ASR:
                require_supported_version(record.request.gsv_version)
            if resume:
                record = self.task_manager.get(self._task_id)
                if record is None:
                    return
                if self._active_version != record.request.gsv_version:
                    raise ValueError('请先切换到原任务的训练版本，再设置更高的总轮数。')
                if not self.save_current():
                    return
                key = "sovits_epochs" if record.request.kind == TaskKind.SOVITS_TRAIN else "gpt_epochs"
                self._task_id = self.task_manager.resume(self._task_id,
                    parameters={key: self._profile(self._active_version)[key]})
            else:
                record = self.task_manager.get(self._task_id)
                if record and record.request.kind == TaskKind.INFERENCE and not AudioWorkspace._is_single_request(record):
                    raise ValueError('历史多条合成任务不能批量重试，请到音频制作页逐条生成。')
                if record and record.request.kind == TaskKind.ASR:
                    if record.request.parameters.get("purpose") == "reference_text":
                        self._task_id = self.task_manager.retry_failed(self._task_id)
                        self._refresh_tasks()
                        return
                    if not self.save_current():
                        return
                    self._task_id = self.task_manager.retry_failed(self._task_id,
                        parameters=self.asr_controls.parameters())
                else:
                    if record and record.request.kind == TaskKind.GPT_TRAIN:
                        params = record.request.parameters
                        precision = params.get("gpt_precision") or ("16-mixed" if params.get("is_half", True) else "32")
                        selection = record.request.device_selection or params.get("device_selection", {})
                        cpu = (selection.get("mode") == "cpu" or params.get("device") == "cpu"
                               or record.result_data.get("resolved_device", {}).get("mode") == "cpu")
                        if not self._confirm_v4_gpt_fp16(record.request.gsv_version, precision,
                                                       cpu=cpu, historical=True):
                            return
                    self._task_id = self.task_manager.retry(self._task_id)
            self._refresh_tasks()
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, tr('任务未提交'), localize_message(str(exc)))

    def _open_task_folder(self) -> None:
        record = self.task_manager.get(self._task_id) if self._task_id else None
        if record:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(record.task_dir)))

    def _show_task_outputs(self, *_args) -> None:
        record = self.task_manager.get(self._task_id) if self._task_id else None
        if record is None or record.status.value not in {"succeeded", "partial"}:
            return
        sections = []
        for title, key in ((tr('推理导出权重（加载验证通过）'), "exports"),
                           (tr('训练检查点（用于兼容续训）'), "checkpoints")):
            paths = record.result_data.get(key, [])
            if paths:
                sections.append(title + "\n" + "\n".join(str(path) for path in paths))
        if not sections:
            title = (tr('识别标注与逐文件清单') if record.request.kind == TaskKind.ASR else
                     tr('已生成试听音频与验证记录') if record.request.kind == TaskKind.INFERENCE else tr('本次格式化产物'))
            sections.append(title + '\n' + '\n'.join(str(path) for path in record.outputs))
        reference_asr = record.request.kind == TaskKind.ASR and record.request.parameters.get("purpose") == "reference_text"
        if reference_asr:
            sections.append(tr('参考文本识别，不登记训练标注\n{value0}', value0=(record.result_data.get("text", ""))))
        elif record.request.kind == TaskKind.ASR:
            try:
                from voicepack_backend.annotations import AnnotationStore
                manifest = AnnotationStore(record.request.project_path, record.request.speaker_id,
                    record.request.project_id).read_manifest(record.result_data["metadata_path"])
                omitted = [row for row in manifest["rows"] if row["status"] != "succeeded"]
                sections.append(tr('失败／跳过／未完成项（完整清单位于 metadata.json）\n{value0}', value0=("\n".join(row["path"] + " — " + (row.get("error") or row.get("skip_reason") or row["status"])
                               for row in omitted) or tr("无遗漏项"))))
            except (OSError, ValueError, KeyError) as exc:
                sections.append(tr('读取逐文件记录失败：{value0}', value0=(localize_message(str(exc)))))
        dialog = QMessageBox(self)
        dialog.setWindowTitle(tr('任务产物'))
        dialog.setText(tr('本次任务已验证的产物路径'))
        dialog.setInformativeText(tr('参考识别结果须由用户核对并主动保存卡片，不会修改训练标注。') if reference_asr else
            tr('部分识别结果须确认遗漏清单后才能用于格式化；完整日志与标注历史均保留。')
            if record.request.kind == TaskKind.ASR else tr('推理权重与训练检查点用途不同；完整记录位于该任务目录。'))
        dialog.setDetailedText("\n\n".join(sections))
        dialog.setStandardButtons(QMessageBox.StandardButton.Ok)
        dialog.exec()

    def _asr_payload(self, *, preview=False) -> dict:
        saved = self._speaker_data()
        return {"protocol_version": 1, "kind": "asr", "preview": preview,
            "project_id": self.document["project_id"], "project_path": str(self.project_dir),
            "speaker_id": self._speaker_id, "gsv_version": self._active_version,
            "inputs": {"gsv_root": str(gsv_root()), "audio_dir": self.audio_edit.text().strip()},
            "parameters": {**self.asr_controls.parameters(),
                "input_revision": saved.get("input_revision", 0),
                "annotation_revision": saved.get("annotation_revision", ""),
                "source_list_path": self.list_edit.text().strip()}}

    def _start_asr(self):
        if not self.asr_action.isEnabled() or self._inventory_busy or not self.save_current():
            return
        try:
            payload = copy.deepcopy(self._asr_payload())
        except (OSError, ValueError, TypeError) as exc:
            QMessageBox.warning(self, tr('识别未提交'), localize_message(str(exc)))
            return
        self._inventory_busy = True
        self._inventory_cancelled = threading.Event()
        self.cancel_inventory.show()
        self.asr_action.setEnabled(False)
        self.asr_reason.setText(tr('正在准备输入快照，尚未提交识别任务…'))
        QThreadPool.globalInstance().start(_Inventory(payload, self._inventory_signals, self._inventory_cancelled))

    def _inventory_progress(self, processed, total):
        if self._inventory_busy:
            self.asr_reason.setText(tr('正在冻结文件 {value0}/{value1}，尚未提交识别任务…', value0=(processed), value1=(total)))

    def _inventory_done(self, payload, inventory, error):
        self._inventory_busy = False
        self.cancel_inventory.hide()
        if self._closed or self._inventory_cancelled.is_set():
            self.asr_reason.setText(tr('输入准备已取消；没有启动识别。'))
            self._schedule_check()
            return
        if error:
            self.asr_reason.setText(localize_message(error))
            QMessageBox.warning(self, tr('识别未提交'), localize_message(error))
            self._schedule_check()
            return
        try:
            request = TaskRequest(kind=TaskKind.ASR, project_id=payload["project_id"],
                project_path=Path(payload["project_path"]), speaker_id=payload["speaker_id"],
                gsv_version=payload["gsv_version"], inputs=payload["inputs"], parameters=payload["parameters"])
            identifier = self.task_manager.submit(request, inventory=inventory)
            if self.project_dir == request.project_path and self._speaker_id == request.speaker_id:
                self._task_id = identifier
                self.asr_output.setText(tr('本次最终标注：{value0}', value0=(str(speaker_path(request.project_path,
                    request.speaker_id, "dataset") / "annotations" / identifier / "annotations.list"))))
                self._refresh_tasks()
            self._schedule_check()
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, tr('识别未提交'), localize_message(str(exc)))
            self._schedule_check()

    def _update_annotation_controls(self):
        if self.document is None or self._speaker_id is None:
            return
        saved = self._speaker_data()
        candidate = saved.get("asr_candidate_revision", "")
        self.accept_annotation.setVisible(bool(candidate))
        self.review_candidate.setVisible(bool(candidate))
        output = saved.get("asr_metadata_path", "")
        final = str(Path(output).parent / "annotations.list") if output else str(
            speaker_path(self.project_dir, self._speaker_id, "dataset") / tr('annotations/<新修订ID>/annotations.list'))
        self.asr_output.setText(tr('标注输出目录：{value0}\n最终 .list：{value1}', value0=(str(Path(final).parent)), value1=(final)))
        self.asr_output.setToolTip(final)

    def _reload_annotation_draft(self, changed_speaker):
        self._collect_current()
        local, baseline = self.document, self._baseline or self.document
        latest = self.draft_store.load()
        next_baseline = copy.deepcopy(latest)
        # Only coordinator-owned annotation fields refresh automatically. Other
        # edits remain in memory until the ordinary explicit draft save.
        owned = {"audio_dir", "list_path", "annotation_ready", "annotation_revision", "annotation_state", "input_revision",
                 "asr_task_id", "asr_candidate_revision", "asr_metadata_path", "asr_stats", "asr_result_path"}
        for identifier, speaker in local["speakers"].items():
            prior = baseline["speakers"].get(identifier, {})
            for key, value in speaker.items():
                if value != prior.get(key) and not (identifier == changed_speaker and key in owned):
                    latest["speakers"].setdefault(identifier, {})[key] = copy.deepcopy(value)
        self.document, self._baseline = latest, next_baseline

    def _annotation_changed(self, project_path, speaker_id, revision):
        if self.project_dir is None or Path(project_path).resolve() != self.project_dir.resolve():
            return
        try:
            self._reload_annotation_draft(speaker_id)
            if speaker_id == self._speaker_id:
                self._loading = True
                try:
                    self.audio_edit.setText(self._speaker_data()["audio_dir"])
                    self.list_edit.setText(self._speaker_data()["list_path"])
                    self.annotation_ready.setChecked(bool(self._speaker_data()["annotation_ready"]))
                    self.dataset_combo.setCurrentIndex(0)
                    self._update_paths()
                    self._update_annotation_controls()
                finally:
                    self._loading = False
                self._schedule_check()
        except (OSError, ValueError) as exc:
            self.annotation_status.setText(tr('结果已保留，刷新草稿失败：{value0}', value0=(localize_message(str(exc)))))

    def _annotation_candidate(self, project_path, speaker_id, revision):
        if self.project_dir is None or Path(project_path).resolve() != self.project_dir.resolve():
            return
        try:
            self._reload_annotation_draft("")  # Preserve existing selected-list edits.
            if speaker_id == self._speaker_id:
                self._update_annotation_controls()
                self.annotation_status.setText(tr('有待确认的识别结果；请校对或确认采用，原标注保持可用。'))
        except (OSError, ValueError) as exc:
            self.annotation_status.setText(localize_message(str(exc)))

    def _annotation_apply_error(self, task_id, error):
        record = self.task_manager.get(task_id)
        if record and self.project_dir and record.request.project_path == self.project_dir and record.request.speaker_id == self._speaker_id:
            self.annotation_status.setText(tr('识别结果已保留，未自动采用：{value0}', value0=(error)))

    def _open_annotation_editor(self, _checked=False, *, candidate=False):
        if not self.project_dir or not self._speaker_id or not self.save_current():
            return
        from voicepack_backend.annotations import AnnotationStore
        from voicepack_ui.annotation_editor import AnnotationEditorDialog
        project, speaker = self.project_dir, self._speaker_id
        store = AnnotationStore(project, speaker, self.document["project_id"])
        try:
            if candidate:
                editor = AnnotationEditorDialog(project, speaker,
                    self._speaker_data()["asr_candidate_revision"], parent=self.window(),
                    ffmpeg_path=get_tool_paths().ffmpeg, store=store)
            else:
                path = Path(self.list_edit.text().strip())
                metadata = path.parent / "metadata.json"
                try:
                    managed = metadata.is_file() and path.resolve().is_relative_to(store.root)
                except (OSError, ValueError):
                    managed = False
                if managed:
                    editor = AnnotationEditorDialog(project, speaker, store.read_manifest(metadata),
                        parent=self.window(), ffmpeg_path=get_tool_paths().ffmpeg, store=store)
                else:
                    editor = AnnotationEditorDialog.from_external_list(project, speaker, path,
                        audio_dir=self.audio_edit.text().strip(), parent=self.window(),
                        ffmpeg_path=get_tool_paths().ffmpeg, store=store)
                    if editor is None:
                        return
                    self.annotations.adopt_revision(project, speaker, editor.revision)
            editor.dirtyChanged.connect(lambda dirty, owner=editor: self.annotations.set_editing(
                project, speaker, dirty, owner=owner))
            editor.saved.connect(lambda revision: self._editor_saved(project, speaker, revision))
            editor.finished.connect(lambda _=0, owner=editor: self.annotations.set_editing(
                project, speaker, False, owner=owner))
            self._editors.append(editor)
            editor.show()
            editor.raise_()
            editor.activateWindow()
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, tr('无法打开校对'), localize_message(str(exc)))

    def _editor_saved(self, project, speaker, revision):
        try:
            self.annotations.adopt_revision(project, speaker, revision)
        except (OSError, ValueError) as exc:
            QMessageBox.warning(self, tr('标注已保存但未采用'), localize_message(str(exc)))

    def _accept_annotation_result(self):
        if not self.project_dir or not self._speaker_id or not self.save_current():
            return
        from voicepack_backend.annotations import AnnotationStore
        try:
            saved = self._speaker_data()
            store = AnnotationStore(self.project_dir, self._speaker_id, self.document["project_id"])
            record = store.read_revision(saved["asr_candidate_revision"])
            counts = record["stats"]
            failed = [row for row in record["rows"] if row["status"] != "succeeded"]
            details = "\n".join(f"{row['path']} — {row.get('error') or row['status']}" for row in failed)
            dialog = QMessageBox(self)
            dialog.setWindowTitle(tr('采用识别结果'))
            dialog.setText(tr('采用 {value0} 条成功标注？', value0=(counts['succeeded'])))
            dialog.setInformativeText(tr('失败或未完成 {value0} 条。将切换格式化输入；旧标注与模型保留。请展开详细信息查看遗漏清单。', value0=(counts.get('failed', 0) + counts.get('pending', 0))))
            dialog.setDetailedText(details or tr('没有失败条目。'))
            dialog.setStandardButtons(QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No)
            dialog.setDefaultButton(QMessageBox.StandardButton.No)
            if dialog.exec() == QMessageBox.StandardButton.Yes:
                self.annotations.apply_candidate(saved["asr_task_id"], confirmed_partial=True)
        except (OSError, ValueError, RuntimeError) as exc:
            QMessageBox.warning(self, tr('标注未采用'), localize_message(str(exc)))

    def confirm_close(self):
        if not self.packaging_page.shutdown():
            return False
        if not self._close_reference_managers():
            return False
        for page in (self.audio_workspace.air, self.audio_workspace.free):
            if page is not None:
                settings = page.settings_panel if hasattr(page, "settings_panel") else page
                if not settings.reference_cards.confirm_context_change():
                    return False
        for editor in self._editors:
            if editor.isVisible() and not editor.confirm_close():
                return False
        if (self.dirty or self.audio_workspace.dirty) and not self.save_current():
            return False
        if self.audio_workspace.shutdown() is False:
            return False
        self._closed = True
        self._check_timer.stop()
        self._check_next = None
        if self._check_job is not None:
            self._check_job["cancelled"].set()
        self.task_device_summary.shutdown()
        self._inventory_cancelled.set()
        for editor in self._editors:
            editor.finish_confirmed_close()
        if self.project_dir and self._speaker_id:
            self.annotations.clear_owner(self)
        return True

    def save_current(self) -> bool:
        if self.document is None or self.draft_store is None:
            return True
        if self.audio_workspace.dirty and not self.audio_workspace.save_current():
            return False
        self._collect_current()
        name = self._speaker_data()["experiment_name"]
        if (not name or name in {".", ".."} or name.endswith((".", " "))
                or INVALID_NAME_CHARS.search(name) or name.split(".")[0].upper() in RESERVED_NAMES):
            QMessageBox.warning(self, tr('草稿未保存'), tr('实验名称须是有效的 Windows 文件夹名称。'))
            return False
        try:
            self.device_controls.save_preferences()
            self.document = self.draft_store.merge_save(self.document, self._baseline)
            self._baseline = copy.deepcopy(self.document)
            if self.v5_document != self._v5_baseline:
                self.v5_document = self.v5_store.merge_save(self.v5_document, self._v5_baseline)
                self._v5_baseline = copy.deepcopy(self.v5_document)
        except (DraftError, OSError) as exc:
            QMessageBox.warning(self, tr('草稿未保存'), localize_message(str(exc)))
            return False
        self.dirty = False
        self.save_status.setText(tr('已保存'))
        self.annotations.set_editing(self.project_dir, self._speaker_id, False, owner=self)
        return True
