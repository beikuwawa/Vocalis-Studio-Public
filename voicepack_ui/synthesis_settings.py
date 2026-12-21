"""Reusable synthesis settings without a player, results view or task queue."""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr

import copy
from dataclasses import replace
from pathlib import Path

from PySide6.QtCore import Qt, Signal, QSize
from PySide6.QtWidgets import (QWidget, QVBoxLayout, QHBoxLayout, QGridLayout, QFormLayout,
    QLabel, QLineEdit, QPlainTextEdit, QPushButton, QToolButton, QCheckBox, QFileDialog, QSizePolicy)

from voicepack_backend.bundles import CPUFAST_VERSIONS, V5_VERSIONS
from voicepack_backend.configuration import VERSIONS, normalize_project_language
from voicepack_backend.version_policy import KNOWN_VERSIONS, version_unavailable_reason
from voicepack_ui.version_controls import restore_version_choice
from voicepack_ui import theme
from voicepack_ui.controls import ScrollSafeComboBox, ScrollSafeSpinBox, ScrollSafeDoubleSpinBox
from voicepack_ui.audio_workspace import (AudioWorkspace, AudioDraftStore, V5AudioDraftStore,
    AudioDraftError, load_models, synthesis_defaults, validate_synthesis_settings)
from voicepack_backend.gsv_task_contract import TaskKind
from voicepack_ui.device_controls import DeviceControls
from voicepack_ui.reference_cards import ReferenceCardPicker


REFERENCE_FREE_VERSIONS = {"v2ProPlus"}


