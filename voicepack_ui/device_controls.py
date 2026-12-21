"""Asynchronous device discovery and a shared, explicit device selector."""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

import copy
import html
import json
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QRunnable, QThreadPool, QTimer, Signal, QSize, Qt
from PySide6.QtWidgets import QApplication, QHBoxLayout, QLabel, QPushButton, QVBoxLayout, QWidget, QSizePolicy

from voicepack_backend.bundles import resolve_bundle
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_ui import theme
from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.device_preferences import (DEFAULT_SELECTION, DevicePreferencesStore,
    normalize_selection, preference_hub)


_PROBE_SETUP_ERRORS = (OSError, ValueError, KeyError, TypeError)

# 诊断块里"当前解释器"后面那串路径要能一眼读出边界（fig5：混在正文里像一堵墙）。
_INTERPRETER_MARKER = "当前解释器 "

# Qt 的 QSS 没有 line-height（设计文档 §1 已声明这条边界），多行提示要 1.5 倍行距
# 只能走富文本。实测同一字体：4 行纯文本 54px，`line-height:150%` 84px（=4×1.5×14）。
_DIAGNOSTIC_OPEN = '<div style="line-height:150%;">'
# 等宽段走 `FONT_MONO` 令牌（§8.8-2）。用 `<span style="font-family">` 而不是裸
# `<code>`：Qt 富文本里 `<code>` 取的是文档的 fixed 字体族，控制不到我们的回退链。
_MONO_OPEN = '<span style="font-family: %s;">' % theme.FONT_MONO_FAMILY


def diagnostic_html(lines) -> str:
    """把逐行诊断文本合成一个富文本标签内容：行距 150%，解释器路径段走等宽。

    输入仍是**纯文本**（tooltip 与无障碍要用），所以这里逐段 escape 后再包标签，
    绝不做字符串拼接式注入。
    """
    parts = []
    for line in lines:
        if not line:
            continue
        head, marker, tail = line.partition(_INTERPRETER_MARKER)
        if marker and tail:
            parts.append("%s%s%s</span>"
                         % (html.escape(head), html.escape(marker),
                            _MONO_OPEN + html.escape(tail)))
        else:
            parts.append(html.escape(line))
    return _DIAGNOSTIC_OPEN + "<br>".join(parts) + "</div>"


def _measured_evidence(value):
    rows = value if isinstance(value, list) else [value]
    verified = []
    for row in rows:
        if not isinstance(row, dict) or row.get("validated") is not True:
            continue
        info = row.get("resolved_device", {})
        logical = info.get("logical_device") if isinstance(info, dict) else None
        models, inputs = row.get("model_devices"), row.get("input_devices", [])
        if (logical in {"cpu", "cuda:0"} and isinstance(models, list) and models
                and isinstance(inputs, list) and all(value == logical for value in [*models, *inputs])):
            verified.append(row)
    return verified


def _precision_text(value):
    return {"float16": "FP16", "float32": "FP32", "bfloat16": "BF16", "float64": "FP64",
            "torch.float16": "FP16", "torch.float32": "FP32", "torch.bfloat16": "BF16",
            "torch.float64": "FP64", "16-mixed": "FP16混合", "bf16-mixed": "BF16混合",
            "32-true": "FP32", "32": "FP32", "16": "FP16"}.get(value, str(value) if value else "待核验")


