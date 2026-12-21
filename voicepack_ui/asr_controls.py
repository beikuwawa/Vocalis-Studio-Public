"""ASR settings and shared local model paths; never imports recognition SDKs."""

from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

import copy

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import (QDialog, QDialogButtonBox, QFileDialog, QFormLayout, QGridLayout,
    QHBoxLayout, QLabel, QLineEdit, QPushButton, QSizePolicy, QVBoxLayout, QWidget)

from voicepack_ui.controls import HelpBadge, ScrollSafeComboBox, WrappingPathLabel, warning_box
from voicepack_backend.project_store import _atomic_json_write
from voicepack_backend.tool_paths import resolve_tool_reference
from voicepack_backend import asr_settings as _asr_settings
from voicepack_backend.asr_settings import (gsv_root, local_sizes,
    migrate_model_settings, shared_settings_path)


def _models_path():
    """默认路径交给 backend（含旧 AppData 只读兼容）；注入路径则原样使用。"""
    configured = shared_settings_path()
    return None if configured == _asr_settings.shared_settings_path() else configured


def load_models():
    return _asr_settings.load_models(_models_path())


def model_parameters(engine, size):
    return _asr_settings.model_parameters(engine, size, _models_path())


class ModelPathsDialog(QDialog):
    def __init__(self, size: str, parent=None):
        super().__init__(parent)
        self.size = size
        self.config = load_models()
        self.setWindowTitle(tr('共享ASR模型目录'))
        self.resize(720, 410)
        self.setMinimumWidth(560)
        layout = QVBoxLayout(self)
        hint = QLabel(tr('模型只保存一份，各项目引用本地路径。这里不下载或安装模型。'))
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.edits = {}
        form = QFormLayout()
        for key, label, value in (
            ("models_root", tr('模型根目录'), self.config.get("models_root", "")),
            ("whisper", f"Whisper {size}", self.config.get("whisper_overrides", {}).get(size, "")),
            ("funasr_path", tr('中文FunASR'), self.config.get("funasr_path", "")),
            ("vad_path", tr('中文VAD'), self.config.get("vad_path", "")),
            ("punc_path", tr('中文标点'), self.config.get("punc_path", "")),
        ):
            row = QWidget()
            horizontal = QHBoxLayout(row)
            horizontal.setContentsMargins(0, 0, 0, 0)
            edit = QLineEdit(value)
            edit.setPlaceholderText(tr('留空使用模型根目录下的约定位置'))
            browse = QPushButton(tr('浏览…'))
            browse.clicked.connect(lambda _=False, control=edit: self._browse(control))
            horizontal.addWidget(edit, 1)
            horizontal.addWidget(browse)
            form.addRow(label, row)
            self.edits[key] = edit
        layout.addLayout(form)
        help_text = QLabel("模型格式要求")
        help_text.setWordWrap(True)
        layout.addWidget(help_text)
        # 常驻且超过一行的格式要求收进 ⓘ（P2-3）：正文只留八字摘要，全文交给 tooltip 与点击。
        # 仍然 addWidget 到这段说明原本所在的对话框布局里，不新建容器、不改层级；
        # AlignLeft 是给 20px 的 ⓘ 用的，否则它会在整行格子里被居中到摘要中间。
        layout.addWidget(HelpBadge("Whisper须使用CTranslate2格式目录，包含model.bin、config.json、tokenizer.json等本地资源。"
            "中文FunASR须同时具有ASR、VAD及标点模型。缺失或不兼容的模型会在执行前阻止启动。"),
            0, Qt.AlignmentFlag.AlignLeft)
        buttons = QDialogButtonBox(QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel)
        buttons.accepted.connect(self._save)
        buttons.rejected.connect(self.reject)
        layout.addWidget(buttons)

    def _browse(self, edit):
        path = QFileDialog.getExistingDirectory(self, tr('选择本地模型目录'),
                                                resolve_tool_reference(edit.text()) if edit.text() else str(gsv_root()))
        if path:
            edit.setText(path)

    def _save(self):
        for key in ("models_root", "funasr_path", "vad_path", "punc_path"):
            self.config[key] = self.edits[key].text().strip()
        self.config.setdefault("whisper_overrides", {})[self.size] = self.edits["whisper"].text().strip()
        try:
            self.config = migrate_model_settings(self.config)
            _atomic_json_write(shared_settings_path(), self.config)
        except (OSError, ValueError) as exc:
            warning_box(self, "配置未保存", str(exc), "用「浏览…」重选模型根目录后再保存。")
            return
        self.accept()