class _CompactStatusLabel(QLabel):
    """One-line summary; complete diagnostic remains available in its tooltip."""
    def __init__(self, parent=None):
        super().__init__(parent)
        self._full_text = ""
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, text):
        self._full_text = str(text)
        self.setToolTip(self._full_text)
        self._elide()

    def text(self):
        return self._full_text

    def _elide(self):
        QLabel.setText(self, self.fontMetrics().elidedText(self._full_text.replace("\n", " "),
            Qt.TextElideMode.ElideRight, max(0, self.contentsRect().width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._elide()

    def minimumSizeHint(self):
        return QSize(0, self.fontMetrics().height())

    def sizeHint(self):
        return QSize(180, self.fontMetrics().height())


# 模型来源标签列宽度：正文档（14px）下 "SoVITS权重" 需要 74px，留一点余量取 84。
MODEL_LABEL_WIDTH = theme.space("xxl") * 2 + theme.space("l") + theme.space("xs")  # 84


class SynthesisParameterEditor(QWidget):
    """Ordinary WAV parameters shared by the full and lightweight workspaces."""
    changed = Signal()

    def __init__(self, parent=None, *, manager=None, ensure_identity=None):
        super().__init__(parent)
        self._loading = False
        # 当前合成版本由 set_version() 写入；CPUFast 可见性同时依赖它和设备门。
        self._version = ""
        self.controls = {}
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.device_controls = DeviceControls(self, manager=manager, ensure_identity=ensure_identity)
        outer.addWidget(self.device_controls)
        self.device_controls.selection_changed.connect(self._device_changed)
        self.device_controls.inventory_changed.connect(self._refresh_device_precision)
        # CPUFast 是后端选择开关，不是数值参数：默认关闭，只在 CPU 设备 +
        # v2ProPlus 版本时出现；隐藏期间草稿里的勾选偏好保留但不影响请求。
        self.cpufast_check = QCheckBox(tr('CPU 加速合成（CPUFast）'))
        self.cpufast_check.toggled.connect(self._cpufast_toggled)
        self.cpufast_check.hide()
        outer.addWidget(self.cpufast_check)
        self.toggle = QToolButton()
        self.toggle.setText(tr('高级合成参数'))
        self.toggle.setCheckable(True)
        self.toggle.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        self.toggle.setArrowType(Qt.ArrowType.RightArrow)
        outer.addWidget(self.toggle)
        self.content = QWidget()
        self.content.hide()
        outer.addWidget(self.content)
        self.toggle.toggled.connect(self._expanded)
        grid = QGridLayout(self.content)
        grid.setContentsMargins(0, theme.space("s"), 0, 0)
        grid.setHorizontalSpacing(theme.space("m"))
        def add(key, label, widget):
            slot = len(self.controls)
            column, row = slot % 2, slot // 2
            box = QVBoxLayout()
            box.setSpacing(theme.space("xs"))
            box.addWidget(QLabel(label))
            box.addWidget(widget)
            grid.addLayout(box, row, column)
            self.controls[key] = widget
            if isinstance(widget, (ScrollSafeSpinBox, ScrollSafeDoubleSpinBox)):
                widget.valueChanged.connect(self._changed)
            elif isinstance(widget, ScrollSafeComboBox):
                widget.currentIndexChanged.connect(self._changed)
            else:
                widget.toggled.connect(self._changed)
        def number(key, label, low, high, decimals=None, step=.1):
            widget = ScrollSafeSpinBox() if decimals is None else ScrollSafeDoubleSpinBox()
            widget.setRange(low, high)
            if decimals is not None:
                widget.setDecimals(decimals)
                widget.setSingleStep(step)
            add(key, label, widget)
        number("top_k", "Top K", 1, 100)
        number("top_p", "Top P", .01, 1, 2)
        number("temperature", tr('温度'), .1, 2, 2)
        number("repetition_penalty", tr('重复惩罚'), 0, 2, 2)
        number("speed_factor", tr('语速'), .5, 2, 2)
        number("batch_size", tr('内部批大小'), 1, 200)
        number("batch_threshold", tr('分批阈值'), 0, 1, 2)
        number("fragment_interval", tr('片段间隔（秒）'), 0, 1, 2)
        splitting = ScrollSafeComboBox()
        for name, value in ((tr('不切分'), "cut0"), (tr('每四句切分'), "cut1"), (tr('按50字切分'), "cut2"),
                            (tr('按中文句号'), "cut3"), (tr('按英文句号'), "cut4"), (tr('按标点切分'), "cut5")):
            splitting.addItem(name, value)
        add("text_split_method", tr('文本内部切分'), splitting)
        for key, label in (("is_half", tr('CUDA半精度偏好（CPU任务使用FP32）')), ("split_bucket", tr('长度分桶')),
                           ("parallel_infer", tr('并行语义推理')), ("ref_text_free", tr('无参考文本模式'))):
            add(key, label, QCheckBox(label))
        self.reference_note = QLabel()
        self.reference_note.setWordWrap(True)
        row = (len(self.controls) + 1) // 2
        grid.addWidget(self.reference_note, row, 0, 1, 2)
        self.aux_edit = QPlainTextEdit()
        self.aux_edit.setFixedHeight(64)
        self.aux_edit.setPlaceholderText(tr('可选：每行一条辅助参考音频路径，不修改原文件'))
        self.aux_edit.textChanged.connect(self._changed)
        aux_title = QHBoxLayout()
        aux_title.addWidget(QLabel(tr('辅助参考音频')), 1)
        self.aux_browse = QPushButton(tr('添加…'))
        self.aux_browse.clicked.connect(self._browse_aux)
        aux_title.addWidget(self.aux_browse)
        grid.addLayout(aux_title, row + 1, 0, 1, 2)
        grid.addWidget(self.aux_edit, row + 2, 0, 1, 2)
        streaming = QLabel(tr('流式／分段返回尚未接入；本页生成完整 WAV。'))
        streaming.setWordWrap(True)
        grid.addWidget(streaming, row + 3, 0, 1, 2)
        # 高级参数网格排完之后再登记，避免打乱上面按控件数计算的列/行位置。
        self.controls["cpufast"] = self.cpufast_check
        self.set_values(synthesis_defaults())

    def _expanded(self, checked):
        self.content.setVisible(checked)
        self.toggle.setArrowType(Qt.ArrowType.DownArrow if checked else Qt.ArrowType.RightArrow)

    def _changed(self, *_):
        if not self._loading:
            self.changed.emit()

    def _device_changed(self):
        # The common preference is already persisted independently. Mirroring
        # it must not turn every open synthesis form into a competing editor of
        # audio_workspace*.json and cause stale-revision save conflicts.
        self._refresh_device_precision()

    def _refresh_device_precision(self):
        control = self.controls.get("is_half")
        if control is not None:
            cpu = self.device_controls.effective_cpu()
            control.setEnabled(not cpu)
            control.setToolTip(tr('CPU任务固定FP32；此选项保留CUDA精度偏好，切回CUDA后恢复。') if cpu else
                               tr('CUDA任务可请求半精度；执行前核验所选显卡是否支持。'))
        self._refresh_cpufast_visibility()

    def _refresh_cpufast_visibility(self):
        """Show the CPUFast switch only where the backend can honour it.

        Hiding it never rewrites the saved draft: the checked preference stays
        in the draft and takes effect again once CPU + v2ProPlus both hold.
        """
        visible = self._version in CPUFAST_VERSIONS and self.device_controls.effective_cpu()
        self.cpufast_check.setVisible(visible)
        self.cpufast_check.setToolTip(tr('合成在当前CPU上运行：不需要显卡，速度较慢；关闭即改用原后端。')
            if visible and self.cpufast_check.isChecked() else "")

    def _cpufast_toggled(self, _checked):
        self._refresh_cpufast_visibility()
        self._changed()

    def set_device_context(self, project, project_id, speaker_id, version):
        self.device_controls.set_context(project, project_id, speaker_id, version)
        self._refresh_device_precision()

    def _browse_aux(self):
        paths, _ = QFileDialog.getOpenFileNames(self, tr('选择辅助参考音频'), "", tr('音频 (*.wav *.flac *.mp3 *.m4a *.ogg *.opus)'))
        if paths:
            current = [line.strip() for line in self.aux_edit.toPlainText().splitlines() if line.strip()]
            self.aux_edit.setPlainText("\n".join(dict.fromkeys([*current, *paths])))

    def set_values(self, values):
        self._loading = True
        try:
            values = {**synthesis_defaults(), **values}
            for key, control in self.controls.items():
                value = values[key]
                if isinstance(control, ScrollSafeComboBox):
                    index = control.findData(value)
                    if index < 0:
                        control.addItem(tr('{value0}（保存值）', value0=(str(value))), value)
                        index = control.count() - 1
                    control.setCurrentIndex(index)
                elif isinstance(control, QCheckBox):
                    control.setChecked(value)
                else:
                    control.setValue(value)
            self.aux_edit.setPlainText("\n".join(values["aux_ref_audio_paths"]))
        finally:
            self._loading = False
        self._refresh_device_precision()

    def set_version(self, version):
        self._version = version
        allowed = version in REFERENCE_FREE_VERSIONS
        self.controls["ref_text_free"].setEnabled(allowed)
        self.reference_note.setText(tr('该版本支持无参考文本；参考音频仍必填。') if allowed else
                                   tr('该版本必须填写参考音频实际文本，不支持无参考文本模式。'))
        self._refresh_cpufast_visibility()

    def values(self):
        result = {}
        for key, control in self.controls.items():
            result[key] = control.currentData() if isinstance(control, ScrollSafeComboBox) else control.isChecked() if isinstance(control, QCheckBox) else control.value()
        result["aux_ref_audio_paths"] = [line.strip() for line in self.aux_edit.toPlainText().splitlines() if line.strip()]
        result.update(self.device_controls.request_values())
        return result


class SynthesisSettingsPanel(AudioWorkspace):
    """Reuse business methods, but construct only a settings form.

    No AudioWorkspace constructor, player, result controls, execution buttons,
    task timers or export coordinator is created. The owner submits requests
    through its injected application manager.
    """
    settings_changed = Signal()

    def __init__(self, parent=None, *, manager, ensure_identity=None):
        QWidget.__init__(self, parent)
        self.manager, self.ensure_identity = manager, ensure_identity
        self.project, self.config = None, None
        self.project_id = self.speaker_id = ""
        self.dirty = self._loading = self._closed = False
        self._revision = self._v5_revision = 0
        self._settings, self._v5_settings, self._models = {}, {}, {}
        self._profile_dirty, self._model_refreshes = set(), set()
        self._current_version, self._preferred_version = "v5turbo", "v5turbo"
        self._target_language_lock = None
        self._build_settings()
        self.manager.record_changed.connect(self._record_changed)

    def _build_settings(self):
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(theme.space("s"))
        header = QHBoxLayout()
        self.title, self.save_status = QLabel(tr('合成设置')), QLabel()
        header.addWidget(self.title, 1)
        header.addWidget(self.save_status)
        self.save_button = QPushButton(tr('保存设置'))
        self.save_button.clicked.connect(self.save_current)
        header.addWidget(self.save_button)
        outer.addLayout(header)
        grid = QGridLayout()
        grid.setHorizontalSpacing(theme.space("m"))
        grid.setVerticalSpacing(theme.space("xs"))
        outer.addLayout(grid)
        self.speaker_combo, self.version_combo, self.model_source_combo = (ScrollSafeComboBox() for _ in range(3))
        for version in VERSIONS:
            self.version_combo.addItem(version, version)
        self.model_source_combo.addItem(tr('训练模型'), "finetuned")
        self.model_source_combo.addItem(tr('官方预训练模型'), "pretrained")
        self.speaker_combo.currentIndexChanged.connect(self._speaker_selected)
        self.version_combo.currentIndexChanged.connect(self._version_selected)
        self.model_source_combo.currentIndexChanged.connect(self._source_selected)
        self.sovits_combo, self.gpt_combo = ScrollSafeComboBox(), ScrollSafeComboBox()
        self.sovits_combo.currentIndexChanged.connect(self._selection_changed)
        self.gpt_combo.currentIndexChanged.connect(self._selection_changed)
        for index, (title, control) in enumerate(((tr('说话人'), self.speaker_combo), (tr('模型版本'), self.version_combo),
            (tr('模型来源'), self.model_source_combo), (tr('SoVITS权重'), self.sovits_combo), (tr('GPT权重'), self.gpt_combo))):
            box = QHBoxLayout()
            box.setSpacing(theme.space("xs"))
            label = QLabel(title)
            # 标签列定宽：要容纳最长的 "SoVITS权重"（正文 14px 下 74px），不能再靠肉眼数字猜。
            label.setFixedWidth(MODEL_LABEL_WIDTH)
            box.addWidget(label)
            box.addWidget(control, 1)
            grid.addLayout(box, index // 2, index % 2)
            control.setMinimumWidth(0)
        self.refresh_button = QPushButton(tr('刷新模型'))
        self.refresh_button.clicked.connect(self.refresh_models)
        grid.addWidget(self.refresh_button, 2, 1)
        self.model_status, self.pair_status = _CompactStatusLabel(), _CompactStatusLabel()
        status_row = QHBoxLayout()
        status_row.addWidget(self.model_status, 1)
        status_row.addWidget(self.pair_status, 1)
        outer.addLayout(status_row)
        self.reference_cards = ReferenceCardPicker(self, manager=self.manager,
            current_values=self.settings, ensure_identity=self.ensure_identity)
        self.reference_cards.apply_requested.connect(self._apply_reference_card)
        self.reference_cards.selection_changed.connect(self._reference_selection_changed)
        self.reference_cards.busy_changed.connect(self._reference_availability_changed)
        outer.addWidget(self.reference_cards)
        references = QGridLayout()
        references.setHorizontalSpacing(theme.space("m"))
        references.setVerticalSpacing(theme.space("xs"))
        references.addWidget(QLabel("参考音频"), 0, 0)
        references.addWidget(QLabel("参考文本"), 0, 1)
        reference = QHBoxLayout()
        self.reference_edit = QLineEdit()
        self.reference_edit.setPlaceholderText(tr('同一说话人的3～10秒参考音频'))
        self.reference_edit.textChanged.connect(self._changed)
        reference.addWidget(self.reference_edit, 1)
        self.reference_browse = QPushButton(tr('浏览…'))
        self.reference_browse.clicked.connect(self._browse_reference)
        reference.addWidget(self.reference_browse)
        references.addLayout(reference, 1, 0, Qt.AlignmentFlag.AlignTop)
        self.prompt_edit = QPlainTextEdit()
        self.prompt_edit.setFixedHeight(54)
        self.prompt_edit.setPlaceholderText(tr('参考音频实际说出的文本'))
        self.prompt_edit.textChanged.connect(self._changed)
        references.addWidget(self.prompt_edit, 1, 1)
        outer.addLayout(references)
        self.prompt_language, self.text_language = ScrollSafeComboBox(), ScrollSafeComboBox()
        for combo in (self.prompt_language, self.text_language):
            for label, code in ((tr('zh · 中文'), "all_zh"), (tr('en · 英语'), "en"), (tr('jp · 日语'), "all_ja")):
                combo.addItem(label, code)
            combo.currentIndexChanged.connect(self._changed)
        common = QGridLayout()
        common.addWidget(QLabel(tr('参考语种')), 0, 0)
        common.addWidget(self.prompt_language, 0, 1)
        common.addWidget(QLabel(tr('合成语种')), 0, 2)
        common.addWidget(self.text_language, 0, 3)
        common.setColumnStretch(1, 1)
        common.setColumnStretch(3, 1)
        outer.addLayout(common)
        self.steps = ScrollSafeComboBox()
        for count in (4, 8, 16, 32):
            self.steps.addItem(str(count), count)
        self.seed = ScrollSafeDoubleSpinBox()
        self.seed.setDecimals(0)
        self.seed.setRange(-1, 4294967295)
        self.cfg = ScrollSafeDoubleSpinBox()
        self.cfg.setRange(0, 10)
        self.cfg.setDecimals(2)
        self.cfg.setSingleStep(.1)
        self.steps.currentIndexChanged.connect(self._changed)
        self.seed.valueChanged.connect(self._changed)
        self.cfg.valueChanged.connect(self._changed)
        tuning = QFormLayout()
        tuning.addRow(tr('采样步数'), self.steps)
        tuning.addRow("CFG", self.cfg)
        tuning.addRow(tr('随机种子'), self.seed)
        self.cuda_graph_check, self.flash_check = QCheckBox("CUDA Graph"), QCheckBox("Flash Attention")
        for control in (self.cuda_graph_check, self.flash_check):
            control.toggled.connect(self._changed)
        row = QHBoxLayout()
        row.addWidget(self.cuda_graph_check)
        row.addWidget(self.flash_check)
        tuning.addRow(row)
        self.parameters_editor = SynthesisParameterEditor(manager=self.manager, ensure_identity=self.ensure_identity)
        self.parameters_editor.changed.connect(self._changed)
        self.parameters_editor.device_controls.inventory_changed.connect(self._device_updated)
        self.parameters_editor.device_controls.selection_changed.connect(self._device_updated)
        self.parameters_editor.content.layout().addLayout(tuning,
            self.parameters_editor.content.layout().rowCount(), 0, 1, 2)
        outer.addWidget(self.parameters_editor)

    def set_context(self, project, config, project_id, speaker_id, preferred_version="v4"):
        project = Path(project).resolve()
        if (self.project != project or self.speaker_id != speaker_id) and not self.reference_cards.confirm_context_change():
            raise AudioDraftError('参考卡片编辑尚未关闭，未切换项目或说话人。')
        if self.project == project and self.speaker_id == speaker_id and not self._closed:
            self.config, self._preferred_version = config, preferred_version
            if not self.dirty:
                self._refresh_clean_draft()
            return
        if self.dirty and not self.save_current():
            raise AudioDraftError('合成设置尚未保存，未切换说话人。')
        language = self.language_code(normalize_project_language(config["language"]))
        store, v5_store = AudioDraftStore(project, project_id, speaker_id), V5AudioDraftStore(project, project_id, speaker_id)
        settings, revision = store.load(language)
        v5_settings, v5_revision = v5_store.load(language)
        records, _ = load_models(project, project_id, speaker_id)
        version = (v5_settings["selected_version"] if v5_store.path.exists() and v5_settings["selected_version"]
                   else settings.get("synthesis_version", preferred_version) if store.path.exists() or records else "v5turbo")
        if version not in KNOWN_VERSIONS:
            raise AudioDraftError('已保存的合成版本不可用，未自动切换版本。')
        self._loading = True
        try:
            self.project, self.project_id, self.speaker_id, self.config = project, project_id, speaker_id, config
            self.store, self._settings, self._revision = store, settings, revision
            self.v5_store, self._v5_settings, self._v5_revision = v5_store, v5_settings, v5_revision
            self._legacy_original, self._v5_original = copy.deepcopy(settings), copy.deepcopy(v5_settings)
            self._current_version, self._preferred_version, self._closed = version, preferred_version, False
            self.title.setText(tr('合成设置'))
            self.speaker_combo.clear()
            for speaker in config["speakers"]:
                self.speaker_combo.addItem(speaker["name"], speaker["id"])
            self.speaker_combo.setCurrentIndex(self.speaker_combo.findData(speaker_id))
            restore_version_choice(self.version_combo, version)
            self._load_values(self._profile_values())
            self.dirty = False
            self._profile_dirty.clear()
            self.save_status.clear()
        finally:
            self._loading = False
        self.refresh_models()

    def _load_values(self, values):
        self.reference_edit.setText(values["ref_audio_path"])
        self.prompt_edit.setPlainText(values["prompt_text"])
        for combo, key in ((self.prompt_language, "prompt_lang"), (self.text_language, "text_lang")):
            code = self.language_code(values[key])
            index = combo.findData(code)
            if index < 0:
                combo.addItem(code, code)
                index = combo.count() - 1
            combo.setCurrentIndex(index)
        self._apply_target_language_lock()
        self.steps.setCurrentIndex(self.steps.findData(values["sample_steps"]))
        self.steps.setEnabled(self._current_version in {"v4", *V5_VERSIONS})
        self.seed.setValue(values["seed"])
        self.cfg.setValue(values.get("cfg_rate", 0))
        self.cfg.setEnabled(self._current_version in V5_VERSIONS)
        self.cuda_graph_check.setChecked(values.get("use_cuda_graph", False))
        self.flash_check.setChecked(values.get("use_flash_attention", False))
        source = values.get("model_source", "pretrained") if self._current_version in V5_VERSIONS else "finetuned"
        self.model_source_combo.setCurrentIndex(self.model_source_combo.findData(source))
        self.model_source_combo.setEnabled(self._current_version in V5_VERSIONS)
        self.parameters_editor.set_values(values)
        self.parameters_editor.set_version(self._current_version)
        if self.project:
            self.parameters_editor.set_device_context(self.project, self.project_id, self.speaker_id, self._current_version)
        self._sync_reference_cards(values)

    def settings(self):
        profile = copy.deepcopy(self._profile_values()) if self.project else {**synthesis_defaults()}
        return {**profile, **self.parameters_editor.values(),
            "sovits_model": self.sovits_combo.currentData() or "", "gpt_model": self.gpt_combo.currentData() or "",
            "ref_audio_path": self.reference_edit.text().strip(), "prompt_text": self.prompt_edit.toPlainText(),
            "prompt_lang": self.prompt_language.currentData(), "text_lang": self.text_language.currentData(),
            "sample_steps": self.steps.currentData(), "seed": int(self.seed.value()), "cfg_rate": self.cfg.value(),
            "model_source": self.model_source_combo.currentData(),
            "use_cuda_graph": self.cuda_graph_check.isChecked(),
            "use_flash_attention": self.flash_check.isChecked(),
            "reference_card_selection": self._reference_selection()}

    def lock_target_language(self, language):
        """A fixed-language project page cannot imply unsupported target languages."""
        self._target_language_lock = self.language_code(language) if language is not None else None
        previous = self._loading
        self._loading = True
        try:
            self._apply_target_language_lock()
        finally:
            self._loading = previous
        self.settings_changed.emit()

    def _apply_target_language_lock(self):
        code = self._target_language_lock
        if code is not None:
            index = self.text_language.findData(code)
            if index < 0:
                self.text_language.addItem(code, code)
                index = self.text_language.count() - 1
            self.text_language.setCurrentIndex(index)
        self.text_language.setEnabled(code is None)
        self.text_language.setToolTip(tr('此项目流程固定使用中文合成。') if code == "all_zh" else
            tr('此项目流程固定合成语种。') if code is not None else "")

    def gate_reason(self):
        if self._closed or self.project is None:
            return tr('尚未选择项目与说话人。')
        if version_unavailable_reason(self._current_version):
            return version_unavailable_reason(self._current_version)
        if self.reference_cards.ready_reason():
            return self.reference_cards.ready_reason()
        device_reason = self.parameters_editor.device_controls.gate_reason()
        if device_reason:
            return device_reason
        pretrained, reason = self._pretrained()
        if reason:
            return reason
        if pretrained is None and not self.selected_models():
            return tr('请选择同版本、同数据修订的已验证 SoVITS 和 GPT 权重。')
        values = self.settings()
        try:
            validate_synthesis_settings(values)
            if not values["ref_audio_path"] or not Path(values["ref_audio_path"]).is_file():
                return tr('请选择存在的3～10秒参考音频。')
            if values["ref_text_free"] and self._current_version not in REFERENCE_FREE_VERSIONS:
                return tr('该版本不支持无参考文本模式。')
            if not values["ref_text_free"] and not values["prompt_text"].strip():
                return tr('请填写参考音频实际文本。')
            if self._current_version not in {"v4", *V5_VERSIONS} and values["sample_steps"] != 32:
                return tr('当前版本不使用采样步数；请保持32默认值。')
            missing = [path for path in values["aux_ref_audio_paths"] if not Path(path).is_file()]
            if missing:
                return tr('辅助参考音频不存在：{value0}', value0=("、".join(missing)))
        except (OSError, ValueError) as exc:
            return str(exc)
        return ""

    def _gate(self):
        self._refresh_reference_lock()
        self.settings_changed.emit()

    def _record_changed(self, identifier):
        if self._closed:
            return
        self._refresh_reference_lock()
        record = self.manager.get(identifier)
        if record and self.project and record.request.project_path.resolve() == self.project and record.request.speaker_id == self.speaker_id:
            if record.request.kind in {TaskKind.SOVITS_TRAIN, TaskKind.GPT_TRAIN}:
                self.refresh_models()
            else:
                self._pair_status()
            self.settings_changed.emit()

    def request_for_items(self, items, context=None, *, context_key="air_context"):
        if self._reference_locked():
            raise AudioDraftError('本项目生成任务尚未结束，不能更换参考或重复提交。')
        reason = self.gate_reason()
        if reason:
            raise AudioDraftError(reason)
        if not isinstance(items, list) or not items or any(not isinstance(item, dict) or not isinstance(item.get("item_id"), str) or not item["item_id"]
                or not isinstance(item.get("text"), str) or not item["text"].strip() for item in items):
            raise AudioDraftError('请选择包含触发项ID与非空文本的合成条目。')
        if len({item["item_id"] for item in items}) != len(items):
            raise AudioDraftError('触发项ID重复，不能提交。')
        request = self.reference_request()
        if context_key not in ("air_context", "land_context"):
            raise AudioDraftError('未知制作工作区归属。')
        parameters = copy.deepcopy(request.parameters)
        parameters.update(text=items[0]["text"], items=copy.deepcopy(items))
        parameters[context_key] = copy.deepcopy(context or {})
        return replace(request, parameters=parameters)

    def shutdown(self):
        if self.dirty and not self.save_current():
            return False
        if not self.reference_cards.shutdown():
            return False
        self._closed = True
        return True