def format_device_summary(record, evidence=None):
    """Describe a frozen request separately from measured model tensor evidence."""
    if record is None:
        return ""
    request = record.request
    kind = str(getattr(request.kind, "value", request.kind))
    if kind == "asr":
        return ""  # ASR has its own independent device settings and workflow.
    parameters = request.parameters
    selection = getattr(request, "device_selection", None) or parameters.get("device_selection")
    legacy_note = ""
    if not isinstance(selection, dict):
        from voicepack_backend.devices import legacy_selection
        try:
            selection = legacy_selection(parameters, kind)
        except ValueError as exc:
            selection = {"mode": "未确认"}
            legacy_note = str(exc)
    mode = selection.get("mode", "auto")
    requested = {"auto": "Auto", "cuda": "CUDA", "cpu": "CPU"}.get(mode, str(mode))
    if mode == "cuda":
        if selection.get("cuda_index") is not None:
            requested += " · 物理卡 " + str(selection["cuda_index"])
        if selection.get("device_id"):
            requested += " · " + selection["device_id"]
    requested_precision = parameters.get("gpt_precision") if kind == "gpt_train" else None
    requested_precision = requested_precision or ("float16" if parameters.get("is_half", True) else "float32")
    if mode == "cpu":
        requested_precision = "float32"
    lines = ["请求设备：" + requested + " · " + _precision_text(requested_precision)]
    if legacy_note:
        lines.append(legacy_note)
    data = record.result_data or {}
    resolved = data.get("resolved_device")
    if not isinstance(resolved, dict) or not resolved:
        lines.append("实际设备：尚未解析")
        return "\n".join(lines)
    task_id = getattr(record, "task_id", None)
    measured = [row for row in _measured_evidence(evidence) if row.get("task_id") == task_id]
    if not measured:
        measured = [row for row in _measured_evidence(data.get("device_evidence"))
                    if row.get("task_id") == task_id]
    info = {**resolved, **(measured[-1].get("resolved_device", {}) if measured else {})}
    verified = bool(measured)
    marker = "模型张量已实测" if verified else "已解析，等待模型核验"
    name = info.get("actual_device_name") or info.get("name") or info.get("mode", "未知")
    logical = info.get("actual_torch_device") or info.get("actual_device") or info.get("logical_device", "待核验")
    dtypes = sorted({value for row in measured for value in row.get("model_dtypes", [])
                     if str(value) in {"torch.float16", "torch.float32", "torch.bfloat16", "torch.float64"}})
    precision = ("模型张量 " + "/".join(_precision_text(value) for value in dtypes) if dtypes else
                 "张量精度待核验") if verified else "目标精度 " + _precision_text(info.get("effective_precision"))
    physical = " · 物理卡 " + str(info["physical_index"]) if info.get("physical_index") is not None else ""
    lines.append("实际设备（" + marker + "）：" + str(name) + physical + " · " + str(logical) + " · " + precision)
    identifier = info.get("actual_uuid") or info.get("device_id")
    if identifier and identifier != "cpu":
        lines.append("UUID／设备ID：" + str(identifier))
    if info.get("actual_visible_count") is not None:
        lines.append("任务可见CUDA卡数：" + str(info["actual_visible_count"]))
    if info.get("reason"):
        lines.append(str(info["reason"]))
    return "\n".join(lines)


def _device_summary_line(line):
    """Localize our structured receipt only; GPU names and raw details survive."""
    if line.startswith("请求设备："):
        body = line[len("请求设备："):]
        parts = body.split(" · ")
        if len(parts) >= 2:
            device = " · ".join(parts[:-1])
            if " · 物理卡 " in device:
                name, _, index = device.partition(" · 物理卡 ")
                ordinal, separator, identity = index.partition(" · ")
                device = tr("{device} · 物理卡 {index}", device=name, index=ordinal)
                if separator:
                    device += " · " + identity
            return tr("请求设备：{device} · {precision}", device=device,
                      precision=localize_message(parts[-1]))
    if line.startswith("实际设备（"):
        marker, _, body = line.partition("（")[2].partition("）：")
        parts = body.split(" · ")
        if len(parts) >= 3:
            name = " · ".join(parts[:-2])
            if " · 物理卡 " in name:
                device, _, index = name.rpartition(" · 物理卡 ")
                name = tr("{device} · 物理卡 {index}", device=device, index=index)
            precision = parts[-1]
            for prefix, key in (("模型张量 ", "模型张量 {precision}"),
                                ("目标精度 ", "目标精度 {precision}")):
                if precision.startswith(prefix):
                    precision = tr(key, precision=localize_message(precision[len(prefix):]))
                    break
            return tr("实际设备（{status}）：{device} · {logical} · {precision}",
                      status=localize_message(marker), device=name,
                      logical=parts[-2], precision=precision)
    if line.startswith("UUID／设备ID："):
        return tr("UUID／设备ID：{identifier}", identifier=line.partition("：")[2])
    if line.startswith("任务可见CUDA卡数："):
        return tr("任务可见CUDA卡数：{count}", count=line.partition("：")[2])
    return localize_message(line)


class _EvidenceSignals(QObject):
    completed = Signal(int, object)


