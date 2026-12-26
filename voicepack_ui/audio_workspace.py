"""Native project-owned model selection, speech generation and playback."""
from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message

from voicepack_backend.project_paths import speaker_path, owned_generated_path, trained_export_directory
import copy
import json
import os
import re
import shutil
import tempfile
from dataclasses import replace
from pathlib import Path

# QThreadPool 在本模块内并不直接使用：tests/test_audio_processing_identity.py 以
# "voicepack_ui.audio_workspace.QThreadPool.globalInstance" 为 patch 路径拦截导出线程池，
# 删掉这个绑定会让该用例在 patch 时就 AttributeError。
from PySide6.QtCore import QSignalBlocker, QTimer, Qt, Signal, Slot, QThreadPool  # noqa: F401
from PySide6.QtGui import QDesktopServices, QTextCursor
from PySide6.QtCore import QUrl
from PySide6.QtWidgets import (QFileDialog, QFormLayout, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QPlainTextEdit, QPushButton, QScrollArea,
    QVBoxLayout, QWidget, QSizePolicy, QComboBox, QCheckBox,
    QTableWidget, QTableWidgetItem, QAbstractItemView, QHeaderView, QApplication)

from voicepack_backend.configuration import normalize_project_language
from voicepack_backend.configuration import VERSIONS
from voicepack_backend.version_policy import KNOWN_VERSIONS, require_supported_version, version_unavailable_reason
from voicepack_ui.version_controls import restore_version_choice
from voicepack_backend.storage import contained_path, retry_on_transient_handle, safe_id
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_backend.bundles import (V5_VERSIONS, V5_BUNDLE, LEGACY_BUNDLE,
    CPUFAST_VERSIONS, CPUFAST_BUNDLE, pretrained_paths, resolve_bundle,
    acceleration_capabilities)
from voicepack_ui import theme
from voicepack_ui.controls import ScrollSafeComboBox, ScrollSafeDoubleSpinBox, WrappingPathLabel, warning_box
from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, TaskKind, TaskRequest, TaskStatus
from voicepack_backend.gsv_task_manager import get_task_manager
from voicepack_ui.media_player import AudioPlayer
from voicepack_backend.project_store import _atomic_json_write
from voicepack_ui.device_controls import TaskDeviceSummaryLabel
from voicepack_ui.reference_cards import ReferenceCardPicker
from voicepack_ui.gsv_settings_section import SynthesisSettingsSection
from voicepack_ui.project_completion import ProjectCompletionBinding
from voicepack_ui.tool_completion_widgets import ProjectCompletionBar
from voicepack_ui.export_controls import (ExportSettingsPanel, ExportPlaybackControls,
    confirm_export_targets, reference_protected_paths, preparation_message, choose_track_peak_action,
    blocked_track_summary)
from voicepack_ui.audio_playback_source import normalize_playback_mode, resolve_playback_source
from voicepack_backend.export_settings import export_directory
from voicepack_backend.audio_export import get_export_record, item_export_key
from voicepack_backend.audio_tracks import track_record_is_current
from voicepack_backend.synthesis_draft import (AudioDraftError, AudioDraftStore,
    V5AudioDraftStore, synthesis_defaults, validate_synthesis_settings)


# 本页此前没有自己的样式：结果表、参考/生成文本与日志走 Fusion 原生方角框。
# 页面里只有一张结果表和三个文本框，按控件类统一收口，表头同样补上顶部圆角。
PAGE_STYLE = (
    "QTableWidget { background: white; border: 1px solid #DED8D0; border-radius: %(control)dpx;"
    " gridline-color: transparent; alternate-background-color: #FAF8F5; }"
    "QHeaderView { background: transparent; border: 0; }"
    "QHeaderView::section { background: #FAF8F5; color: #716B65; border: 0;"
    " border-bottom: 1px solid #DED8D0; padding: 4px 8px; }"
    "QHeaderView::section:first { border-top-left-radius: %(control)dpx; }"
    "QHeaderView::section:last { border-top-right-radius: %(control)dpx; }"
    "QPlainTextEdit { background: white; border: 1px solid #DED8D0;"
    " border-radius: %(control)dpx; padding: 6px 8px; }"
) % {"control": theme.radius("control")}


def request_parameters(values, version):
    require_supported_version(version)
    parameters = {key: copy.deepcopy(values[key]) for key in synthesis_defaults()}
    parameters.update({key: values[key] for key in ("text_lang", "prompt_text", "prompt_lang", "sample_steps", "seed", "model_source")})
    if version in V5_VERSIONS:
        parameters.update(cfg_rate=values["cfg_rate"], use_cuda_graph=values["use_cuda_graph"], use_flash_attention=values["use_flash_attention"])
    if "device_selection" in values:
        parameters["device_selection"] = copy.deepcopy(values["device_selection"])
    if values["device"] == "cpu":
        parameters.update(is_half=False, use_cuda_graph=False, use_flash_attention=False)
    # CPUFast 只决定 backend_bundle_id，不是生成参数；不能带进冻结参数。
    parameters.pop("cpufast", None)
    return parameters


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8"))


def model_key(record):
    return str(record.get("model_id") or "%s:%s:%s" %
               (record["task_id"], Path(record["path"]).name, record["sha256"]))


def save_audio_copy(source, destination, *, protected_paths=(), protected_roots=()):
    """Atomically save a WAV copy without rewriting immutable task inputs/outputs."""
    source, destination = Path(source).resolve(), Path(destination).resolve()
    if not source.is_file() or source.suffix.lower() != ".wav" or not source.stat().st_size:
        raise AudioDraftError(tr('生成的 WAV 不存在或为空，无法另存。'))
    protected = {Path(value).resolve() for value in (source, *protected_paths) if value}
    if destination in protected or any(destination.is_relative_to(Path(root).resolve()) for root in protected_roots):
        raise AudioDraftError(tr('请选择新的副本位置；不能覆盖原参考音频或任务产物。'))
    if destination.suffix.lower() != ".wav":
        raise AudioDraftError(tr('另存文件必须使用 .wav 扩展名。'))
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with tempfile.NamedTemporaryFile(mode="wb", dir=destination.parent,
                prefix="." + destination.name + "-", suffix=".tmp", delete=False) as handle:
            temporary = Path(handle.name)
            with source.open("rb") as original:
                shutil.copyfileobj(original, handle, 1024 * 1024)
            handle.flush()
            os.fsync(handle.fileno())
        retry_on_transient_handle(lambda: os.replace(temporary, destination))
    finally:
        if temporary is not None:
            try:
                temporary.unlink(missing_ok=True)
            except OSError:
                # 清理被瞬时句柄占用不得盖掉另存换入的真实失败。
                pass
    return destination


def load_models(project, project_id, speaker_id):
    """Read completed registry metadata only; tensor loads/hashes run in worker."""
    project = Path(project).resolve()
    root = contained_path(project, speaker_path(project, speaker_id, "models"))
    index = root / "index.json"
    if not index.is_file():
        return [], tr('尚无已完成并通过加载验证的训练模型。')
    data = read_json(index)
    if not isinstance(data, dict) or data.get("schema_version") != 1 or not isinstance(data.get("records"), list):
        raise AudioDraftError(tr('模型索引格式无效，未修改原文件。'))
    choices, rejected = [], 0
    cache = {}
    for original in data["records"]:
        try:
            record = copy.deepcopy(original)
            if not isinstance(record, dict):
                raise ValueError(tr('模型索引条目格式无效'))
            if (record["project_id"] != project_id or record["speaker_id"] != speaker_id
                    or record["kind"] not in {"sovits_train", "gpt_train"}
                    or record.get("verified_loadable") is not True
                    or not re.fullmatch(r"[a-fA-F0-9]{64}", record["sha256"])):
                raise ValueError(tr('模型未通过加载验证或归属不一致'))
            version, identifier = safe_id(record["gsv_version"]), safe_id(record["task_id"])
            if version not in KNOWN_VERSIONS or not record.get("dataset_id"):
                raise ValueError(tr('模型版本或数据修订无效'))
            run_root = speaker_path(project, speaker_id, "training")
            directory = contained_path(run_root, run_root / version / identifier)
            if identifier not in cache:
                run = read_json(directory / "run.json")
                state = read_json(speaker_path(project, speaker_id, "tasks") / identifier / "state.json")
                if not isinstance(run, dict) or not isinstance(state, dict):
                    raise ValueError(tr('模型运行记录格式无效'))
                cache[identifier] = run, state
            run, state = cache[identifier]
            if (run.get("state") != "succeeded" or run.get("validated") is not True
                    or run.get("task_id") != identifier or run.get("kind") != record["kind"]
                    or state.get("status") != "succeeded"
                    or state.get("task_id") != identifier or run.get("dataset_id") != record["dataset_id"]):
                raise ValueError(tr('训练任务尚未成功完成'))
            request = run.get("request", {})
            if not isinstance(request, dict):
                raise ValueError(tr('模型运行请求格式无效'))
            if (request.get("project_id") != project_id or request.get("speaker_id") != speaker_id
                    or request.get("gsv_version") != version or request.get("kind") != record["kind"]):
                raise ValueError(tr('模型运行记录归属不一致'))
            state_request = state.get("request", {})
            if (not isinstance(state_request, dict) or state_request.get("project_id") != project_id
                    or state_request.get("speaker_id") != speaker_id or state_request.get("kind") != record["kind"]
                    or state_request.get("gsv_version") != version):
                raise ValueError(tr('模型任务状态归属不一致'))
            export_root = trained_export_directory({"project_path": str(project), "speaker_id": speaker_id, "kind": record["kind"], "gsv_version": version, "task_id": identifier})
            from voicepack_backend.project_relocation import resolve_project_path
            path = contained_path(export_root, resolve_project_path(project, record["path"]))
            if (not isinstance(run.get("exports"), list) or not path.is_file()
                    or not path.stat().st_size or path not in [resolve_project_path(project, value) for value in run["exports"]]):
                raise ValueError(tr('模型导出缺失或未登记在本次运行中'))
            record.update(path=str(path), run_path=str(directory), key=model_key(record))
            epoch = re.search(r"(?:^|[-_])e(?:poch)?(\d+)(?:[-_.]|$)", path.name, re.I)
            record["epoch"] = (record["epoch"] if type(record.get("epoch")) is int
                               else int(epoch.group(1)) if epoch else 0)
            record["created_at"] = str(record.get("created_at", ""))
            choices.append(record)
        except (OSError, ValueError, KeyError, TypeError):
            rejected += 1
    choices.sort(key=lambda record: (record.get("created_at", ""), record["epoch"]), reverse=True)
    message = tr('权重加载验证通过；模型组合须经过真实合成验证。') if choices else tr('没有可选的已完成模型。')
    archived = sum(record["gsv_version"] not in VERSIONS for record in choices)
    if archived:
        message += tr(' {value_1} 项属于已移除版本，仅保留历史查看，不能执行。', value_1=archived)
    if rejected:
        message += tr(' {value_1} 项未满足完成、归属或文件检查。', value_1=rejected)
    return choices, message