class AsrControls(QWidget):
    changed = Signal()

    def __init__(self, parent=None):
        super().__init__(parent)
        self._loading = False
        self._profiles = {}
        self._last_engine = "faster_whisper"
        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        form = QGridLayout()
        form.setHorizontalSpacing(12)
        form.setVerticalSpacing(12)
        self._form = form
        self._groups = []
        self._columns = 3
        self.engine = ScrollSafeComboBox()
        self.engine.addItem("Faster-Whisper", "faster_whisper")
        self.engine.addItem(tr('达摩 / FunASR'), "funasr")
        self.size = ScrollSafeComboBox()
        self.language = ScrollSafeComboBox()
        self.precision = ScrollSafeComboBox()
        self.device = ScrollSafeComboBox()
        # 数据值是协议值，显示文本可本地化：中文界面下若用 currentText() 回写草稿，
        # 会把「{值}（待验证）」这类展示文案存进训练草稿。
        for value in ("auto", "cuda", "cpu"):
            self.device.addItem(value, value)
        self.gpu = QLineEdit("0")
        self.gpu.setPlaceholderText(tr('CUDA卡号'))
        for index, (text, control) in enumerate(((tr('ASR模型'), self.engine), (tr('模型尺寸'), self.size),
                              (tr('ASR语种'), self.language), (tr('数据精度'), self.precision),
                              (tr('执行设备'), self.device), (tr('GPU卡号'), self.gpu))):
            control.setAccessibleName(text)
            control.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Fixed)
            if isinstance(control, ScrollSafeComboBox):
                control.setMinimumContentsLength(10)
                control.setSizeAdjustPolicy(control.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon)
            group = QWidget()
            fields = QVBoxLayout(group)
            fields.setContentsMargins(0, 0, 0, 0)
            fields.setSpacing(5)
            label = QLabel(text)
            label.setObjectName("outputHint")
            fields.addWidget(label)
            fields.addWidget(control)
            form.addWidget(group, index // 3, index % 3)
            self._groups.append(group)
        for column in range(3):
            form.setColumnStretch(column, 1)
        layout.addLayout(form)
        self.paths = WrappingPathLabel()
        self.paths.setWordWrap(True)
        self.paths.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.paths.setObjectName("outputHint")
        layout.addWidget(self.paths)
        self.configure = QPushButton(tr('配置共享模型目录…'))
        self.configure.setSizePolicy(QSizePolicy.Policy.Maximum, QSizePolicy.Policy.Fixed)
        self.configure.clicked.connect(self._configure)
        configure_row = QHBoxLayout()
        configure_row.setContentsMargins(0, 0, 0, 0)
        configure_row.addWidget(self.configure)
        configure_row.addStretch()
        layout.addLayout(configure_row)
        self.engine.currentIndexChanged.connect(self._engine_changed)
        for combo in (self.size, self.language, self.precision, self.device):
            combo.currentIndexChanged.connect(self._changed)
        self.gpu.textChanged.connect(self._changed)
        self.load({"engine": "faster_whisper", "model_size": "large-v3", "language": "zh",
                   "compute_type": "float16", "device": "auto", "gpu_index": "0"})

    def resizeEvent(self, event):
        super().resizeEvent(event)
        columns = 2 if self.width() < 660 else 3
        if columns == self._columns:
            return
        self._columns = columns
        for group in self._groups:
            self._form.removeWidget(group)
        for index, group in enumerate(self._groups):
            self._form.addWidget(group, index // columns, index % columns)
        for column in range(3):
            self._form.setColumnStretch(column, 1 if column < columns else 0)

    @staticmethod
    def _set(combo, value):
        value = str(value)
        index = combo.findData(value)
        if index < 0:
            index = combo.findText(value)
        if index < 0:
            combo.addItem(tr('{value0}（待验证）', value0=(value)), value)
            index = combo.count() - 1
        combo.setCurrentIndex(index)

    def _fill(self, combo, values, current, labels=None):
        combo.clear()
        for value in values:
            combo.addItem((labels or {}).get(value, value), value)
        self._set(combo, current)

    def _populate(self, data):
        engine = data.get("engine", "faster_whisper")
        fun = engine == "funasr"
        self._fill(self.size, ["large"] if fun else local_sizes(), data.get("model_size", "large" if fun else "large-v3"))
        self._fill(self.language, ["zh", "yue"] if fun else ["auto", "zh", "en", "ja", "ko", "yue"],
                   "ja" if data.get("language") == "jp" else data.get("language", "zh"), {"ja": "jp"})
        self._fill(self.precision, ["float32"] if fun else ["float32", "float16", "int8"],
                   data.get("compute_type", "float32" if fun else "float16"))
        self.size.setEnabled(not fun)
        self.precision.setEnabled(not fun)
        self._set(self.device, data.get("device", "auto"))
        self.gpu.setText(str(data.get("gpu_index", "0")))

    def load(self, data: dict):
        self._loading = True
        try:
            from voicepack_backend.training_drafts import portable_asr_settings
            self._saved_settings = portable_asr_settings(copy.deepcopy(data))
            self._profiles = copy.deepcopy(data.get("profiles", {}))
            self._last_engine = data.get("engine", "faster_whisper")
            self._set(self.engine, self._last_engine)
            self._populate(data)
            self.update_paths()
        finally:
            self._loading = False

    def settings(self):
        data = copy.deepcopy(self._saved_settings)
        data.update({"engine": self.engine.currentData(), "model_size": self.size.currentData(),
                "language": self.language.currentData(), "compute_type": self.precision.currentData(),
                "device": self.device.currentData(), "gpu_index": self.gpu.text().strip(),
                "profiles": copy.deepcopy(self._profiles)})
        from voicepack_backend.training_drafts import portable_asr_settings
        return portable_asr_settings(data)

    def parameters(self):
        settings = self.settings()
        data = {key: settings[key] for key in ("engine", "model_size", "language", "compute_type", "device", "gpu_index")}
        try:
            data["gpu_index"] = int(data["gpu_index"])
        except (TypeError, ValueError):
            pass  # The backend returns a concrete invalid-parameter message.
        data.update(model_parameters(data["engine"], data["model_size"]))
        return data

    def update_paths(self):
        try:
            data = self.parameters()
            self.paths.setText(tr('本地模型：{value0}', value0=(data["model_path"])))
            self.paths.setToolTip("\n".join(f"{key}: {data[key]}" for key in ("model_path", "vad_path", "punc_path")))
        except (OSError, ValueError, TypeError) as exc:
            self.paths.setText(tr('模型配置错误：{value0}', value0=(localize_message(str(exc)))))

    def _engine_changed(self, *_args):
        if self._loading:
            return
        previous = self._profiles.get(self._last_engine, {})
        previous = copy.deepcopy(previous) if isinstance(previous, dict) else {}
        previous.update({"model_size": self.size.currentData(),
            "language": self.language.currentData(), "compute_type": self.precision.currentData(),
            "device": self.device.currentData(), "gpu_index": self.gpu.text()})
        self._profiles[self._last_engine] = previous
        engine = self.engine.currentData()
        data = self._profiles.get(engine, {"language": self.language.currentData() or "zh"})
        self._loading = True
        try:
            self._populate({**data, "engine": engine})
            self._last_engine = engine
        finally:
            self._loading = False
        self._changed()

    def _changed(self, *_args):
        if not self._loading:
            self.update_paths()
            self.changed.emit()

    def _configure(self):
        try:
            dialog = ModelPathsDialog(self.size.currentData() or "large-v3", self)
        except (OSError, ValueError) as exc:
            warning_box(self, "模型配置不可读", str(exc), "再点「配置共享模型目录…」重试一次。")
            return
        if dialog.exec() == QDialog.DialogCode.Accepted:
            self._changed()