class _DeviceEvidenceReader(QRunnable):
    def __init__(self, generation, task_dir, task_id, signals):
        super().__init__()
        self.generation, self.task_dir, self.task_id, self.signals = generation, Path(task_dir), task_id, signals

    def run(self):
        rows = []
        try:
            root = self.task_dir.resolve()
            directory = (root / "device_evidence").resolve()
            if directory.is_relative_to(root) and directory.is_dir():
                for path in sorted(directory.glob("process-*.jsonl"))[:32]:
                    if not path.resolve().is_relative_to(directory):
                        continue
                    with path.open("rb") as handle:
                        content = handle.read(256 * 1024).decode("utf-8", "replace")
                    for line in content.splitlines():
                        try:
                            row = json.loads(line)
                            if row.get("task_id") == self.task_id and _measured_evidence(row):
                                rows.append(row)
                        except (ValueError, AttributeError, TypeError):
                            continue
        except OSError:
            pass
        try:
            self.signals.completed.emit(self.generation, rows)
        except RuntimeError:
            pass


class TaskDeviceSummaryLabel(QLabel):
    """Compact task summary; tiny tensor receipts are read off the UI thread."""
    def __init__(self, parent=None, *, compact=False):
        super().__init__(parent)
        self._compact, self._full_text, self._display_lines = compact, "", []
        self.setWordWrap(not compact)
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored,
                           QSizePolicy.Policy.Fixed if compact else QSizePolicy.Policy.Preferred)
        self.setObjectName("taskDeviceSummary")
        self._record, self._evidence, self._generation, self._busy = None, [], 0, False
        self._terminal_read = False
        self._signals = _EvidenceSignals(self)
        self._signals.completed.connect(self._evidence_ready)
        self._timer = QTimer(self)
        self._timer.setInterval(2000)
        self._timer.timeout.connect(self._read_evidence)
        self.hide()

    def set_record(self, record):
        if getattr(record, "task_id", None) != getattr(self._record, "task_id", None):
            self._generation += 1
            self._evidence = []
            self._terminal_read = False
        self._record = record
        self._update_text()
        if record and (record.result_data or {}).get("resolved_device") and not self._terminal_read:
            if not self._timer.isActive():
                self._timer.start()
                self._read_evidence()
        else:
            self._timer.stop()

    def _update_text(self):
        text = format_device_summary(self._record, self._evidence)
        self._full_text = "\n".join(_device_summary_line(line) for line in text.splitlines())
        if self._compact:
            self._display_lines = self._compact_lines(text)
            self._render_compact()
        else:
            QLabel.setText(self, self._full_text)
        self.setToolTip(self._full_text)
        self.setAccessibleDescription(self._full_text)
        self.setVisible(bool(text))

    @staticmethod
    def _compact_lines(text):
        lines = []
        for line in text.splitlines():
            if line.startswith("请求设备："):
                parts = [part for part in line.split(" · ")
                         if not part.startswith(("GPU-", "index:"))]
                # Precision stays beside the mode even with a larger system
                # font; the physical ordinal can be elided into the tooltip.
                if len(parts) > 2:
                    display = _device_summary_line(parts[0] + " · " + parts[-1])
                    for detail in parts[1:-1]:
                        if detail.startswith("物理卡 "):
                            display = tr("{device} · 物理卡 {index}", device=display,
                                         index=detail[len("物理卡 "):])
                        else:
                            display += " · " + detail
                    lines.append(display)
                else:
                    lines.append(_device_summary_line(" · ".join(parts)))
            elif line.startswith("实际设备（"):
                marker, _, body = line.partition("（")[2].partition("）：")
                parts = body.split(" · ")
                lines.append(tr("实际设备：{device}", device=parts[0]))
                logical = next((part for part in parts if part == "cpu" or part.startswith("cuda:")), "待核验")
                precision = parts[-1].removeprefix("模型张量 ").removeprefix("目标精度 ")
                status = "已实测" if marker == "模型张量已实测" else "已解析，待模型核验"
                lines.append(tr("{status} · {logical} · {precision}",
                    status=localize_message(status), logical=logical,
                    precision=localize_message(precision)))
            elif line.startswith("UUID／设备ID："):
                lines.append("UUID：" + line.partition("：")[2])
            elif not line.startswith("任务可见CUDA卡数："):
                lines.append(_device_summary_line(line))
        return lines

    def _render_compact(self):
        metrics = self.fontMetrics()
        width = max(0, self.contentsRect().width())
        QLabel.setText(self, "\n".join(metrics.elidedText(line, Qt.TextElideMode.ElideRight, width)
                                       for line in self._display_lines))
        self.setMinimumHeight(self._compact_height())
        self.updateGeometry()

    def _compact_height(self):
        return (len(self._display_lines) * self.fontMetrics().lineSpacing() + theme.space("xs")
            if self._display_lines else 0)

    def text(self):
        # Keep full diagnostic text available to accessibility and callers;
        # QLabel paints the compact, width-aware version in the training card.
        return self._full_text

    def sizeHint(self):
        return QSize(0, self._compact_height()) if self._compact else super().sizeHint()

    def minimumSizeHint(self):
        return QSize(0, self._compact_height()) if self._compact else super().minimumSizeHint()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._compact:
            self._render_compact()

    def _read_evidence(self):
        if self._busy or self._record is None:
            return
        self._busy = True
        QThreadPool.globalInstance().start(_DeviceEvidenceReader(self._generation, self._record.task_dir,
            self._record.task_id, self._signals))

    def _evidence_ready(self, generation, rows):
        self._busy = False
        if generation != self._generation:
            return
        self._evidence = rows
        self._update_text()
        state = str(getattr(getattr(self._record, "status", ""), "value", getattr(self._record, "status", "")))
        if state not in {"queued", "preflighting", "running", "cancelling"}:
            self._terminal_read = True
            self._timer.stop()

    def shutdown(self):
        self._timer.stop()
        self._generation += 1
        self._record, self._evidence = None, []
        self._terminal_read = False
        self._update_text()


