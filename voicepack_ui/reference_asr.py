"""Optional reference transcription on the existing application ASR queue."""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

from voicepack_backend.project_paths import project_descriptor_path

import copy
import hashlib
import json
import threading
import uuid
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPlainTextEdit, QPushButton, QToolButton, QVBoxLayout, QWidget

from voicepack_backend.asr import freeze_items, inspect_asr_request
from voicepack_backend.reference_audio import validate_reference_audio
from voicepack_backend.storage import file_hash
from voicepack_backend.tool_paths import get_tool_paths
from voicepack_ui.asr_controls import AsrControls
from voicepack_ui.controls import HelpBadge
from voicepack_backend.gsv_task_contract import ACTIVE_STATUSES, TaskRequest, TaskStatus
from voicepack_backend.training_drafts import TrainingDraftStore, default_asr


def reference_asr_language(code):
    return {"all_zh": "zh", "all_ja": "ja", "jp": "ja", "all_ko": "ko",
            "all_yue": "yue", "auto_yue": "yue"}.get(code, code)


class ReferenceAsrController(QObject):
    """Only explicit clicks submit; candidate writes are bound to an edit intent."""
    def __init__(self, dialog):
        super().__init__(dialog)
        self.dialog = dialog
        self.manager = dialog.manager
        self.task_id = self.last_task_id = ""
        self._generation = 0
        self._intent_id = uuid.uuid4().hex
        self._precheck_job = self._prepare_job = ""
        self._source_check_job = ""
        self._source_action = None
        self._cancel_prepare = threading.Event()
        self._applying = False
        self._candidate = None
        self._request_context = None
        self._precheck_ok = False
        self._settings_error = ""
        self._reason = tr('请选择有效参考音频。')
        self._closed = False
        self._build()
        dialog.asr_button.clicked.connect(self.start)
        dialog.editor_changed.connect(self._editor_changed)
        dialog.navigation_changed.connect(self._navigation_changed)
        dialog.audio_validation_changed.connect(self.refresh)
        dialog.gate_changed.connect(self._gate)
        dialog.coordinator.completed.connect(self._completed_io)
        if self.manager is not None and hasattr(self.manager, "get"):
            self.manager.record_changed.connect(self._task_changed)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._precheck)
        self.refresh()

    def _build(self):
        advanced = QWidget()
        layout = QVBoxLayout(advanced)
        layout.setContentsMargins(0, 0, 0, 0)
        self.toggle = QToolButton()
        self.toggle.setText(tr('识别设置'))
        self.toggle.setCheckable(True)
        layout.addWidget(self.toggle)
        self.controls = AsrControls()
        self.controls.configure.hide()  # No global model settings are changed here.
        self.controls.paths.hide()
        # Recognition language follows the card's language, never the project.
        self.controls._groups[2].hide()
        self.controls.language.setEnabled(False)
        self.controls.hide()
        layout.addWidget(self.controls)
        # 常驻长说明收进 ⓘ（P2-3）：这段文字建面板时写死、只在「识别设置」展开期间常驻，
        # 内容不随操作变化，所以正文留一句摘要，全文交给 HelpBadge（tooltip + 点击看全文）。
        # ⓘ 与摘要行同属面板原有的竖向布局，不新建容器；跟随摘要一起显隐。
        self.settings_hint = QLabel("临时调整只用于本次识别")
        self.settings_hint.setWordWrap(True)
        self.settings_hint.setObjectName("referenceHint")
        self.settings_hint.hide()
        layout.addWidget(self.settings_hint)
        self.settings_help = HelpBadge("默认沿用说话人的 ASR 设置；临时调整只用于本次识别，不修改训练设置。")
        self.settings_help.hide()
        layout.addWidget(self.settings_help, 0, Qt.AlignmentFlag.AlignLeft)
        self.toggle.toggled.connect(self.controls.setVisible)
        self.toggle.toggled.connect(self.settings_hint.setVisible)
        self.toggle.toggled.connect(self.settings_help.setVisible)
        self.controls.changed.connect(self._settings_changed)
        try:
            config = json.loads((project_descriptor_path(self.dialog.project)).read_text(encoding="utf-8"))
            document = TrainingDraftStore(self.dialog.project, config).load()
            settings = document["speakers"][self.dialog.speaker_id].get("asr") or default_asr(config["language"])
            self.controls.load(settings)
        except (OSError, ValueError, KeyError, TypeError) as exc:
            self._settings_error = tr('读取说话人 ASR 设置失败：{value0}', value0=(localize_message(str(exc))))
            self._reason = self._settings_error
        candidate = QWidget()
        box = QVBoxLayout(candidate)
        box.setContentsMargins(0, 0, 0, 0)
        hint = QLabel(tr('识别候选，请试听核对后决定是否替换现有文本。'))
        hint.setWordWrap(True)
        box.addWidget(hint)
        self.candidate_text = QPlainTextEdit()
        self.candidate_text.setReadOnly(True)
        self.candidate_text.setMaximumHeight(82)
        box.addWidget(self.candidate_text)
        buttons = QHBoxLayout()
        self.use_button, self.keep_button = QPushButton(tr('使用识别文本')), QPushButton(tr('保留原文'))
        buttons.addWidget(self.use_button)
        buttons.addWidget(self.keep_button)
        buttons.addStretch()
        box.addLayout(buttons)
        self.use_button.clicked.connect(self.use_candidate)
        self.keep_button.clicked.connect(self.keep_original)
        self.candidate_widget = candidate
        candidate.hide()
        self.dialog.attach_asr_panel(advanced=advanced, candidate=candidate)

    def _editor_visible(self):
        return not self.dialog._closed and self.dialog.stack.currentWidget() == self.dialog.editor_page

    def _locked(self):
        from voicepack_ui.reference_cards import _active_inference
        return self.dialog._locked or _active_inference(self.manager, self.dialog.project)

    def _values(self):
        return self.dialog.get_editor_values()

    def _context(self):
        values = self._values()
        return {"intent_id": self._intent_id, "generation": self._generation,
                "card_id": self.dialog._editing_id, "card_revision": self.dialog._editing_revision,
                "project_id": self.dialog.project_id, "speaker_id": self.dialog.speaker_id,
                "audio_path": str(Path(values["ref_audio_path"]).resolve()) if values["ref_audio_path"] else "",
                "prompt_lang": values["prompt_lang"],
                "text_sha256": hashlib.sha256(values["prompt_text"].encode("utf-8")).hexdigest()}

    def _matches(self, context):
        return bool(self._editor_visible() and context == self._context())

    def _editor_changed(self):
        if self._applying:
            return
        had_work = bool(self.task_id or self._prepare_job or self._source_check_job or self._candidate)
        self.invalidate()
        if had_work:
            self.dialog.asr_status.setText(tr('草稿已变化，旧识别结果不会覆盖当前内容。'))
        self.refresh()

    def _navigation_changed(self, page):
        self.invalidate()
        self._intent_id = uuid.uuid4().hex
        if page == "editor":
            self.refresh()

    def _settings_changed(self):
        self._settings_error = ""  # A deliberate temporary choice may repair an invalid saved profile.
        self.invalidate()
        self.refresh()

    def invalidate(self):
        self._generation += 1
        self._cancel_prepare.set()
        self._prepare_job = self._precheck_job = ""
        self._source_check_job = ""
        self._source_action = None
        self._precheck_ok = False
        self._candidate = None
        self.candidate_widget.hide()
        identifier, self.task_id = self.task_id, ""
        if identifier and self.manager is not None:
            record = self.manager.get(identifier)
            if record is not None and record.status in ACTIVE_STATUSES:
                self.manager.cancel(identifier)
        self._gate()

    def refresh(self):
        if self._closed or not self._editor_visible():
            return
        self._precheck_ok = False
        self._gate()
        self._timer.start(150)

    def _parameters(self):
        parameters = self.controls.parameters()
        parameters.update(purpose="reference_text", language=reference_asr_language(self._values()["prompt_lang"]))
        return parameters

    def _payload(self):
        values = self._values()
        path = Path(values["ref_audio_path"]).resolve()
        return {"schema_version": 1, "protocol_version": 1, "kind": "asr", "preview": True,
                "project_id": self.dialog.project_id, "project_path": str(self.dialog.project),
                "speaker_id": self.dialog.speaker_id, "gsv_version": self.dialog.version,
                "inputs": {"gsv_root": str(get_tool_paths().gsv_root), "audio_dir": str(path.parent),
                           "ref_audio_path": str(path)}, "parameters": self._parameters()}

    def _precheck(self):
        if self._closed or not self._editor_visible() or self.task_id or self._prepare_job:
            return
        valid, reason = self.dialog.audio_validation_state()
        if self._settings_error:
            self.dialog.asr_status.setText(tr('{value0}；可展开识别设置明确选择。', value0=(self._settings_error)))
            self._gate()
            return
        if valid is not True:
            self._reason = reason or tr('请选择有效参考音频。')
            self.dialog.asr_status.setText(localize_message(self._reason))
            self._gate()
            return
        try:
            payload = self._payload()
            self._check_context = self._context()
            self._precheck_job = self.dialog.coordinator.start(lambda: inspect_asr_request(payload))
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self._reason = str(exc)
            self.dialog.asr_status.setText(localize_message(self._reason))
            self._gate()

    def start(self):
        if (self._closed or not self._editor_visible() or self.task_id or self._prepare_job
                or self._source_check_job or not self._precheck_ok or not self.dialog._can_write()):
            return
        try:
            if self.dialog.ensure_identity:
                self.dialog.ensure_identity()
            payload, context = copy.deepcopy(self._payload()), self._context()
            payload["parameters"]["reference_context"] = copy.deepcopy(context)
            self._request_context = context
            self._cancel_prepare = threading.Event()
            cancelled = self._cancel_prepare
            path = Path(payload["inputs"]["ref_audio_path"])
            ffmpeg, version = get_tool_paths().ffmpeg, self.dialog.version
            def prepare():
                checked = validate_reference_audio(path, ffmpeg_path=ffmpeg, gsv_version=version,
                                                   cancelled=cancelled.is_set)
                inventory = freeze_items([path])
                audio = path.read_bytes()
                digest = hashlib.sha256(audio).hexdigest()
                if digest != checked["sha256"] or digest != inventory["items"][0]["sha256"]:
                    raise ValueError('准备识别时参考音频发生变化，请重新选择。')
                if cancelled.is_set():
                    raise ValueError('参考识别准备已取消。')
                payload["preview"] = False
                payload["inputs"].update(source_audio_path=str(path), source_audio_sha256=digest)
                return payload, inventory, audio
            self._prepare_job = self.dialog.coordinator.start(prepare)
            self.dialog.asr_status.setText(tr('正在冻结本次参考音频…'))
            self._gate()
        except (OSError, ValueError, TypeError, KeyError) as exc:
            self.dialog.asr_status.setText(tr('无法开始识别：{value0}', value0=(localize_message(str(exc)))))

    def _completed_io(self, identifier, value, error):
        if self._closed or self.dialog._closed:
            return
        if identifier == self._source_check_job:
            self._source_check_job = ""
            action, self._source_action = self._source_action, None
            if (not action or not self._matches(action["context"])
                    or self._locked() or self.dialog.busy):
                self._gate()
                return
            if error:
                self._candidate = None
                self.candidate_widget.hide()
                self._precheck_ok = False
                self.dialog.asr_status.setText(tr('参考音频已变化或无法读取：{value0}；旧识别保留在任务记录，请重新选择音频。', value0=(localize_message(error))))
            elif action["action"] == "use" or not self._values()["prompt_text"].strip():
                self._write_text(action["text"])
            else:
                self._candidate = {key: action[key] for key in ("text", "context", "task_id", "source_sha256")}
                self.candidate_text.setPlainText(action["text"])
                self.candidate_widget.show()
                self.dialog.asr_status.setText(tr('识别完成，原文保持不变；请核对候选文本。'))
            self._gate()
        elif identifier == self._precheck_job:
            self._precheck_job = ""
            if not self._matches(self._check_context):
                return
            self._precheck_ok = not error and bool(value and value.get("ok"))
            self._reason = error or "；".join(value.get("errors", [])) if value else error or tr('识别预检失败。')
            if self._precheck_ok:
                p = self._parameters()
                self._reason = tr('%s · %s · %s；仅点击后识别，请核对结果。') % (p["engine"], p["model_size"], p["language"])
            self.dialog.asr_status.setText(localize_message(self._reason))
            self._gate()
        elif identifier == self._prepare_job:
            self._prepare_job = ""
            if not self._matches(self._request_context) or self._locked():
                return
            if error:
                self.dialog.asr_status.setText(tr('识别准备失败：{value0}', value0=(localize_message(error))))
                self._gate()
                return
            try:
                payload, inventory, audio = value
                self.task_id = self.manager.submit(TaskRequest.from_dict(payload), inventory=inventory, reference_audio=audio)
                self.last_task_id = self.task_id
                self.dialog.asr_status.setText(tr('识别已排队；可继续编辑，变更将取消本次识别。'))
            except (OSError, ValueError, TypeError, RuntimeError) as exc:
                self.dialog.asr_status.setText(tr('识别未提交：{value0}', value0=(localize_message(str(exc)))))
            self._gate()

    def _task_changed(self, identifier):
        if identifier != self.task_id or self._closed:
            return
        record = self.manager.get(identifier)
        if record is None:
            return
        if record.status in ACTIVE_STATUSES:
            messages = {TaskStatus.QUEUED: tr('等待识别…'), TaskStatus.PREFLIGHTING: tr('正在检查识别环境…'),
                        TaskStatus.RUNNING: tr('识别中…'), TaskStatus.CANCELLING: tr('正在停止识别…')}
            self.dialog.asr_status.setText(messages[record.status] + localize_message(record.message or ""))
            self._gate()
            return
        self.task_id = ""
        if not self._matches(self._request_context):
            self._gate()
            return
        if record.status != TaskStatus.SUCCEEDED:
            self.dialog.asr_status.setText(tr('识别未完成：{value0}', value0=(localize_message(record.error or record.message))))
            self._gate()
            return
        text = record.result_data.get("text", "")
        if not isinstance(text, str) or not text.strip():
            self.dialog.asr_status.setText(tr('识别结果没有有效文本；原文保持不变。'))
        else:
            self._check_current_source("result", text=text, task_id=identifier,
                expected_sha=record.request.inputs.get("source_audio_sha256", ""))
        self._gate()

    def _check_current_source(self, action, *, text, task_id, expected_sha):
        """A same-path external replacement must not inherit old ASR text."""
        context = self._context()
        path = Path(context["audio_path"])
        self._source_action = {"action": action, "text": text, "task_id": task_id,
            "source_sha256": expected_sha, "context": context}
        def verify():
            if not expected_sha:
                raise ValueError('识别请求缺少音频校验值')
            before = path.stat()
            if not path.is_file() or before.st_size > 64 * 1024 * 1024:
                raise ValueError('音频不存在、不是文件或超过现有64 MB限制')
            digest = file_hash(path)
            after = path.stat()
            if (digest != expected_sha or before.st_size != after.st_size
                    or before.st_mtime_ns != after.st_mtime_ns):
                raise ValueError('当前文件与本次识别音频SHA-256不一致')
            return True
        self._source_check_job = self.dialog.coordinator.start(verify)
        self.dialog.asr_status.setText(tr('正在核对当前音频与识别快照…'))
        self._gate()

    def _write_text(self, text):
        self._applying = True
        try:
            self.dialog.text_edit.setPlainText(text)
        finally:
            self._applying = False
        self._candidate = None
        self.candidate_widget.hide()
        self.dialog.asr_status.setText(tr('识别文本已填入，请试听核对；尚未保存卡片。'))

    def use_candidate(self):
        if (self._candidate and not self._source_check_job
                and self._matches(self._candidate["context"]) and self.dialog._can_write()):
            candidate = self._candidate
            self._check_current_source("use", text=candidate["text"], task_id=candidate["task_id"],
                expected_sha=candidate["source_sha256"])

    def keep_original(self):
        # A quick "keep" click supersedes a pending asynchronous candidate use.
        self._source_check_job = ""
        self._source_action = None
        self._candidate = None
        self.candidate_widget.hide()
        self.dialog.asr_status.setText(tr('已保留原文；识别结果保留在任务记录中。'))
        self._gate()

    def _gate(self):
        if self._closed:
            return
        if self.dialog.busy and (self.task_id or self._prepare_job or self._source_check_job or self._candidate):
            # Save freezes the current form. A late result must not edit that
            # form while its older snapshot is being committed and navigated.
            self.invalidate()
            self.dialog.asr_status.setText(tr('正在保存卡片；识别结果保留在任务记录，不改写本次保存内容。'))
            return
        enabled = (self._editor_visible() and not self._locked() and not self.dialog.busy
                   and self.manager is not None and hasattr(self.manager, "submit"))
        self.dialog.asr_button.setEnabled(enabled and self._precheck_ok and not self.task_id
                                         and not self._prepare_job and not self._source_check_job)
        self.controls.setEnabled(enabled)
        self.use_button.setEnabled(enabled and bool(self._candidate) and not self._source_check_job)
        self.keep_button.setEnabled(bool(self._candidate))
        if self._locked() and self.task_id:
            self.invalidate()

    def shutdown(self):
        self.invalidate()
        self._closed = True
        self._timer.stop()
        for signal, slot in ((self.dialog.coordinator.completed, self._completed_io),
                             (getattr(self.manager, "record_changed", None), self._task_changed)):
            if signal is None:
                continue
            try:
                signal.disconnect(slot)
            except (RuntimeError, TypeError):
                pass