from voicepack_ui.audio_processing_coordinator import (AudioExportCoordinator, free_audio_item)


def get_audio_export_coordinator():
    app = QApplication.instance()
    if not hasattr(app, "_voicepack_audio_exports"):
        app._voicepack_audio_exports = AudioExportCoordinator(app)
    return app._voicepack_audio_exports


class AudioWorkspace(QWidget):
    speaker_requested = Signal(str)
    task_submitted = Signal(str)
    settings_changed = Signal()

    def __init__(self, parent=None, *, manager=None, ensure_identity=None):
        super().__init__(parent)
        self.manager = manager or get_task_manager()
        self.ensure_identity = ensure_identity
        self.project = None
        self.project_id = self.speaker_id = ""
        self.config = None
        self.dirty = False
        self._loading = False
        self._closed = False
        self._revision = 0
        self._settings = {}
        self._models = {}
        self._task_id = ""
        self._output_signature = ()
        self._log_pending = []
        self._model_refreshes = set()
        self._current_version = "v4"
        self._v5_settings = {}
        self._v5_revision = 0
        self._result_items = []
        self._export_id = ""
        self._export_jobs = {}
        self._export_submitting = False
        self._generating = False
        self._playback_modes = {}
        self._effect_previews = {}
        self._preparation_failures = {}
        self._remedy_notified = set()
        self._profile_dirty = set()
        self._build()
        self.export_coordinator = get_audio_export_coordinator()
        self.export_coordinator.signals.progress.connect(self._export_progress)
        self.export_coordinator.signals.finished.connect(self._export_finished)
        if hasattr(self.export_coordinator.signals, 'preparation_changed'):
            self.export_coordinator.signals.preparation_changed.connect(self._preparation_changed)
            self.export_coordinator.signals.preparations_settled.connect(self._preparations_settled)
        if hasattr(self.export_coordinator.signals, 'delivery_changed'):
            self.export_coordinator.signals.delivery_changed.connect(self._delivery_changed)
        if hasattr(self.export_coordinator, 'attach_manager'):
            self.export_coordinator.attach_manager(self.manager)
        self._export_signals_connected = True
        self.manager.record_changed.connect(self._record_changed)
        self.manager.task_event.connect(self._task_event)
        self._log_timer = QTimer(self)
        self._log_timer.setInterval(100)
        self._log_timer.timeout.connect(self._flush_log)
        self._log_timer.start()

    def _build(self):
        theme.apply_style(self, PAGE_STYLE)
        outer = QVBoxLayout(self)
        outer.setContentsMargins(theme.space("xl"), theme.space("l"),
                                 theme.space("xl"), theme.space("l"))
        header = QHBoxLayout()
        self.title = QLabel(tr('音频制作'))
        self.title.setObjectName("trainingTitle")
        self.title.setWordWrap(True)
        self.title.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        self.title.setMinimumWidth(0)
        header.addWidget(self.title, 1)
        self.save_status = QLabel("")
        self.save_status.setWordWrap(True)
        self.save_status.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        header.addWidget(self.save_status)
        self.save_button = QPushButton(tr('保存音频草稿'))
        self.save_button.clicked.connect(self.save_current)
        header.addWidget(self.save_button)
        outer.addLayout(header)
        self.completion_bar = ProjectCompletionBar(self)
        outer.addWidget(self.completion_bar)
        self.completion_binding = ProjectCompletionBinding(self, bar=self.completion_bar)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QFrame.Shape.NoFrame)
        outer.addWidget(scroll, 1)
        content = QWidget()
        content.setObjectName("trainingScrollContent")
        scroll.setWidget(content)
        body = QVBoxLayout(content)
        self._body = body
        body.setContentsMargins(0, 0, theme.space("s"), theme.space("s"))
        form = QFormLayout()
        self.speaker_combo = ScrollSafeComboBox()
        self.speaker_combo.currentIndexChanged.connect(self._speaker_selected)
        form.addRow(tr('说话人'), self.speaker_combo)
        self.version_combo, self.model_source_combo = ScrollSafeComboBox(), ScrollSafeComboBox()
        for version in VERSIONS:
            self.version_combo.addItem(version, version)
        self.model_source_combo.addItem(tr('训练模型'), "finetuned")
        self.model_source_combo.addItem(tr('官方预训练模型（参考合成）'), "pretrained")
        self.version_combo.currentIndexChanged.connect(self._version_selected)
        self.model_source_combo.currentIndexChanged.connect(self._source_selected)
        form.addRow(tr('合成版本'), self.version_combo)
        form.addRow(tr('模型来源'), self.model_source_combo)
        self.sovits_combo, self.gpt_combo = ScrollSafeComboBox(), ScrollSafeComboBox()
        for combo in (self.sovits_combo, self.gpt_combo):
            combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(22)
            combo.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            combo.setMinimumWidth(0)
        self.sovits_combo.currentIndexChanged.connect(self._selection_changed)
        self.gpt_combo.currentIndexChanged.connect(self._selection_changed)
        form.addRow(tr('SoVITS 模型'), self.sovits_combo)
        form.addRow(tr('GPT 模型'), self.gpt_combo)
        self.model_status, self.pair_status = QLabel(), QLabel()
        for label in (self.model_status, self.pair_status):
            label.setWordWrap(True)
        self.refresh_button = QPushButton(tr('刷新模型'))
        self.refresh_button.clicked.connect(self.refresh_models)
        form.addRow(self.refresh_button, self.model_status)
        form.addRow(tr('模型组合'), self.pair_status)
        self.reference_cards = ReferenceCardPicker(self, manager=self.manager,
            current_values=self.settings, ensure_identity=self.ensure_identity)
        self.reference_cards.apply_requested.connect(self._apply_reference_card)
        self.reference_cards.selection_changed.connect(self._reference_selection_changed)
        self.reference_cards.busy_changed.connect(self._reference_availability_changed)
        form.addRow(self.reference_cards)
        reference = QHBoxLayout()
        self.reference_edit = QLineEdit()
        self.reference_edit.setPlaceholderText(tr('选择同一说话人的 3–10 秒参考音频'))
        self.reference_edit.textChanged.connect(self._changed)
        reference.addWidget(self.reference_edit, 1)
        self.reference_browse = QPushButton(tr('浏览…'))
        self.reference_browse.clicked.connect(self._browse_reference)
        reference.addWidget(self.reference_browse)
        form.addRow(tr('参考音频'), reference)
        self.prompt_edit, self.text_edit = QPlainTextEdit(), QPlainTextEdit()
        self.prompt_edit.setPlaceholderText(tr('参考音频中实际说出的文本；参考合成必填'))
        self.text_edit.setPlaceholderText(tr('输入需要合成的文本'))
        self.prompt_edit.setFixedHeight(88)
        self.text_edit.setFixedHeight(110)
        self.prompt_edit.textChanged.connect(self._changed)
        self.text_edit.textChanged.connect(self._changed)
        form.addRow(tr('参考文本'), self.prompt_edit)
        settings = QHBoxLayout()
        self.prompt_language, self.text_language = ScrollSafeComboBox(), ScrollSafeComboBox()
        for combo in (self.prompt_language, self.text_language):
            for label, code in ((tr('zh · 中文'), "all_zh"), (tr('en · 英语'), "en"), (tr('jp · 日语'), "all_ja")):
                combo.addItem(label, code)
            combo.currentIndexChanged.connect(self._changed)
        settings.addWidget(QLabel(tr('参考语种')))
        settings.addWidget(self.prompt_language)
        settings.addWidget(QLabel(tr('生成语种')))
        settings.addWidget(self.text_language)
        self.steps, self.seed = ScrollSafeComboBox(), ScrollSafeDoubleSpinBox()
        for count in (4, 8, 16, 32):
            self.steps.addItem(str(count), count)
        self.steps.setCurrentIndex(self.steps.findData(32))
        self.seed.setDecimals(0)
        self.seed.setRange(-1, 4294967295)
        self.seed.setValue(42)
        self.steps.currentIndexChanged.connect(self._changed)
        self.seed.valueChanged.connect(self._changed)
        form.addRow(settings)
        parameters = QHBoxLayout()
        parameters.addWidget(QLabel(tr('采样步数')))
        parameters.addWidget(self.steps)
        parameters.addWidget(QLabel(tr('随机种子')))
        parameters.addWidget(self.seed)
        self.cfg = ScrollSafeDoubleSpinBox()
        self.cfg.setRange(0, 10)
        self.cfg.setDecimals(2)
        self.cfg.setSingleStep(.1)
        self.cfg.valueChanged.connect(self._changed)
        parameters.addWidget(QLabel("CFG"))
        parameters.addWidget(self.cfg)
        parameters.addStretch()
        form.addRow(parameters)
        acceleration = QHBoxLayout()
        self.cuda_graph_check = QCheckBox("CUDA Graph")
        self.flash_check = QCheckBox("Flash Attention")
        for control in (self.cuda_graph_check, self.flash_check):
            control.setEnabled(False)
            control.setToolTip(tr('当前标准 CUDA 路径未接入该加速适配。'))
            control.toggled.connect(self._changed)
            acceleration.addWidget(control)
        acceleration.addStretch()
        form.addRow(acceleration)
        from voicepack_ui.synthesis_settings import SynthesisParameterEditor
        self.parameters_editor = SynthesisParameterEditor(manager=self.manager, ensure_identity=self.ensure_identity)
        self.parameters_editor.changed.connect(self._changed)
        self.parameters_editor.device_controls.inventory_changed.connect(self._device_updated)
        self.parameters_editor.device_controls.selection_changed.connect(self._device_updated)
        form.addRow(self.parameters_editor)
        from voicepack_ui.inference_session_controls import InferenceSessionControls
        self.session_controls = InferenceSessionControls(self, manager=self.manager,
            request_factory=self.reference_request, changed=self.settings_changed)
        form.addRow(self.session_controls)
        # Keep all original controls and connections alive; this is only a
        # presentation disclosure, not another settings store or GSV lifecycle.
        self.settings_content = QWidget(content)
        self.settings_content.setLayout(form)
        self.settings_section = SynthesisSettingsSection(self.settings_content, content)
        body.addWidget(self.settings_section)
        # The target remains directly editable even when model/reference
        # settings are collapsed. This is the original editor, not a copy.
        body.addWidget(QLabel(tr('生成文本')))
        body.addWidget(self.text_edit)
        actions = QHBoxLayout()
        self.generate_button = QPushButton(tr('加载并生成试听'))
        self.generate_button.clicked.connect(self.generate)
        self.cancel_button = QPushButton(tr('取消生成'))
        self.cancel_button.clicked.connect(self.cancel)
        self.folder_button = QPushButton(tr('打开任务目录'))
        self.folder_button.clicked.connect(self._open_folder)
        self.save_audio_button = QPushButton(tr('另存音频…'))
        self.save_audio_button.clicked.connect(self.save_audio)
        for button in (self.generate_button, self.cancel_button, self.save_audio_button, self.folder_button):
            actions.addWidget(button)
        actions.addStretch()
        body.addLayout(actions)
        self.history_combo = ScrollSafeComboBox()
        self.history_combo.currentIndexChanged.connect(self._history_selected)
        body.addWidget(QLabel(tr('生成任务历史（当前项目与说话人）')))
        body.addWidget(self.history_combo)
        self.task_status = QLabel(tr('尚无生成任务。'))
        self.task_status.setWordWrap(True)
        body.addWidget(self.task_status)
        self.task_device_summary = TaskDeviceSummaryLabel(self)
        body.addWidget(self.task_device_summary)
        self.items_table = QTableWidget(0, 4)
        self.items_table.setHorizontalHeaderLabels([tr('状态'), tr('文本'), tr('音频'), tr('失败原因')])
        self.items_table.setEditTriggers(QAbstractItemView.EditTrigger.NoEditTriggers)
        self.items_table.setSelectionBehavior(QAbstractItemView.SelectionBehavior.SelectRows)
        self.items_table.setSelectionMode(QAbstractItemView.SelectionMode.ExtendedSelection)
        self.items_table.horizontalHeader().setSectionResizeMode(QHeaderView.ResizeMode.Stretch)
        self.items_table.setMinimumHeight(140)
        self.items_table.itemSelectionChanged.connect(self._gate)
        body.addWidget(self.items_table)
        export_actions = QHBoxLayout()
        self.retry_failed_button = QPushButton(tr('重试单条生成'))
        self.retry_failed_button.clicked.connect(self.retry_failed)
        self.export_all_button = QPushButton(tr('导出全部成功项…'))
        self.export_all_button.clicked.connect(lambda: self.export_audio(False))
        self.export_selected_button = QPushButton(tr('导出选中成功项…'))
        self.export_selected_button.clicked.connect(lambda: self.export_audio(True))
        self.cancel_export_button = QPushButton(tr('取消导出'))
        self.cancel_export_button.clicked.connect(self.cancel_export)
        self.manual_export_button = QPushButton(tr('手动调整失败项…'))
        self.manual_export_button.clicked.connect(self.open_manual_export)
        self.export_settings_panel = ExportSettingsPanel(self)
        self.export_rate = self.export_settings_panel.rate  # Compatibility alias; preference is project-wide.
        self.export_settings_panel.settings_changed.connect(self._export_settings_changed)
        self.export_status = QLabel()
        self.export_status.setWordWrap(True)
        for button in (self.retry_failed_button, self.export_all_button, self.export_selected_button):
            export_actions.addWidget(button)
        body.addLayout(export_actions)
        export_settings = QHBoxLayout()
        export_settings.addWidget(self.cancel_export_button)
        export_settings.addWidget(self.manual_export_button)
        export_settings.addStretch()
        body.addWidget(self.export_settings_panel)
        body.addLayout(export_settings)
        body.addWidget(self.export_status)
        self.result_combo = ScrollSafeComboBox()
        self.result_combo.setSizeAdjustPolicy(QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
        self.result_combo.setMinimumContentsLength(22)
        self.result_combo.currentIndexChanged.connect(self._select_output)
        body.addWidget(self.result_combo)
        self.output_path = WrappingPathLabel()
        self.output_path.setWordWrap(True)
        self.output_path.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        body.addWidget(self.output_path)
        self.playback_controls = ExportPlaybackControls(self)
        self.playback_controls.retry_requested.connect(self.retry_preparation)
        self.playback_controls.source_changed.connect(self._set_playback_source)
        body.addWidget(self.playback_controls)
        self.player = AudioPlayer(ffmpeg_path=get_tool_paths().ffmpeg)
        body.addWidget(self.player)
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(1000)
        self.log.setMinimumHeight(100)
        body.addWidget(self.log)
        body.addStretch()
        self._gate()

    @staticmethod
    def language_code(value):
        return {"zh": "all_zh", "ja": "all_ja", "jp": "all_ja"}.get(value, value)

    def set_context(self, project, config, project_id, speaker_id, preferred_version="v4"):
        if not self._export_signals_connected:
            self.export_coordinator.signals.progress.connect(self._export_progress)
            self.export_coordinator.signals.finished.connect(self._export_finished)
            if hasattr(self.export_coordinator.signals, 'preparation_changed'):
                self.export_coordinator.signals.preparation_changed.connect(self._preparation_changed)
                self.export_coordinator.signals.preparations_settled.connect(self._preparations_settled)
            if hasattr(self.export_coordinator.signals, 'delivery_changed'):
                self.export_coordinator.signals.delivery_changed.connect(self._delivery_changed)
            self._export_signals_connected = True
        if self._export_id and self._export_id not in self.export_coordinator.pending:
            self._export_jobs.pop(self._export_id, None)
            self._export_id = ""
        if (self.project != Path(project).resolve() or self.speaker_id != speaker_id) and not self.reference_cards.confirm_context_change():
            raise AudioDraftError(tr('参考卡片编辑尚未关闭，未切换项目或说话人。'))
        if (self.project == Path(project).resolve() and self.speaker_id == speaker_id and not self._closed):
            self.config = config
            self._preferred_version = preferred_version
            self.title.setText(tr('{value_1} · 音频制作', value_1=config['name']))
            self.completion_binding.set_context(self.project, self.config)
            if not self.dirty:
                self._refresh_clean_draft()
            return
        if self.dirty and not self.save_current():
            raise AudioDraftError(tr('当前音频制作草稿未保存，未切换说话人。'))
        from .manual_export_support import close_manual_remedies
        close_manual_remedies(self)
        language = self.language_code(normalize_project_language(config["language"]))
        store = AudioDraftStore(project, project_id, speaker_id)
        settings, revision = store.load(language)
        v5_store = V5AudioDraftStore(project, project_id, speaker_id)
        v5_settings, v5_revision = v5_store.load(language)
        existing_models, _ = load_models(project, project_id, speaker_id)
        legacy_version = settings.get("synthesis_version", preferred_version)
        version = (v5_settings["selected_version"] if v5_store.path.exists() and v5_settings["selected_version"]
                   else legacy_version if store.path.exists() or existing_models else "v5turbo")
        if version not in KNOWN_VERSIONS:
            raise AudioDraftError(tr('已保存的合成版本未知，未自动切换版本。'))
        if self._closed:
            replacement = AudioPlayer(ffmpeg_path=get_tool_paths().ffmpeg)
            self._body.replaceWidget(self.player, replacement)
            self.player.deleteLater()
            self.player = replacement
            self._log_timer.start()
        self.player.stop()
        self._loading = True
        try:
            self.project, self.project_id, self.speaker_id = Path(project).resolve(), project_id, speaker_id
            self.config, self.store, self._settings, self._revision = config, store, settings, revision
            self.v5_store, self._v5_settings, self._v5_revision = v5_store, v5_settings, v5_revision
            self._legacy_original = copy.deepcopy(settings)
            self._v5_original = copy.deepcopy(v5_settings)
            self._current_version = version
            restore_version_choice(self.version_combo, version)
            self._preferred_version = preferred_version
            self._closed = False
            self.title.setText(tr('{value_1} · 音频制作', value_1=config['name']))
            self.speaker_combo.clear()
            for speaker in config["speakers"]:
                self.speaker_combo.addItem(speaker["name"], speaker["id"])
            self.speaker_combo.setCurrentIndex(self.speaker_combo.findData(speaker_id))
            self._load_values(self._profile_values())
            self._task_id = ""
            self._output_signature = ()
            self.result_combo.clear()
            self._log_pending.clear()
            self.log.clear()
            self.output_path.setText("")
            self.player.set_audio(None)
            self._result_items = []
            self.items_table.setRowCount(0)
            self.dirty = False
            self._profile_dirty.clear()
            self.save_status.clear()
        finally:
            self._loading = False
        self.export_settings_panel.set_context(self.project, self.config)
        self.completion_binding.set_context(self.project, self.config)
        self.refresh_models()
        self._refresh_history()
        record = self.manager.get(self._task_id)
        if record:
            self._load_log(record)
        self._display_task()

    def _profile_values(self):
        return (self._v5_settings["profiles"][self._current_version]
                if self._current_version in V5_VERSIONS else self._settings)

    def _refresh_clean_draft(self):
        """Refresh an unedited view shared with other native synthesis pages.

        A dirty form remains an optimistic-concurrency editor: its eventual
        save must either match its original revision or report a conflict.
        """
        if self.project is None or self.dirty:
            return False
        language = self.language_code(normalize_project_language(self.config["language"]))
        store = AudioDraftStore(self.project, self.project_id, self.speaker_id)
        v5_store = V5AudioDraftStore(self.project, self.project_id, self.speaker_id)
        settings, revision = store.load(language)
        v5_settings, v5_revision = v5_store.load(language)
        existing_models, _ = load_models(self.project, self.project_id, self.speaker_id)
        version = (v5_settings["selected_version"] if v5_store.path.exists() and v5_settings["selected_version"]
                   else settings.get("synthesis_version", self._preferred_version)
                   if store.path.exists() or existing_models else "v5turbo")
        if version not in KNOWN_VERSIONS:
            raise AudioDraftError(tr('已保存的合成版本不可用，未覆盖当前输入。'))
        self._loading = True
        try:
            self.store, self._settings, self._revision = store, settings, revision
            self.v5_store, self._v5_settings, self._v5_revision = v5_store, v5_settings, v5_revision
            self._legacy_original, self._v5_original = copy.deepcopy(settings), copy.deepcopy(v5_settings)
            self._current_version = version
            restore_version_choice(self.version_combo, version)
            self._load_values(self._profile_values())
            self._profile_dirty.clear()
            self.save_status.clear()
            # Model selection must come from the refreshed profile, rather
            # than a combo belonging to the previous stale view.
            self._models = {}
        finally:
            self._loading = False
        self.refresh_models()
        return True

    def _load_values(self, values):
        self.reference_edit.setText(values["ref_audio_path"])
        self.prompt_edit.setPlainText(values["prompt_text"])
        self.text_edit.setPlainText(values["text"])
        for combo, key in ((self.prompt_language, "prompt_lang"), (self.text_language, "text_lang")):
            value = self.language_code(values[key])
            index = combo.findData(value)
            if index < 0:
                combo.addItem(value, value)
                index = combo.count() - 1
            combo.setCurrentIndex(index)
        self.steps.setCurrentIndex(self.steps.findData(values["sample_steps"]))
        self.seed.setValue(values["seed"])
        self.cfg.setValue(values.get("cfg_rate", 0))
        self.cfg.setEnabled(self._current_version in V5_VERSIONS)
        self.cuda_graph_check.setChecked(values.get("use_cuda_graph", False) if self._current_version in V5_VERSIONS else False)
        self.flash_check.setChecked(values.get("use_flash_attention", False) if self._current_version in V5_VERSIONS else False)
        source = values.get("model_source", "pretrained") if self._current_version in V5_VERSIONS else "finetuned"
        self.model_source_combo.setCurrentIndex(self.model_source_combo.findData(source))
        self.model_source_combo.setEnabled(self._current_version in V5_VERSIONS)
        self.parameters_editor.set_values(values)
        self.parameters_editor.set_version(self._current_version)
        if self.project:
            self.parameters_editor.set_device_context(self.project, self.project_id, self.speaker_id, self._current_version)
        self.steps.setEnabled(self._current_version in {"v4", *V5_VERSIONS})
        self._sync_reference_cards(values)

    def _reference_selection(self):
        selected = self.reference_cards.selection()
        if not selected or not selected.get("card_id"):
            return {}
        return {"card_id": selected["card_id"], "card_revision": selected["card_revision"]}

    def _sync_reference_cards(self, values):
        if self.project is None:
            return
        selection = copy.deepcopy(values.get("reference_card_selection", {}))
        self._last_reference_selection = selection
        self.reference_cards.set_context(self.project, self.project_id, self.speaker_id,
            self._current_version, selection=selection)
        self.reference_cards.refresh_match()
        self._refresh_reference_lock()

    def _reference_selection_changed(self, _selection):
        selected = self._reference_selection()
        prior = getattr(self, "_last_reference_selection", {})
        self._last_reference_selection = copy.deepcopy(selected)
        if not self._loading and selected != prior:
            self._changed()

    def _reference_availability_changed(self):
        if not self._loading and self.project is not None and not self._closed:
            self._gate()

    def _reference_locked(self):
        return bool(self.project and any(record.request.kind == TaskKind.INFERENCE
            and record.status in ACTIVE_STATUSES for record in self.manager.records(self.project)))

    def _refresh_reference_lock(self):
        locked = self._reference_locked() or self._closed
        reason = tr('本项目生成任务尚未结束，参考设置已锁定；取消完成后恢复。') if locked else ""
        # Switching version loads a different reference draft as well, so it
        # must not become an indirect reference-edit route during generation.
        for name in ("reference_edit", "reference_browse", "prompt_edit", "prompt_language", "version_combo"):
            control = getattr(self, name, None)
            if control is not None:
                control.setEnabled(not locked)
                control.setToolTip(reason or (version_unavailable_reason(self._current_version)
                    if name == "version_combo" else ""))
        parameters = getattr(self, "parameters_editor", None)
        if parameters is not None:
            parameters.aux_edit.setEnabled(not locked)
            parameters.aux_browse.setEnabled(not locked)
            control = parameters.controls["ref_text_free"]
            from voicepack_ui.synthesis_settings import REFERENCE_FREE_VERSIONS
            control.setEnabled(not locked and self._current_version in REFERENCE_FREE_VERSIONS)
            control.setToolTip(localize_message(reason))
        self.reference_cards.set_locked(locked, reason)

    def _apply_reference_card(self, card):
        if self._closed or self._reference_locked():
            self._refresh_reference_lock()
            return
        previous = self._loading
        self._loading = True
        try:
            self.reference_edit.setText(card["ref_audio_path"])
            self.prompt_edit.setPlainText(card["prompt_text"])
            code = self.language_code(card["prompt_lang"])
            index = self.prompt_language.findData(code)
            if index < 0:
                self.prompt_language.addItem(code, code)
                index = self.prompt_language.count() - 1
            self.prompt_language.setCurrentIndex(index)
            self._last_reference_selection = self._reference_selection()
        finally:
            self._loading = previous
        self.reference_cards.refresh_match()
        if not previous:
            self._changed()

    def _collect_values(self):
        values = self.settings()
        if self._current_version in V5_VERSIONS:
            self._v5_settings["profiles"][self._current_version] = values
            self._v5_settings["selected_version"] = self._current_version
        else:
            self._v5_settings["selected_version"] = ""
            if self._current_version in self._profile_dirty:
                self._settings = values
                self._settings["synthesis_version"] = self._current_version

    def _version_selected(self, *_):
        if self._loading or not self.project:
            return
        # A restored/removed combo item can emit -1 during a UI refresh. It
        # must not replace the current draft with a None/retired selection.
        if self.version_combo.currentData() not in VERSIONS:
            restore_version_choice(self.version_combo, self._current_version)
            return
        if self._reference_locked():
            previous = self._loading
            self._loading = True
            try:
                self.version_combo.setCurrentIndex(self.version_combo.findData(self._current_version))
            finally:
                self._loading = previous
            self._refresh_reference_lock()
            return
        self._collect_values()
        self._current_version = self.version_combo.currentData()
        restore_version_choice(self.version_combo, self._current_version)
        self._loading = True
        try:
            self._load_values(self._profile_values())
        finally:
            self._loading = False
        self.dirty = True
        self.save_status.setText(tr('未保存'))
        self.refresh_models()

    def _source_selected(self, *_):
        if not self._loading:
            self._changed()
            self.refresh_models()

    def _speaker_selected(self, *_):
        if not self._loading and self.speaker_combo.currentData() != self.speaker_id:
            self.speaker_requested.emit(self.speaker_combo.currentData())
            # The owning workspace accepts or rejects the change after saving.
            self._loading = True
            self.speaker_combo.setCurrentIndex(self.speaker_combo.findData(self.speaker_id))
            self._loading = False

    def settings(self):
        return {**copy.deepcopy(self._profile_values() if self.project else self._settings), **self.parameters_editor.values(), "sovits_model": self.sovits_combo.currentData() or "",
            "gpt_model": self.gpt_combo.currentData() or "", "ref_audio_path": self.reference_edit.text().strip(),
            "prompt_text": self.prompt_edit.toPlainText(), "text": self.text_edit.toPlainText(),
            "prompt_lang": self.prompt_language.currentData(), "text_lang": self.text_language.currentData(),
            "sample_steps": self.steps.currentData(), "seed": int(self.seed.value()),
            "cfg_rate": self.cfg.value(), "model_source": self.model_source_combo.currentData(),
            # Keep legacy batch text in the profile as user data, while no
            # current UI setting can reactivate the discontinued workflow.
            "batch_enabled": False,
            "use_cuda_graph": self.cuda_graph_check.isChecked(),
            "use_flash_attention": self.flash_check.isChecked(),
            "reference_card_selection": self._reference_selection()}

    def save_current(self):
        if self.project is None:
            return True
        export_panel = getattr(self, "export_settings_panel", None)
        if export_panel is not None and not export_panel.flush():
            return False
        try:
            self.parameters_editor.device_controls.save_preferences()
            if not self.dirty and (self.store.path.exists() or self.v5_store.path.exists()):
                self._refresh_clean_draft()
                self.save_status.setText(tr('已同步保存的设置'))
                return True
            if self.ensure_identity is not None:
                self.ensure_identity()
            self._collect_values()
            if self._settings != self._legacy_original or (self._current_version not in V5_VERSIONS and not self.store.path.exists()):
                self._revision = self.store.save(self._settings, self._revision)
                self._legacy_original = copy.deepcopy(self._settings)
            if self._v5_settings != self._v5_original or self._current_version in V5_VERSIONS and not self.v5_store.path.exists():
                self._v5_revision = self.v5_store.save(self._v5_settings, self._v5_revision)
                self._v5_original = copy.deepcopy(self._v5_settings)
        except (OSError, ValueError) as exc:
            warning_box(self, "音频草稿未保存", str(exc), "点顶部「保存音频草稿」再试一次。")
            return False
        self.dirty = False
        self._profile_dirty.clear()
        self.save_status.setText(tr('已保存'))
        return True

    def _changed(self, *_):
        if not self._loading:
            self.reference_cards.refresh_match()
            self.dirty = True
            if self.project:
                self._profile_dirty.add(self._current_version)
            self.save_status.setText(tr('未保存'))
            self._gate()

    def _selection_changed(self, *_):
        self._changed()
        self._pair_status()

    def _device_updated(self):
        self.parameters_editor._refresh_device_precision()
        self._refresh_acceleration()
        self._gate()

    def refresh_models(self):
        if self.project is None:
            return
        selections = self.settings() if self._models else self._profile_values()
        self._loading = True
        try:
            records, message = load_models(self.project, self.project_id, self.speaker_id)
            self._models = {record["key"]: record for record in records}
            self.model_status.setText(localize_message(message))
            for kind, combo, key in (("sovits_train", self.sovits_combo, "sovits_model"),
                                     ("gpt_train", self.gpt_combo, "gpt_model")):
                selected = selections.get(key, "")
                combo.clear()
                combo.addItem(tr('请选择已验证模型'), "")
                filtered = [record for record in records if record["kind"] == kind and record["gsv_version"] == self._current_version]
                filtered.sort(key=lambda item: (item["gsv_version"] == self._preferred_version,
                                               item["epoch"], item.get("created_at", "")), reverse=True)
                for record in filtered:
                    epoch = tr('第 {value_1} 轮 · ', value_1=record['epoch']) if record["epoch"] else ""
                    combo.addItem(f"{record['gsv_version']} · {epoch}{Path(record['path']).name}", record["key"])
                    combo.setItemData(combo.count() - 1, record["path"], Qt.ItemDataRole.ToolTipRole)
                index = combo.findData(selected) if selected else (1 if filtered else 0)
                if index < 0:
                    combo.addItem(tr('已保存模型当前不可用，请重新选择'), selected)
                    index = combo.count() - 1
                combo.setCurrentIndex(index)
        except (OSError, ValueError) as exc:
            self._models = {}
            self.model_status.setText(str(exc))
            self.sovits_combo.clear()
            self.gpt_combo.clear()
        finally:
            self._loading = False
        self._refresh_acceleration()
        self._pair_status()
        self._gate()

    def _refresh_acceleration(self):
        self.acceleration_report = acceleration_capabilities(self._current_version, get_tool_paths().gsv_root)
        for key, control in (("use_cuda_graph", self.cuda_graph_check), ("use_flash_attention", self.flash_check)):
            data = self.acceleration_report[key]
            blocker = QSignalBlocker(control)
            cpu = self.parameters_editor.device_controls.effective_cpu()
            control.setEnabled(data["requestable"] and not self._closed and not cpu)
            control.setToolTip(tr('CPU任务不使用CUDA加速；已保存的CUDA加速偏好保留。') if cpu else localize_message(data["reason"]))
            if not data["requestable"]:
                control.setChecked(False)
            del blocker

    def _pretrained(self):
        if self._current_version not in V5_VERSIONS or self.model_source_combo.currentData() != "pretrained":
            return None, ""
        paths = pretrained_paths(self._current_version, get_tool_paths().gsv_root)
        bundle = resolve_bundle(self._current_version, get_tool_paths().gsv_root)
        required = [bundle.runtime_python, bundle.source_root / "GPT_SoVITS/TTS_infer_pack/TTS.py"]
        required.extend(Path(paths[key]) for key in ("sovits_export", "gpt_export", "vocoder_path", "bert_path", "ssl_path"))
        missing = [str(path) for path in required if not path.exists() or path.is_file() and not path.stat().st_size]
        reasons = [tr('缺少 V5 组件：\n{value_1}', value_1='\n'.join(missing))] if missing else []
        manifest = bundle.source_root / "component_manifest.json"
        try:
            data = read_json(manifest)
            if (data.get("bundle_id") != V5_BUNDLE or data.get("status") != "runtime_installed"
                    or not isinstance(data.get("runtime"), dict)):
                reasons.append(tr('V5 运行依赖尚未安装完成：{value_1}', value_1=str(manifest)))
        except (OSError, ValueError, AttributeError):
            reasons.append(tr('缺少有效的 V5 运行组件记录：{value_1}', value_1=str(manifest)))
        return paths, "\n".join(reasons)

    def selected_models(self):
        if self._current_version in V5_VERSIONS and self.model_source_combo.currentData() == "pretrained":
            return None
        sovits = self._models.get(self.sovits_combo.currentData())
        gpt = self._models.get(self.gpt_combo.currentData())
        if not sovits or not gpt:
            return None
        if sovits["gsv_version"] != gpt["gsv_version"] or sovits["dataset_id"] != gpt["dataset_id"]:
            return None
        return sovits, gpt

    def _pair_status(self):
        retired_reason = version_unavailable_reason(self._current_version)
        if retired_reason:
            self.model_status.setText(tr('历史模型记录保留；本版本不再提供执行入口。'))
            self.pair_status.setText(retired_reason)
            return
        paths, reason = self._pretrained()
        pretrained = paths is not None
        self.sovits_combo.setEnabled(not pretrained)
        self.gpt_combo.setEnabled(not pretrained)
        if pretrained:
            for combo, key in ((self.sovits_combo, "sovits_export"), (self.gpt_combo, "gpt_export")):
                index = combo.currentIndex()
                if index < 0:
                    combo.addItem("", "")
                    index = 0
                # Keep the finetuned model key as item data. Only its readonly
                # presentation changes; refresh_models restores its real label.
                combo.setItemText(index, tr('官方 · {value_1}', value_1=Path(paths[key]).name))
                combo.setItemData(index, paths[key], Qt.ItemDataRole.ToolTipRole)
            self.model_status.setText(reason or tr('官方预训练文件已部署；由任务检查 SHA、加载和实际合成。'))
            usable = False
            path = speaker_path(self.project, self.speaker_id, "models") / "pairs.json" if self.project else None
            try:
                data = read_json(path) if path and path.is_file() else {}
                usable = any(row.get("project_id") == self.project_id and row.get("speaker_id") == self.speaker_id
                    and row.get("gsv_version") == self._current_version and row.get("model_source") == "pretrained"
                    and row.get("backend_bundle_id") == V5_BUNDLE and row.get("status") == "usable"
                    and row.get("verified_synthesis") is True and row.get("sovits_export") == paths["sovits_export"]
                    and row.get("gpt_export") == paths["gpt_export"] and self._pair_task_completed(row)
                    for row in data.get("records", []) if isinstance(row, dict))
            except (OSError, ValueError, KeyError, TypeError):
                pass
            self.pair_status.setText(tr('官方预训练组合已通过真实合成验证，可使用。') if usable and not reason else
                tr('官方参考合成；尚未验证本次参考音频与合成设置。'))
            return
        selected = self.selected_models()
        if not selected:
            self.pair_status.setText(tr('请选择同版本、同数据集的 SoVITS 和 GPT 模型。'))
            return
        sovits, gpt = selected
        usable = False
        path = speaker_path(self.project, self.speaker_id, "models") / "pairs.json"
        try:
            data = read_json(path) if path.is_file() else {}
            if not isinstance(data, dict) or not isinstance(data.get("records", []), list):
                raise ValueError(tr('模型组合记录格式无效'))
            usable = any(row.get("project_id") == self.project_id and row.get("speaker_id") == self.speaker_id
                and row.get("gsv_version") == sovits["gsv_version"]
                and row.get("dataset_id") == sovits["dataset_id"]
                and row.get("sovits_sha256") == sovits["sha256"] and row.get("gpt_sha256") == gpt["sha256"]
                and row.get("status") == "usable" and row.get("verified_synthesis") is True
                and self._pair_task_completed(row)
                for row in data.get("records", []) if isinstance(row, dict))
        except (OSError, ValueError, TypeError):
            pass
        self.pair_status.setText(tr('模型组合已通过真实合成验证，可使用。') if usable else
                                 tr('两项权重已验证可加载；组合等待真实合成验证。'))

    def _pair_task_completed(self, row):
        identifier = safe_id(row.get("task_id") or row.get("validation_task_id", ""))
        record = self.manager.get(identifier)
        if record is not None:
            return (record.status == TaskStatus.SUCCEEDED and record.request.kind == TaskKind.INFERENCE
                and record.request.project_id == self.project_id and record.request.speaker_id == self.speaker_id)
        state_path = contained_path(self.project, speaker_path(self.project, self.speaker_id, "tasks") / identifier / "state.json")
        state = read_json(state_path)
        if not isinstance(state, dict) or not isinstance(state.get("request"), dict):
            return False
        request = state.get("request", {})
        return (state.get("task_id") == identifier and state.get("status") == "succeeded"
            and request.get("kind") == "inference" and request.get("project_id") == self.project_id
            and request.get("speaker_id") == self.speaker_id)

    def _gate(self):
        self._refresh_reference_lock()
        active = self.project is not None and any(record.request.kind == TaskKind.INFERENCE
            and record.status in ACTIVE_STATUSES for record in self.manager.records(self.project, self.speaker_id))
        paths, reason = self._pretrained()
        reason = (version_unavailable_reason(self._current_version) or self.reference_cards.ready_reason()
                  or self.parameters_editor.device_controls.gate_reason() or reason)
        available = not reason if paths is not None else bool(self.selected_models())
        self.generate_button.setEnabled(available and not reason and not active and not self._closed)
        self.generate_button.setToolTip(tr('本说话人已有生成任务，完成后可再次生成。') if active else
            reason or tr('加载所选模型，生成并验证真实 WAV；不自动切换底模。'))
        record = self.manager.get(self._task_id) if self._task_id else None
        self.cancel_button.setEnabled(bool(record and record.status in ACTIVE_STATUSES))
        self.folder_button.setEnabled(record is not None)
        self.save_audio_button.setEnabled(bool(self.result_combo.currentData()) and not self._closed)
        retryable = (self._can_retry_single(record) and record.request.gsv_version in VERSIONS
            and callable(getattr(self.manager, "retry_failed_inference", None) or getattr(self.manager, "retry_failed", None)))
        self.retry_failed_button.setEnabled(retryable and not active and not self._closed)
        self.retry_failed_button.setToolTip(tr('历史多条任务不再提供批量重试；请将需要重做的台词填入生成文本，逐条生成。')
            if record and not self._is_single_request(record) else tr('只重试这一次单条生成的冻结请求。'))
        verified = self._playable_record(record)
        successful = verified and bool(self._output_signature)
        self.export_all_button.setEnabled(successful and not self._export_id and not self._export_submitting and not self._closed)
        selected_rows = {index.row() for index in self.items_table.selectedIndexes()}
        playable_paths = {path for path, _ in self._output_signature}
        self.export_selected_button.setEnabled(verified and not self._export_id and not self._closed and
            any(self._result_items[row].get("status") == "succeeded" and self._result_items[row].get("audio_path") in playable_paths
                for row in selected_rows if row < len(self._result_items)))
        self.cancel_export_button.setEnabled(bool(self._export_id) and not self._closed)
        self.settings_changed.emit()

    def _browse_reference(self):
        if self._reference_locked():
            return
        path, _ = QFileDialog.getOpenFileName(self, tr('选择参考音频'), self.reference_edit.text(),
            tr('音频 (*.wav *.flac *.mp3 *.m4a *.ogg *.opus);;所有文件 (*)'))
        if path:
            self.reference_edit.setText(path)

    def reference_request(self):
        """Describe real models/reference without making a generation task.

        A prewarm may have no target text. It never invents a sentence, submits
        a TaskRecord or writes an inference inventory. Actual generation adds
        its independently frozen target below (or in the air settings host).
        """
        if self.project is None or self._closed:
            raise AudioDraftError(tr('尚未选择项目与说话人。'))
        require_supported_version(self._current_version)
        if self.reference_cards.ready_reason():
            raise AudioDraftError(self.reference_cards.ready_reason())
        device_reason = self.parameters_editor.device_controls.gate_reason()
        if device_reason:
            raise AudioDraftError(device_reason)
        selected = self.selected_models()
        pretrained, reason = self._pretrained()
        if reason:
            raise AudioDraftError(reason)
        if not selected and pretrained is None:
            raise AudioDraftError(tr('请选择同版本、同数据集且已验证可加载的模型。'))
        values = self.settings()
        reference = Path(values["ref_audio_path"])
        if not values["ref_audio_path"] or not reference.is_file():
            raise AudioDraftError(tr('请选择存在的 3–10 秒参考音频。'))
        validate_synthesis_settings(values)
        from voicepack_ui.synthesis_settings import REFERENCE_FREE_VERSIONS
        if values["ref_text_free"] and self._current_version not in REFERENCE_FREE_VERSIONS:
            raise AudioDraftError(tr('该版本不支持无参考文本模式。'))
        if not values["ref_text_free"] and not values["prompt_text"].strip():
            raise AudioDraftError(tr('请填写参考音频实际文本。'))
        missing = [path for path in values["aux_ref_audio_paths"] if not Path(path).is_file()]
        if missing:
            raise AudioDraftError(tr('辅助参考音频不存在：{value_1}', value_1='、'.join(missing)))
        if pretrained is not None:
            sovits, gpt = {"path": pretrained["sovits_export"], "run_path": "", "dataset_id": "", "gsv_version": self._current_version}, {"path": pretrained["gpt_export"], "run_path": ""}
        else:
            sovits, gpt = selected
        parameters = request_parameters(values, self._current_version)
        parameters["text"] = values.get("text", "").strip()
        card_source = self.reference_cards.snapshot()
        # CPUFast 只在“CPU 设备 + v2ProPlus”这一组门成立时才被请求。勾选偏好留在
        # 草稿里；设备或版本改变后门不再成立，请求即回到原后端（这是用户可见的
        # 选择状态，不是错误回退），后台能力门仍由 request_bundle 严格裁决。
        cpufast_active = (bool(values.get("cpufast")) and self._current_version in CPUFAST_VERSIONS
                          and self.parameters_editor.device_controls.effective_cpu())
        backend_bundle_id = (CPUFAST_BUNDLE if cpufast_active
                             else V5_BUNDLE if self._current_version in V5_VERSIONS else LEGACY_BUNDLE)
        return TaskRequest(TaskKind.INFERENCE, self.project_id, self.project, self.speaker_id,
            sovits.get("gsv_version", self._current_version), {"gsv_root": str(get_tool_paths().gsv_root),
                "sovits_export": sovits["path"], "gpt_export": gpt["path"],
                "sovits_run": sovits["run_path"], "gpt_run": gpt["run_path"],
                "ref_audio_path": str(reference.resolve()),
                **({"reference_card": card_source} if card_source else {})},
            parameters, dataset_id=sovits["dataset_id"],
            backend_bundle_id=backend_bundle_id)

    def request(self):
        if self._reference_locked():
            raise AudioDraftError(tr('本项目生成任务尚未结束，不能更换参考或重复提交。'))
        request = self.reference_request()
        if not request.parameters["text"]:
            raise AudioDraftError(tr('请填写需要合成的文本。'))
        return request

    def generate(self):
        if self._generating:
            return
        self._generating = True
        try:
            request = self.request()
            if not self.save_current():
                return
            request = replace(request, postprocess_settings=self.export_settings_panel.snapshot())
            self._task_id = self.manager.submit(request)
            self.session_controls.generation_started()
            self.log.clear()
            self._log_pending.clear()
            self._output_signature = ()
            self.result_combo.clear()
            self.output_path.setText("")
            self.player.set_audio(None)
            self.task_submitted.emit(self._task_id)
            self._refresh_history()
            self._display_task()
        except (OSError, ValueError, RuntimeError) as exc:
            warning_box(self, "生成未提交", str(exc), "补上「生成文本」再点加载并生成试听。")
        finally:
            self._generating = False

    def cancel(self):
        if self._task_id:
            self.manager.cancel(self._task_id)

    def _record_changed(self, identifier):
        if not self._closed:
            self._refresh_reference_lock()
        record = self.manager.get(identifier)
        if (self._closed or record is None or self.project is None
                or record.request.project_path.resolve() != self.project or record.request.speaker_id != self.speaker_id):
            return
        if record.request.kind in {TaskKind.SOVITS_TRAIN, TaskKind.GPT_TRAIN}:
            if record.status not in ACTIVE_STATUSES and (identifier, record.status) not in self._model_refreshes:
                self._model_refreshes.add((identifier, record.status))
                self.refresh_models()
        elif record.request.kind == TaskKind.INFERENCE:
            if not self._task_id:
                self._task_id = identifier
            self._refresh_history()
            if identifier == self._task_id:
                self._display_task()

    def _refresh_history(self):
        if not self.project:
            return
        records = [record for record in self.manager.records(self.project, self.speaker_id)
                   if record.request.kind == TaskKind.INFERENCE and record.request.project_id == self.project_id]
        blocker = QSignalBlocker(self.history_combo)
        self.history_combo.clear()
        for record in records:
            source = tr('预训练') if record.request.parameters.get("model_source") == "pretrained" else tr('训练模型')
            status_label = {
                "queued": tr("排队中"), "preflighting": tr("检查输入"),
                "running": tr("生成中"), "cancelling": tr("正在取消"),
                "succeeded": tr("生成完成"), "partial": tr("部分完成"),
                "failed": tr("生成失败"), "cancelled": tr("已取消"),
                "interrupted": tr("已中断"), "paused": tr("已暂停"),
            }.get(record.status.value, record.status.value)
            self.history_combo.addItem(f"{record.request.gsv_version} · {source} · {status_label} · {record.task_id[:10]}", record.task_id)
        index = self.history_combo.findData(self._task_id)
        if index < 0 and records:
            self._task_id = records[0].task_id
            index = 0
        self.history_combo.setCurrentIndex(index)
        del blocker

    def _history_selected(self, *_):
        if self._loading:
            return
        identifier = self.history_combo.currentData()
        if identifier and identifier != self._task_id:
            self._task_id = identifier
            self._clear_outputs()
            self._log_pending.clear()
            self.log.clear()
            self._load_log(self.manager.get(identifier))
            self._display_task()

    def retry_failed(self):
        try:
            if self._closed or not self.project or not self._task_id:
                return
            if self._reference_locked():
                raise AudioDraftError(tr('本项目生成任务尚未结束，完成或取消后才能重试单条生成。'))
            original = self.manager.get(self._task_id)
            if (not original or original.request.speaker_id != self.speaker_id
                    or original.request.project_id != self.project_id
                    or original.request.project_path.resolve() != self.project):
                raise AudioDraftError(tr('任务归属已改变，无法重试。'))
            if not self._can_retry_single(original):
                raise AudioDraftError(tr('这里只能重试单条生成。历史多条任务请把需要重做的台词填入生成文本，逐条生成。'))
            retry = getattr(self.manager, "retry_failed_inference", None) or getattr(self.manager, "retry_failed", None)
            if not callable(retry):
                raise AudioDraftError(tr('当前任务视图为只读，不能重试。'))
            self._task_id = retry(self._task_id)
            self._refresh_history()
            self._display_task()
            self.task_submitted.emit(self._task_id)
        except (OSError, ValueError, RuntimeError) as exc:
            warning_box(self, "失败项未重试", str(exc), "在「生成任务历史」选单条任务后点重试。")

    def _selected_export_items(self, selected_only=False):
        playable_paths = {path for path, _ in self._output_signature}
        selected_rows = {index.row() for index in self.items_table.selectedIndexes()}
        items = []
        for index, item in enumerate(self._result_items, 1):
            if (item.get("status") != "succeeded" or item.get("audio_path") not in playable_paths
                    or selected_only and index - 1 not in selected_rows):
                continue
            items.append({**copy.deepcopy(item), "filename": item.get("filename") or f"{index:04d}.wav"})
        return items

    def _start_export(self, items, *, destination=None, delivery_settings_override=None):
        record = self.manager.get(self._task_id)
        if not self.project or self._export_id or self._export_submitting or not self._playable_record(record) or not items:
            return
        self._export_submitting = True
        project, project_id, speaker_id, config = self.project, self.project_id, self.speaker_id, copy.deepcopy(self.config)
        try:
            protected = reference_protected_paths(record.request, self.settings())
            settings = self.export_settings_panel.snapshot()
            if delivery_settings_override:
                settings.update(copy.deepcopy(delivery_settings_override))
            for item in items:
                self._load_track(item)
            blocked = []
            blocked = [item for item in items if (self._prepared_record(item) or {}).get('state') != 'ready']
            if blocked:
                blocked_ids = {item['item_id'] for item in blocked}
                items = [item for item in items if item['item_id'] not in blocked_ids]
                if not items:
                    details = blocked_track_summary([self._prepared_record(item) for item in blocked])
                    self.export_status.setText(tr('{value_1} 项音轨尚未就绪（{value_2}）；请检查生成任务或手动确认后再导出。', value_1=len(blocked), value_2=details))
                    return
            prepared_records = {item['item_id']: copy.deepcopy(self._prepared_record(item)) for item in items}
            if self.project != project or self.speaker_id != speaker_id:
                return
            if destination is None:
                destination = export_directory(project, config, settings, language=record.request.parameters.get("text_lang") or config["language"], task_id=record.task_id)
            expected, replace = confirm_export_targets(self, destination, items)
            if expected is None or self.project != project or self.speaker_id != speaker_id:
                return
            arguments = dict(operation='publish', items=items, destination=str(destination), project_path=str(project),
                project_id=project_id, speaker_id=speaker_id, task_id=record.task_id,
                settings=settings, preview=False, replace_existing=replace, expected_targets=expected,
                track_records=prepared_records,
                ffmpeg_path=str(get_tool_paths().export_ffmpeg),
                protected_paths=protected)
            identifier = self.export_coordinator.start(arguments)
            self._export_id = identifier
            self._export_jobs[identifier] = {"project": project,
                "speaker_id": speaker_id, "task_id": record.task_id, "settings": settings, "items": items,
                'not_ready': blocked, 'destination': destination}
            self.export_status.setText(tr('正在导出到 {value_1}…{value_2}', value_1=destination, value_2=tr(' · 未就绪 {value_1} 项未发布', value_1=len(blocked)) if blocked else ''))
            if blocked:
                self.export_status.setToolTip(tr('未就绪：\n{value_1}', value_1='\n'.join((item.get('filename', item['item_id']) + ' · ' + preparation_message(self._prepared_record(item)) for item in blocked))))
            self._gate()
        except (ValueError, OSError) as exc:
            self.export_status.setText(tr('无法处理导出：{value_1}', value_1=localize_message(str(exc))))
        finally:
            self._export_submitting = False
            self._gate()

    def export_audio(self, selected_only=False, destination=None):
        self._start_export(self._selected_export_items(selected_only), destination=destination)

    def retry_preparation(self):
        item = self._current_output_item()
        if item:
            track = self._prepared_record(item) or {}
            if track.get('track_id') or track.get('base_id') or track.get('locked_track'):
                self.export_status.setText(tr('已保存音轨不能重新执行处理；请检查文件或重新生成。'))
                return
            retry = getattr(self.export_coordinator, 'retry_preparation', None)
            if callable(retry) and not self.export_settings_panel.dirty and not self._export_id:
                retry(project_path=self.project, project_id=self.project_id, item=item,
                    settings=self.export_settings_panel.values(), speaker_id=self.speaker_id, task_id=self._task_id)

    @Slot(str, int, int)
    def _export_progress(self, identifier, done, total):
        job = self._export_jobs.get(identifier, {})
        if identifier == self._export_id and not self._closed and job.get("project") == self.project and job.get("speaker_id") == self.speaker_id:
            self.export_status.setText(tr('导出 {value_1}/{value_2}…', value_1=done, value_2=total))

    def cancel_export(self):
        cancellation = self.export_coordinator.pending.get(self._export_id)
        if cancellation:
            cancellation.set()
            self.export_status.setText(tr('正在取消；已验证成功项保留，未完成项不会发布。'))

    @Slot(str, object, str)
    def _export_finished(self, identifier, result, error):
        job = self._export_jobs.pop(identifier, None)
        if identifier != self._export_id:
            return
        self._export_id = ""
        self._gate()
        if self.project:
            settled_project = str(self.project)
            QTimer.singleShot(0, lambda: self._preparations_settled(settled_project) if not self._closed else None)
        if (not job or job["project"] != self.project or job["speaker_id"] != self.speaker_id
                or job.get("task_id") != self._task_id or self._closed):
            return
        if error:
            self.export_status.setText(tr('音频处理失败：{value_1}', value_1=localize_message(error)))
            peak_failure = next((entry for entry in (result or {}).get('failures', [])
                if entry.get('category') == 'track_peak_exceeded' or entry.get('code') == 'track_peak_exceeded'), None)
            if peak_failure and not (result or {}).get('cancelled'):
                project, speaker, task_id = self.project, self.speaker_id, self._task_id
                QTimer.singleShot(0, lambda: self._handle_track_peak_failure(peak_failure, job)
                    if not self._closed and (self.project, self.speaker_id, self._task_id) == (project, speaker, task_id) else None)
        else:
            failures = result.get("failures", [])
            self.export_status.setText(tr('导出成功 {value_1} 条，失败 {value_2} 条{value_3}{value_4}。{value_5}', value_1=len(result.get('items', [])), value_2=len(failures), value_3=tr('，未就绪 {value_1} 条未发布', value_1=len(job['not_ready'])) if job.get('not_ready') else '', value_4=tr('，已取消') if result.get('cancelled') else '', value_5=str(result.get('destination', ''))))
            if failures:
                errors = "\n".join(str(row.get("error", "")) for row in failures)
                self.export_status.setToolTip(errors)
                self.export_status.setText(self.export_status.text() + "\n" + errors[:650])
            if result.get("warnings"):
                warnings = "\n".join(str(row.get("error", "")) for row in result["warnings"])
                self.export_status.setText(tr('{value_1}\n文件已验证成功，记录提示：{value_2}', value_1=self.export_status.text(), value_2=warnings[:400]))
                self.export_status.setToolTip(self.export_status.toolTip() + "\n" + warnings)
            for output in result.get("items", []):
                item = next((row for row in job["items"] if row["item_id"] == output.get("item_id")), None)
                current = next((row for row in self._result_items if row["item_id"] == output.get("item_id")), None)
                if not item or not current or current.get("sha256") != item.get("sha256"):
                    continue
                key = item_export_key(item, job["speaker_id"], job["task_id"])
                self._playback_modes[key] = "prepared"
            self._select_output()
            remedies = [entry for entry in failures if entry.get("remediable") and entry.get("failure_id")]
            peak_failure = next((entry for entry in failures if entry.get('category') == 'track_peak_exceeded'
                or entry.get('code') == 'track_peak_exceeded'), None)
            if peak_failure and not result.get('cancelled'):
                project, speaker, task_id = self.project, self.speaker_id, self._task_id
                QTimer.singleShot(0, lambda: self._handle_track_peak_failure(peak_failure, job)
                    if not self._closed and (self.project, self.speaker_id, self._task_id) == (project, speaker, task_id) else None)
            if remedies and not result.get("cancelled"):
                project, speaker, task_id = self.project, self.speaker_id, self._task_id
                QTimer.singleShot(0, lambda: self.open_manual_export(remedies)
                    if not self._closed and (self.project, self.speaker_id, self._task_id) == (project, speaker, task_id) else None)
        self._refresh_output_statuses()
        self._gate()

    def _handle_track_peak_failure(self, failure, job):
        action = choose_track_peak_action(self, failure)
        if action == 'adjust':
            self.export_settings_panel.toggle.setChecked(True)
            self.export_settings_panel.rate.setFocus()
        elif action == 'native':
            item = next((entry for entry in self._result_items if entry['item_id'] == failure.get('item_id')), None)
            specification = failure.get('native_specification') or {}
            if item and specification.get('sample_rate') and specification.get('channels'):
                self._start_export([item], destination=job.get('destination'), delivery_settings_override={
                    'sample_rate': None, 'channels': specification['channels'],
                    'format': 'wav', 'encoding': specification.get('encoding', 'pcm_s16le')})

    def open_manual_export(self, failures=None):
        # QPushButton's clicked(bool) is not a failure list.
        if isinstance(failures, bool):
            failures = None
        if self._export_id:
            self.export_status.setText(tr('请等待当前导出结束，再手动调整失败项。'))
            return
        from .manual_export_support import open_manual_remedies
        open_manual_remedies(self, coordinator=self.export_coordinator, settings_panel=self.export_settings_panel,
            exported=self._manual_exported, failures=failures, purpose='prepare')

    def _manual_exported(self, record):
        if (self._closed or record.get("project_id") != self.project_id
                or record.get("speaker_id") != self.speaker_id or record.get("task_id") != self._task_id):
            return
        item = next((row for row in self._result_items if row["item_id"] == record.get("item_id")), None)
        if not item:
            return
        if not track_record_is_current(record, item):
            self.export_status.setText(tr('手动导出已保存，但当前编辑已变化，导出版本待更新。'))
            return
        self._playback_modes[item_export_key(item, self.speaker_id, self._task_id)] = "prepared"
        self.export_status.setText(tr('{value_1} · {value_2}', value_1=tr('音轨已就绪 · 尚未导出') if record.get('preparation_id') else record.get('export_label', tr('手动导出成功')), value_2=record['audio_path']))
        self._select_output()

    def _current_output_item(self):
        path = self.result_combo.currentData()
        return next((row for row in self._result_items if row.get("audio_path") == path), None)

    def _set_playback_source(self, mode):
        item = self._current_output_item()
        if item:
            self._playback_modes[item_export_key(item, self.speaker_id, self._task_id)] = normalize_playback_mode(mode)
            self._select_output()

    def _export_settings_changed(self, *_):
        if hasattr(self, 'completion_binding'):
            self.completion_binding.refresh()
        if hasattr(self, "playback_controls") and self.project and not self._loading:
            self._select_output()

    def _prepared_record(self, item):
        lookup = getattr(self.export_coordinator, 'preparation_record', None)
        scoped = dict(item, speaker_id=item.get('speaker_id') or self.speaker_id, task_id=item.get('task_id') or self._task_id)
        return lookup(self.project, scoped, self.export_settings_panel.values()) if callable(lookup) else None

    def _load_track(self, item):
        load = getattr(self.export_coordinator, 'load_track', None)
        if not callable(load) or not self.project or self._closed:
            return ''
        return load(project_path=self.project, project_id=self.project_id, item=copy.deepcopy(item),
            settings=self.export_settings_panel.values(), speaker_id=self.speaker_id, task_id=self._task_id)

    def _prepare_preview(self, item):
        prepare = getattr(self.export_coordinator, 'prepare_delivery', None)
        if (not callable(prepare) or self.export_settings_panel.dirty or
                (self._prepared_record(item) or {}).get('state') != 'ready'):
            return ''
        return prepare(project_path=self.project, project_id=self.project_id, item=copy.deepcopy(item),
            settings=self.export_settings_panel.values(), speaker_id=self.speaker_id, task_id=self._task_id)

    def _delivery_changed(self, project, key, record):
        if self._closed or not self.project or Path(project).resolve() != self.project:
            return
        item = self._current_output_item()
        if item and item_export_key(item, self.speaker_id, self._task_id) == key:
            self._select_output()

    def _preparation_changed(self, project, key, record):
        if self._closed or not self.project or Path(project).resolve() != self.project:
            return
        item = next((item for item in self._result_items if item_export_key(item, self.speaker_id, self._task_id) == key), None)
        if item is None:
            return
        if record.get('state') == 'ready':
            self._playback_modes[key] = normalize_playback_mode(self._playback_modes.get(key))
        selected = self._current_output_item()
        if selected and selected.get('item_id') == item.get('item_id'):
            self._select_output()
        if record.get('state') in ('needs_manual', 'error'):
            self.export_status.setText(preparation_message(record))
        failure = record.get('failure') or {}
        if failure.get('remediable') and failure.get('failure_id'):
            self._preparation_failures[failure['failure_id']] = copy.deepcopy(failure)
        self._refresh_output_statuses([item])

    def _refresh_output_statuses(self, items=None):
        """Derive row publication state from current track and saved delivery.

        A ready preparation is not a publication. Reuse the same identity checks
        as playback, independently of the selected audition mode, without
        preparing audio, changing that mode or starting playback.
        """
        for item in self._result_items if items is None else items:
            if item.get('status') != 'succeeded':
                continue
            index = self._result_items.index(item)
            cell = self.items_table.item(index, 0) if index < self.items_table.rowCount() else None
            if cell is not None:
                message = tr('生成成功 · {value_1}', value_1=self._playback_descriptor(item, mode='prepared')['message'])
                cell.setText(localize_message(message))
                cell.setToolTip(message)

    def _preparations_settled(self, project):
        if self._closed or not self.project or Path(project).resolve() != self.project:
            return
        record = self.manager.get(self._task_id)
        if (self._export_id or not record or record.status in ACTIVE_STATUSES or record.status == TaskStatus.CANCELLED
                or self.export_coordinator.has_pending_preparations(project, self._task_id)):
            return
        failures = [value for key, value in self._preparation_failures.items() if key not in self._remedy_notified
            and value.get('project_id') == self.project_id
            and value.get('task_id') == self._task_id and value.get('speaker_id') == self.speaker_id]
        if failures:
            self._remedy_notified.update(value['failure_id'] for value in failures)
            settled_context = self.project, self.speaker_id, self._task_id
            QTimer.singleShot(0, lambda: self.open_manual_export(failures)
                if not self._closed and (self.project, self.speaker_id, self._task_id) == settled_context else None)

    def _display_task(self):
        record = self.manager.get(self._task_id) if self._task_id else None
        self.task_device_summary.set_record(record)
        if not record:
            self.task_status.setText(tr('尚无生成任务。'))
            self._result_items = []
            self.items_table.setRowCount(0)
            self._clear_outputs()
        else:
            names = {TaskStatus.QUEUED: tr('排队中'), TaskStatus.PREFLIGHTING: tr('检查输入'),
                TaskStatus.RUNNING: tr('生成中'), TaskStatus.CANCELLING: tr('正在取消'),
                TaskStatus.SUCCEEDED: tr('生成完成'), TaskStatus.PARTIAL: tr('部分完成'), TaskStatus.FAILED: tr('生成失败'),
                TaskStatus.CANCELLED: tr('已取消'), TaskStatus.INTERRUPTED: tr('已中断'), TaskStatus.PAUSED: tr('已暂停')}
            self.task_status.setText(f"{names.get(record.status, record.status.value)} · {localize_message(record.stage) or tr('等待执行')}\n{localize_message(record.error or record.message)}")
            items = record.result_data.get("items")
            if not isinstance(items, list):
                audios = record.result_data.get("audios")
                if not isinstance(audios, list):
                    audios = [{"path": record.result_data.get("audio_path") or record.result_data.get("wav_path")}]
                items = [dict(entry, item_id=str(index), status="succeeded", audio_path=entry.get("path", "")) for index, entry in enumerate(audios) if isinstance(entry, dict) and entry.get("path")]
            self._result_items = []
            for index, item in enumerate(items):
                if isinstance(item, dict):
                    row = free_audio_item(dict(item, item_id=str(item.get("item_id", index)),
                        index=item.get('index', index + 1)),
                        record.request.speaker_id, record.task_id,
                        record.request.parameters.get('text_lang') or self.config['language'])
                    if not isinstance(row.get("status"), str):
                        row["status"] = "invalid"
                    if not isinstance(row.get("audio_path", ""), str):
                        row["audio_path"] = ""
                    self._result_items.append(row)
            table_blocker = QSignalBlocker(self.items_table)
            self.items_table.setRowCount(len(self._result_items))
            status_names = {"succeeded": tr('成功'), "failed": tr('失败'), "pending": tr('等待'), "cancelled": tr('取消'), "invalid": tr('无效结果')}
            for row, item in enumerate(self._result_items):
                fields = (status_names.get(item.get("status"), str(item.get("status", ""))), item.get("text", ""), item.get("audio_path", ""), localize_message(item.get("error", "")))
                for column, value in enumerate(fields):
                    cell = QTableWidgetItem(str(value))
                    cell.setToolTip(str(value))
                    self.items_table.setItem(row, column, cell)
            del table_blocker
            self._preparations_settled(str(self.project))
            stats = record.result_data.get("stats", {})
            if isinstance(stats, dict) and stats:
                self.task_status.setText(tr('{value_1}\n总数 {value_2} · 已处理 {value_3} · 成功 {value_4} · 失败 {value_5}', value_1=self.task_status.text(), value_2=stats.get('total', 0), value_3=stats.get('processed', 0), value_4=stats.get('succeeded', 0), value_5=stats.get('failed', 0)))
            if self._playable_record(record):
                outputs = []
                retained = record.status in (TaskStatus.PAUSED, TaskStatus.CANCELLED, TaskStatus.INTERRUPTED, TaskStatus.FAILED)
                playable_items = self._verified_retained_items(record) if retained else self._result_items
                for entry in playable_items:
                    if entry.get("status") != "succeeded" or not entry.get("audio_path"):
                        continue
                    if record.status in ACTIVE_STATUSES and entry.get('validated') is not True:
                        continue
                    if record.status == TaskStatus.PARTIAL and not re.fullmatch(r"[a-fA-F0-9]{64}", str(entry.get("sha256", ""))):
                        continue
                    try:
                        path = owned_generated_path(self.project, self.speaker_id, entry["audio_path"])
                        if path.is_file() and path.suffix.lower() == ".wav" and path.stat().st_size:
                            outputs.append((str(path), str(entry.get("text", ""))))
                    except (ValueError, OSError, TypeError):
                        continue
                signature = tuple(outputs)
                if signature != self._output_signature:
                    self._output_signature = signature
                    selected = self.result_combo.currentData()
                    blocker = QSignalBlocker(self.result_combo)
                    self.result_combo.clear()
                    for index, (path, text) in enumerate(outputs, 1):
                        label = f"{index}. {text[:38] or Path(path).name}"
                        self.result_combo.addItem(label, path)
                        self.result_combo.setItemData(index - 1, path, Qt.ItemDataRole.ToolTipRole)
                    selected_index = self.result_combo.findData(selected)
                    self.result_combo.setCurrentIndex(max(0, selected_index))
                    del blocker
                    self._select_output()
                self._pair_status()
            else:
                self._clear_outputs()
        self._refresh_output_statuses()
        self._gate()

    def _clear_outputs(self):
        had_output = bool(self._output_signature or self.result_combo.count() or self.output_path.text())
        self._output_signature = ()
        blocker = QSignalBlocker(self.result_combo)
        self.result_combo.clear()
        del blocker
        if had_output:
            self._select_output()

    def _verified_retained_items(self, record):
        """Only manager-validated WAVs survive a stopped or interrupted batch."""
        check = getattr(self.manager, "inference_success_items", None)
        if not record or not callable(check):
            return []
        try:
            items = check(record.task_id)
            return [row for row in items if isinstance(row, dict) and row.get("status") == "succeeded"
                    and row.get("validated") is True and isinstance(row.get("audio_path"), str)]
        except (OSError, ValueError, KeyError, TypeError):
            return []

    def _playable_record(self, record):
        if not record:
            return False
        if any(key in record.result_data and record.result_data[key] != expected for key, expected in
               (("project_id", record.request.project_id), ("speaker_id", record.request.speaker_id),
                ("task_id", record.task_id), ("gsv_version", record.request.gsv_version))):
            return False
        if record.status in (TaskStatus.PAUSED, TaskStatus.CANCELLED, TaskStatus.INTERRUPTED, TaskStatus.FAILED):
            return bool(self._verified_retained_items(record))
        if record.status in ACTIVE_STATUSES and record.result_data.get('checkpoint_protocol') == 1:
            return any(item.get('status') == 'succeeded' and item.get('validated') is True
                for item in record.result_data.get('items', []) if isinstance(item, dict))
        return bool(record.status == TaskStatus.SUCCEEDED and record.result_data.get("verified_synthesis") is True
            or record.status == TaskStatus.PARTIAL and record.result_data.get("validated") is True
            and AudioWorkspace._can_retry_failed(record))

    @staticmethod
    def _is_single_request(record):
        if not record or record.request.kind != TaskKind.INFERENCE:
            return False
        try:
            from voicepack_backend.inference import inference_items
            return len(inference_items(record.request.parameters)) == 1
        except (ValueError, KeyError, TypeError):
            return False

    @classmethod
    def _can_retry_single(cls, record):
        return cls._is_single_request(record) and cls._can_retry_failed(record)

    @staticmethod
    def _can_retry_failed(record):
        if not record or record.status not in (TaskStatus.PARTIAL, TaskStatus.PAUSED, TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.INTERRUPTED):
            return False
        if not isinstance(record.result_data.get("items"), list) or any(not isinstance(row, dict) for row in record.result_data["items"]):
            return False
        if any(key in record.result_data and record.result_data[key] != expected for key, expected in
               (("project_id", record.request.project_id), ("speaker_id", record.request.speaker_id),
                ("task_id", record.task_id), ("gsv_version", record.request.gsv_version))):
            return False
        if record.status == TaskStatus.PARTIAL and any(row.get("status") not in {"succeeded", "failed"}
                                                       for row in record.result_data["items"]):
            return False
        try:
            from voicepack_backend.inference import retry_failed_inference
            retry_failed_inference(record.request.to_dict(record.task_id), record.result_data)
            return True
        except (OSError, ValueError, KeyError, TypeError):
            return False

    def _playback_descriptor(self, item, *, mode=None):
        key = item_export_key(item, self.speaker_id, self._task_id)
        record_error = ""
        try:
            record = get_export_record(self.project, item, self.speaker_id, self._task_id)
        except (ValueError, OSError) as exc:
            record, record_error = None, tr('导出记录无法读取：{value_1}', value_1=localize_message(str(exc)))
        if mode is None:
            mode = normalize_playback_mode(self._playback_modes.get(key))
            self._playback_modes[key] = mode
        else:
            mode = normalize_playback_mode(mode)
        lookup = getattr(self.export_coordinator, 'delivery_record', None)
        scoped = dict(item, speaker_id=item.get('speaker_id') or self.speaker_id,
            task_id=item.get('task_id') or self._task_id)
        preview = lookup(self.project, scoped, self.export_settings_panel.values()) if callable(lookup) else self._effect_previews.get(key)
        descriptor = resolve_playback_source(mode, item, self.export_settings_panel.values(),
            self._prepared_record(item), record, preview)
        if record_error:
            descriptor['message'] += ' · ' + record_error
        return descriptor

    def _select_output(self, *_):
        item = self._current_output_item()
        descriptor = dict(mode='prepared', path=None, sha256='', role='prepared',
            message=tr('请选择已生成条目。'), manual_adjustment=False)
        prepared = None
        if item and self.project:
            self._load_track(item)
            if normalize_playback_mode(self._playback_modes.get(item_export_key(item, self.speaker_id, self._task_id))) == 'preview':
                self._prepare_preview(item)
            descriptor = self._playback_descriptor(item)
            prepared = self._prepared_record(item)
        self.playback_controls.set_source(descriptor['mode'])
        self.playback_controls.set_retry_state(prepared,
            enabled=bool(item) and not self._export_id and not self._export_submitting and not self._closed)
        self.playback_controls.message(descriptor['message'])
        output, expected = descriptor['path'], descriptor['sha256']
        self.output_path.setText(output or "")
        self.player.set_time_precision_ms(descriptor['manual_adjustment'])
        resolved = Path(output).resolve() if output else None
        if (self.player.audio_path != resolved or getattr(self.player, "_expected_sha256", "") != expected
                or getattr(self.player, "_private_copy", False) != (descriptor['role'] == "export")):
            self.player.set_audio(output, expected_sha256=expected, private_copy=descriptor['role'] == "export")
        self.save_audio_button.setEnabled(bool(output) and not self._closed)

    def save_audio(self):
        # This save action follows the explicitly selected audition source,
        # including a ready track; pending processing has no file to save.
        source = str(self.player.audio_path) if self.player.audio_path else None
        if not source:
            return
        destination, _ = QFileDialog.getSaveFileName(self, tr('另存生成音频'),
            str(Path(source).name), tr('WAV 音频 (*.wav)'))
        if not destination:
            return
        record = self.manager.get(self._task_id)
        try:
            paths = [path for path, _ in self._output_signature]
            if record:
                paths.extend(record.request.inputs.get(key, "") for key in ("source_ref_audio_path", "ref_audio_path"))
            from voicepack_backend.project_paths import protected_project_roots
            protected_roots = protected_project_roots(self.project)
            saved = save_audio_copy(source, destination, protected_paths=paths, protected_roots=protected_roots)
            self.save_status.setText(tr('音频副本已保存'))
            self.save_status.setToolTip(str(saved))
        except (OSError, ValueError) as exc:
            warning_box(self, "音频未另存", str(exc), "在「另存音频…」里换个新目标位置。")

    def _load_log(self, record):
        if record.log_path.is_file():
            try:
                with record.log_path.open("rb") as handle:
                    handle.seek(0, 2)
                    handle.seek(max(0, handle.tell() - 256 * 1024))
                    self.log.setPlainText(handle.read().decode("utf-8", errors="replace"))
            except OSError as exc:
                self.log.setPlainText(tr('任务日志暂时无法读取：{value_1}', value_1=localize_message(str(exc))))

    def _task_event(self, event):
        if not self._closed and event.task_id == self._task_id and event.kind.value == "log":
            self._log_pending.append(event.message)

    def _flush_log(self):
        if self._log_pending:
            cursor = self.log.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            cursor.insertText("\n".join(self._log_pending) + "\n")
            self._log_pending.clear()

    def _open_folder(self):
        record = self.manager.get(self._task_id) if self._task_id else None
        if record:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(record.task_dir)))

    def shutdown(self):
        if not self.reference_cards.shutdown():
            return False
        if not self.export_settings_panel.shutdown():
            return False
        from .manual_export_support import close_manual_remedies
        close_manual_remedies(self)
        self._closed = True
        if self._export_signals_connected:
            self.export_coordinator.signals.progress.disconnect(self._export_progress)
            self.export_coordinator.signals.finished.disconnect(self._export_finished)
            if hasattr(self.export_coordinator.signals, 'preparation_changed'):
                self.export_coordinator.signals.preparation_changed.disconnect(self._preparation_changed)
                self.export_coordinator.signals.preparations_settled.disconnect(self._preparations_settled)
            if hasattr(self.export_coordinator.signals, 'delivery_changed'):
                self.export_coordinator.signals.delivery_changed.disconnect(self._delivery_changed)
            self._export_signals_connected = False
        self.task_device_summary.shutdown()
        self.completion_binding.stop()
        self.player.shutdown()
        self._log_timer.stop()
        self.session_controls.suspend()
        return True