def _busy(manager):
    if manager is None:
        return False
    try:
        if getattr(manager, "_component_operation", False):
            return True
        return any(str(getattr(row.status, "value", row.status)) in {"preflighting", "running", "cancelling"}
            for row in manager.records())
    except (AttributeError, TypeError):
        return False


class DeviceInventoryCoordinator(QObject):
    """One short probe process at a time, deferred while a model task is active."""
    completed = Signal(str, object, str)
    progress = Signal(str, str)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.cache, self.pending = {}, {}
        self.process = None
        self._active = None
        self._stdout = bytearray()
        self._stderr = bytearray()
        self._timeout_error = ""
        self._closing = False
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.setInterval(60000)
        self.timer.timeout.connect(self._timeout)
        self.defer_timer = QTimer(self)
        self.defer_timer.setInterval(1000)
        self.defer_timer.timeout.connect(self._pump)

    @staticmethod
    def key_for(version):
        bundle = resolve_bundle(version, get_tool_paths().gsv_root)
        return str(bundle.runtime_python.resolve()) + "|" + version

    def request(self, version, manager=None, force=False):
        try:
            key = self.key_for(version)
        except _PROBE_SETUP_ERRORS as exc:
            # No usable route exists. Return a non-executable correlation key
            # and notify after callers have stored it; never choose a fallback.
            key = "unavailable|" + str(version)
            error = '设备检测不可用：{value0}' .format(value0=(str(exc)))
            QTimer.singleShot(0, lambda: self.completed.emit(key, {}, error)
                              if not self._closing else None)
            return key
        if key in self.cache and not force:
            QTimer.singleShot(0, lambda: self.completed.emit(key, copy.deepcopy(self.cache[key]), ""))
            return key
        if self._active and self._active[0] == key:
            self.progress.emit(key, '正在检测当前GSV运行时；不会加载语音模型。')
            return key
        self.pending[key] = (version, manager)
        self._pump()
        return key

    def _pump(self):
        if self._closing or self.process is not None or not self.pending:
            return
        key, (version, manager) = next(iter(self.pending.items()))
        if _busy(manager):
            self.progress.emit(key, '模型任务运行中，设备检测将在任务结束后执行。')
            self.defer_timer.start()
            return
        self.defer_timer.stop()
        del self.pending[key]
        try:
            if key != self.key_for(version):
                self.completed.emit(key, {}, '组件选择已变化，请重新检测当前运行环境。')
                QTimer.singleShot(0, self._pump)
                return
            bundle = resolve_bundle(version, get_tool_paths().gsv_root)
            from voicepack_backend.tool_paths import require_optional_gsv_runtime
            require_optional_gsv_runtime(bundle)
            python = bundle.runtime_python
            script = Path(__file__).resolve().parent.parent / "voicepack_backend" / "devices.py"
            if not python.is_file() or not script.is_file():
                raise ValueError('设备检测缺少当前GSV解释器或devices.py。')
            from voicepack_backend.application_paths import get_app_paths
            child_env = get_app_paths().child_environment()
        except _PROBE_SETUP_ERRORS as exc:
            self.cache.pop(key, None)
            self.completed.emit(key, {}, '设备检测不可用：{value0}' .format(value0=(str(exc))))
            QTimer.singleShot(0, self._pump)
            return
        self._stdout.clear()
        self._stderr.clear()
        self._timeout_error = ""
        self._active = (key, bundle)
        process = QProcess(self)
        self.process = process
        environment = QProcessEnvironment()
        for name, value in child_env.items():
            environment.insert(name, value)
        process.setProcessEnvironment(environment)
        process.setWorkingDirectory(str(script.parent.parent))
        process.readyReadStandardOutput.connect(self._read_stdout)
        process.readyReadStandardError.connect(self._read_stderr)
        process.finished.connect(self._finished)
        process.errorOccurred.connect(self._process_error)
        self.progress.emit(key, '正在检测当前GSV解释器、PyTorch和真实CUDA显卡（最长60秒）。')
        self.timer.start()
        process.start(str(python), ["-I", "-B", "-X", "utf8", str(script),
            "--probe", "--gsv-root", str(bundle.source_root)])

    def _read_stdout(self):
        if self.process:
            self._stdout.extend(bytes(self.process.readAllStandardOutput()))

    def _read_stderr(self):
        if self.process:
            self._stderr.extend(bytes(self.process.readAllStandardError()))

    def _timeout(self):
        if self.process:
            self._timeout_error = '设备检测超过60秒，已停止；请重新检测或明确选择CPU。'
            self.process.kill()

    def _process_error(self, error):
        if self.process and error == QProcess.ProcessError.FailedToStart:
            self._timeout_error = '设备检测启动失败：{value0}' .format(value0=(self.process.errorString()))
            self._finished(-1, QProcess.ExitStatus.CrashExit)

    def _finished(self, code, status):
        if self.process is None:
            return
        self.timer.stop()
        self._read_stdout()
        self._read_stderr()
        process, self.process = self.process, None
        key, bundle = self._active
        self._active = None
        inventory, error = {}, self._timeout_error
        try:
            if error:
                raise ValueError(error)
            if code != 0 or status != QProcess.ExitStatus.NormalExit:
                detail = self._stderr.decode("utf-8", "replace")[-4000:]
                try:
                    detail = json.loads(self._stdout.decode("utf-8", "replace").strip().splitlines()[-1]).get("error") or detail
                except (ValueError, IndexError, AttributeError):
                    pass
                raise ValueError(detail or '设备检测进程退出码：{value0}' .format(value0=(str(code))))
            output = self._stdout.decode("utf-8", "replace").strip()
            try:
                inventory = json.loads(output)
            except ValueError:
                inventory = json.loads(output.splitlines()[-1])
            if not isinstance(inventory, dict) or not isinstance(inventory.get("devices"), list):
                raise ValueError('设备检测返回格式无效。')
            interpreter = inventory.get("interpreter")
            if not isinstance(interpreter, str) or Path(interpreter).resolve() != bundle.runtime_python.resolve():
                raise ValueError('设备检测解释器与当前GSV后端不一致。')
            self.cache[key] = copy.deepcopy(inventory)
        except (OSError, ValueError, KeyError, TypeError, IndexError) as exc:
            error = str(exc)
            inventory = {}
            # 失败的检测不能留下旧的成功缓存：之后 force=False 的请求会把旧库存
            # 当成新结果重放，并清掉本次错误。
            self.cache.pop(key, None)
        process.deleteLater()
        if not self._closing:
            self.completed.emit(key, inventory, error)
            QTimer.singleShot(0, self._pump)

    def shutdown(self):
        self._closing = True
        self.pending.clear()
        self.timer.stop()
        self.defer_timer.stop()
        if self.process is not None:
            process, self.process = self.process, None
            process.kill()
            process.deleteLater()


def inventory_coordinator():
    app = QApplication.instance()
    coordinator = getattr(app, "_voicewt_device_inventory", None)
    if coordinator is None:
        coordinator = DeviceInventoryCoordinator(app)
        app._voicewt_device_inventory = coordinator
        app.aboutToQuit.connect(coordinator.shutdown)
    return coordinator


class DeviceControls(QWidget):
    selection_changed = Signal()
    inventory_changed = Signal()

    def __init__(self, parent=None, *, manager=None, ensure_identity=None, task_kind="inference"):
        super().__init__(parent)
        self.manager, self.ensure_identity, self.task_kind = manager, ensure_identity, task_kind
        self.project = None
        self.project_id = self.speaker_id = self.version = ""
        self.store, self.revision = None, 0
        self.inventory = {}
        self._selection = copy.deepcopy(DEFAULT_SELECTION)
        self._requires_confirmation = False
        self._note = self._error = self._probe_key = self._progress = ""
        self._routing_error = ""
        self._note = tr('尚未选择项目；设备检测不会加载语音模型。')
        self._loading = False
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(theme.space("xs"))
        row = QHBoxLayout()
        row.addWidget(QLabel(tr('计算设备')))
        self.mode_combo = ScrollSafeComboBox()
        self.mode_combo.setAccessibleName(tr('计算设备模式'))
        for label, mode in ((tr('Auto · 自动检测'), "auto"), (tr('CUDA · 选择显卡'), "cuda"), ("CPU · FP32", "cpu")):
            self.mode_combo.addItem(label, mode)
        row.addWidget(self.mode_combo)
        self.cuda_combo = ScrollSafeComboBox()
        self.cuda_combo.setAccessibleName(tr('真实CUDA显卡'))
        self.cuda_combo.setMinimumWidth(0)
        row.addWidget(self.cuda_combo, 1)
        self.refresh_button = QPushButton(tr('重新检测'))
        row.addWidget(self.refresh_button)
        self.confirm_button = QPushButton(tr('确认当前设备'))
        self.confirm_button.clicked.connect(self._mode_changed)
        row.addWidget(self.confirm_button)
        outer.addLayout(row)
        self.status_label = QLabel(tr('尚未选择项目；设备检测不会加载语音模型。'))
        # 诊断块归 `outputHint` 通道（meta 级、比表单标签浅一档），并用富文本拿 150%
        # 行距——四行挤在一起读不出行，是 fig5 点名的第一个问题。
        self.status_label.setObjectName("outputHint")
        self.status_label.setTextFormat(Qt.TextFormat.RichText)
        self.status_label.setWordWrap(True)
        self.status_label.setMinimumWidth(0)
        outer.addWidget(self.status_label)
        self.mode_combo.currentIndexChanged.connect(self._mode_changed)
        self.cuda_combo.currentIndexChanged.connect(self._cuda_changed)
        self.refresh_button.clicked.connect(lambda: self.detect(force=True))
        self.coordinator = inventory_coordinator()
        self.coordinator.completed.connect(self._probe_completed)
        self.coordinator.progress.connect(self._probe_progress)
        preference_hub().changed.connect(self._preference_changed)
        self._render()

    def set_context(self, project, project_id, speaker_id, version, legacy_candidates=None):
        root = Path(project).resolve()
        changed = self.project != root or self.project_id != project_id or self.speaker_id != speaker_id
        version_changed = self.version != version
        self.project, self.project_id, self.speaker_id, self.version = root, project_id, speaker_id, version
        if changed:
            self.store = DevicePreferencesStore(root, project_id, speaker_id)
            saved = self.store.load(legacy_candidates)
            self._selection, self.revision = saved["selection"], saved["revision"]
            self._requires_confirmation, self._note = saved["requires_confirmation"], saved["migration_note"]
        else:
            self.refresh_preferences()
        if changed or version_changed:
            self.inventory, self._error = {}, ""
            self._probe_key, self._routing_error = "", ""
            self._render()
            # 探测启动前的 bundle 解析与运行时校验是同步 IO（实测 ~0.7s），延迟到
            # 事件循环空闲再发起：打开项目先出界面，探测随后自动开始；探测结果
            # 本就经 completed/progress 信号异步回填，语义不变（2026-10-25 剖析）。
            QTimer.singleShot(0, lambda: self.detect(force=version_changed))

    def _probe_setup_failed(self, error):
        # Drop stale inventory/late-event ownership, preserve the user's saved
        # preference, and block CPU as well: a broken component is not a CUDA
        # detection failure that an explicit CPU choice can bypass.
        self._probe_key = self._progress = ""
        self.inventory = {}
        self._error = self._routing_error = "设备检测不可用：" + str(error)
        self._render()
        self.inventory_changed.emit()

    def detect(self, force=False):
        if not self.project or not self.version:
            return
        try:
            if force:
                self.refresh_preferences()
            self._probe_key = self.coordinator.key_for(self.version)
            self._error = self._routing_error = ""
            returned_key = self.coordinator.request(self.version, self.manager, force)
            if isinstance(returned_key, str):
                self._probe_key = returned_key
        except _PROBE_SETUP_ERRORS as exc:
            self._probe_setup_failed(exc)

    def refresh_preferences(self):
        if self.store is None or not self.store.path.is_file():
            return
        saved = self.store.load()
        if saved["revision"] != self.revision:
            self._selection, self.revision = saved["selection"], saved["revision"]
            self._requires_confirmation = False
            self._note = tr('已同步磁盘上的公共设备偏好。')
            self._render()
            self.selection_changed.emit()

    def _probe_progress(self, key, text):
        if key == self._probe_key:
            self._progress = text
            self._render()

    def _probe_completed(self, key, inventory, error):
        if key == self._probe_key:
            self._progress, self._error = "", error
            self._routing_error = error if error.startswith(("设备检测不可用：", "组件选择已变化，")) else ""
            self.apply_inventory(inventory)

    def apply_inventory(self, inventory):
        """Install a validated report; also supports deterministic UI verification."""
        self.inventory = copy.deepcopy(inventory)
        previous_fingerprint = self._selection.get("inventory_fingerprint")
        fingerprint = self.inventory.get("fingerprint")
        ordinal_changed = (self._selection["mode"] == "cuda" and self._selection.get("device_id")
            and not self._selection["device_id"].startswith("GPU-") and previous_fingerprint
            and fingerprint and fingerprint != previous_fingerprint)
        if ordinal_changed:
            self._requires_confirmation = True
            self._note = tr('显卡枚举已变化，已保存设备没有稳定UUID；请明确重新选择设备。')
        if self._selection["mode"] == "cuda":
            cards = self.inventory.get("devices", [])
            if not self._selection.get("device_id") and not self._requires_confirmation:
                matches = [card for card in cards if card.get("index") == self._selection.get("cuda_index") and card.get("verified") is True]
                if len(matches) == 1 and matches[0].get("device_id"):
                    self._selection["device_id"] = matches[0]["device_id"]
            card = next((row for row in cards if row.get("device_id") == self._selection.get("device_id")), None)
            if card:
                self._selection["cuda_index"] = card["index"]
        if inventory and not ordinal_changed:
            self._selection["inventory_fingerprint"] = fingerprint
        self._render()
        self.inventory_changed.emit()

    def selection(self):
        return copy.deepcopy(self._selection)

    def _mode_changed(self, *_):
        if self._loading:
            return
        mode = self.mode_combo.currentData()
        self._selection = {**copy.deepcopy(DEFAULT_SELECTION), "mode": mode,
            "inventory_fingerprint": self.inventory.get("fingerprint")}
        self._requires_confirmation = False
        if mode == "cuda":
            card = self.cuda_combo.currentData()
            if isinstance(card, dict) and card.get("device_id"):
                self._selection.update(device_id=card["device_id"], cuda_index=card["index"])
        self._note = tr('此设备选择用于当前说话人的训练与合成页面。')
        self._commit_choice()

    def _cuda_changed(self, *_):
        if self._loading:
            return
        card = self.cuda_combo.currentData()
        if not isinstance(card, dict) or not card.get("device_id"):
            return
        self._selection = {"mode": "cuda", "device_id": card["device_id"], "cuda_index": card["index"],
            "inventory_fingerprint": self.inventory.get("fingerprint")}
        self._requires_confirmation = False
        self._note = tr('已明确选择真实CUDA显卡。')
        self._commit_choice()

    def _commit_choice(self):
        try:
            self.save_preferences()
            self._error = ""
        except (OSError, ValueError) as exc:
            self._error = str(exc)
            if self.store and self.store.path.is_file():
                try:
                    self.refresh_preferences()
                except (OSError, ValueError):
                    pass
        self._render()
        self.selection_changed.emit()

    def save_preferences(self):
        if self.store is None:
            return True
        if self._requires_confirmation:
            raise ValueError(self._note)
        if self._selection["mode"] == "cuda" and not self._selection.get("device_id"):
            raise ValueError('请选择已检测的真实CUDA显卡。')
        if self.ensure_identity:
            self.ensure_identity()
        saved = self.store.load()
        if saved["revision"] == self.revision and self.revision and saved["selection"] == self._selection:
            return True
        self.revision = self.store.save(self._selection, self.revision)
        preference_hub().changed.emit(str(self.project), self.speaker_id, self.selection(), self.revision)
        return True

    def _preference_changed(self, project, speaker, selection, revision):
        if self.project and str(self.project) == project and self.speaker_id == speaker and revision > self.revision:
            self._selection, self.revision = normalize_selection(selection), revision
            self._requires_confirmation = False
            self._note, self._error = tr('已同步其他页面保存的公共设备偏好。'), ""
            self._render()
            self.selection_changed.emit()

    def effective_cpu(self):
        return self._selection["mode"] == "cpu" or (self._selection["mode"] == "auto" and bool(self.inventory)
            and not any(card.get("verified") is True for card in self.inventory.get("devices", [])))

    def request_values(self):
        selection = self.selection()
        if self.effective_cpu():
            device = "cpu"
        elif selection["mode"] == "cuda" and selection.get("cuda_index") is not None:
            device = "cuda:" + str(selection["cuda_index"])
        else:
            device = "cuda:0"
        return {"device_selection": selection, "device": device}

    def gate_reason(self, task_kind=None):
        if self._routing_error:
            return self._routing_error
        if self._requires_confirmation:
            return self._note
        if self._error and self._selection["mode"] != "cpu":
            return tr('设备设置或检测失败：{value0}', value0=(self._error))
        if self._selection["mode"] == "cuda":
            card = next((row for row in self.inventory.get("devices", []) if row.get("device_id") == self._selection.get("device_id")), None)
            if not card or card.get("verified") is not True:
                return tr('所选CUDA设备缺失或未通过检测，请重新检测并明确选择设备。')
        elif self._selection["mode"] == "auto" and not self.inventory:
            return self._progress or tr('设备检测尚未完成。')
        if self.effective_cpu() and self.inventory.get("cpu_verified") is False:
            return tr('当前GSV解释器的CPU张量运算未通过检测。')
        if (self.effective_cpu() and task_kind == "sovits_train" and self.version not in {"v5dev", "v5turbo"}
                and self.inventory.get("gloo_available") is False):
            return tr('当前旧版SoVITS的CPU训练需要gloo，但该运行时未提供gloo；此训练入口不可用。')
        return ""

    def _render(self):
        self._loading = True
        try:
            self.mode_combo.setCurrentIndex(self.mode_combo.findData(self._selection["mode"]))
            self.cuda_combo.clear()
            self.cuda_combo.addItem(tr('请选择已检测的显卡'), None)
            cards = self.inventory.get("devices", [])
            for card in cards:
                total = card.get("total_bytes")
                memory = "%.1f GiB" % (total / 1024 ** 3) if type(total) in (int, float) else tr('显存未知')
                label = "CUDA %s · %s · %s" % (card.get("index"), card.get("name", tr('未知显卡')), memory)
                if card.get("verified") is not True:
                    label += tr('（未通过检测）')
                self.cuda_combo.addItem(label, card)
            selected = next((index + 1 for index, row in enumerate(cards)
                if row.get("device_id") == self._selection.get("device_id")), 0)
            if not selected and self._selection.get("device_id"):
                self.cuda_combo.addItem(tr('已保存显卡当前不可用 · {value0}', value0=(self._selection["device_id"])), None)
                selected = self.cuda_combo.count() - 1
            self.cuda_combo.setCurrentIndex(selected)
            self.cuda_combo.setEnabled(self._selection["mode"] == "cuda")
            self.confirm_button.setVisible(self._requires_confirmation)
            lines = []
            if self._progress:
                lines.append(self._progress)
            if self.inventory:
                lines.append(tr('Python %s · PyTorch %s · CUDA构建 %s · 当前解释器 %s') % (self.inventory.get("python", tr('未知')), self.inventory.get("torch_version", tr('未知')),
                    self.inventory.get("cuda_build") or tr('无'), self.inventory.get("interpreter", tr('未知'))))
                for card in cards:
                    free = card.get("free_bytes")
                    capability = card.get("capability") or []
                    lines.append(tr('CUDA %s %s · 可用显存 %s · 计算能力 %s · 精度 %s%s') % (card.get("index"), card.get("name", tr('未知')),
                        "%.1f GiB" % (free / 1024 ** 3) if type(free) in (int, float) else tr('未知'),
                        ".".join(str(value) for value in capability) if isinstance(capability, (list, tuple)) else str(capability),
                        "/".join(card.get("supported_precisions", [])) or tr('未验证'), " · " + str(card["error"]) if card.get("error") else ""))
                if self.effective_cpu():
                    if self._selection["mode"] == "auto":
                        lines.append(tr('Auto检测未找到可用CUDA，当前任务将明确使用CPU。'))
            if self.effective_cpu():
                lines.append(tr('CPU任务使用FP32；CUDA半精度偏好保留。{value0}', value0=(tr("源码CPU训练分支仍待真实验收。") if self.task_kind == "training" else "")))
            lines.append(self._note)
            if self._error:
                lines.append(self._error)
            elif self._routing_error:
                lines.append(self._routing_error)
            localized = [localize_message(line) for line in lines if line]
            text = "\n".join(localized)
            self.status_label.setText(diagnostic_html(localized))
            self.status_label.setToolTip(json.dumps(self.inventory, ensure_ascii=False, indent=2) if self.inventory else text)
        finally:
            self._loading = False
