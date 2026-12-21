"""A small visible-page owner for the application's existing inference session.

No process or task queue is created here. The TaskManager owns scheduling,
input freezing, content checks, session identity and the five-minute idle job.
"""
from __future__ import annotations

from voicepack_backend.ui_i18n import tr, localize_message

import copy
import hashlib
import json
import time
import uuid

from PySide6.QtCore import QEvent, QTimer, Qt, QSize
from PySide6.QtWidgets import QHBoxLayout, QLabel, QPushButton, QSizePolicy, QWidget
from shiboken6 import isValid


_WARMING_STATES = {"starting", "warming", "preflighting", "checking", "loading"}


class _SessionStatusLabel(QLabel):
    """Keep the toolbar one line; retain the complete phase in its tooltip."""
    def __init__(self):
        super().__init__()
        self._full_text = ""
        self.setMinimumWidth(0)
        self.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)

    def setText(self, text):
        self._full_text = str(text)
        self._render()

    def text(self):
        return self._full_text

    def _render(self):
        QLabel.setText(self, self.fontMetrics().elidedText(self._full_text.replace("\n", " "),
            Qt.TextElideMode.ElideRight, max(0, self.contentsRect().width())))

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._render()

    def sizeHint(self):
        return QSize(240, self.fontMetrics().height())

    def minimumSizeHint(self):
        return QSize(0, self.fontMetrics().height())


class InferenceSessionControls(QWidget):
    """Prewarm only an actually visible, valid制作 page; never synthesize audio."""

    def __init__(self, page, *, manager, request_factory, changed, debounce_ms=600):
        super().__init__(page)
        self.page, self.manager, self.request_factory = page, manager, request_factory
        self.owner = "制作页-" + uuid.uuid4().hex
        self._visible = False
        self._suppressed = False
        self._last_requested = ""
        self._state = {}
        self._state_received_at = None
        self._warm_started = None
        self._supported = all(callable(getattr(manager, method, None)) for method in (
            "request_prewarm", "set_inference_page_visible", "release_inference_session"))
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(8)
        self.status = _SessionStatusLabel()
        self.status.setText(tr('推理会话 · 待配置模型与参考'))
        layout.addWidget(self.status, 1)
        self.release_button = QPushButton(tr('释放'))
        self.release_button.setToolTip(tr('释放推理会话和显存；下次生成或重新进入制作页再加载。'))
        self.release_button.setEnabled(False)
        self.release_button.clicked.connect(self.release)
        layout.addWidget(self.release_button)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(debounce_ms)
        self._debounce.timeout.connect(self._warm)
        self._elapsed = QTimer(self)
        self._elapsed.setInterval(400)
        self._elapsed.timeout.connect(self._render_state)
        self.page.installEventFilter(self)
        changed.connect(self.settings_changed)
        signal = getattr(manager, "session_changed", None)
        if signal is not None:
            signal.connect(self._session_changed)
        if not self._supported:
            # Existing manager test doubles and the diagnostic one-shot path
            # need no independent UI backend or a pretend warming indicator.
            self.hide()
        snapshot = getattr(manager, "session_snapshot", None)
        if callable(snapshot):
            self._session_changed(snapshot())

    @staticmethod
    def configuration_key(request):
        """Cheap UI debounce only; the worker checks all content identities.

        Target text/seed/quality parameters do not cause model/frontend
        initialization. They remain in the exact per-generation request.
        Large model and audio files are never hashed on the GUI thread.
        """
        parameters = request.parameters
        keys = ("prompt_text", "prompt_lang", "text_lang", "aux_ref_audio_paths",
            "ref_text_free", "device", "device_selection", "is_half",
            "use_cuda_graph", "use_flash_attention")
        scope = {"project": str(request.project_path), "project_id": request.project_id,
            "speaker_id": request.speaker_id, "version": request.gsv_version,
            "bundle": request.backend_bundle_id, "inputs": request.inputs,
            "device_selection": request.device_selection,
            "parameters": {key: parameters.get(key) for key in keys}}
        return hashlib.sha256(json.dumps(scope, ensure_ascii=False, sort_keys=True,
            default=str).encode("utf-8")).hexdigest()

    def eventFilter(self, watched, event):
        if not isValid(self):
            return False
        # Qt can deliver final hide/child events while Python cycle collection
        # has already cleared a widget wrapper's attributes.
        if watched is getattr(self, "page", None):
            if event.type() == QEvent.Type.Show:
                QTimer.singleShot(0, self._entered)
            elif event.type() in (QEvent.Type.Hide, QEvent.Type.Close):
                self.suspend()
        return super().eventFilter(watched, event)

    def _entered(self):
        if (not isValid(self) or not isValid(self.page)
                or not self._supported or not self.page.isVisible()
                or getattr(self.page, "_closed", False)):
            return
        if not self._visible:
            self._visible = True
            self._suppressed = False
            self._last_requested = ""
            self.manager.set_inference_page_visible(self.owner, True)
        if self._state.get("state", self._state.get("status", "")) in _WARMING_STATES:
            self._elapsed.start()
        self.settings_changed()

    def suspend(self):
        self._debounce.stop()
        self._elapsed.stop()
        if self._visible and self._supported:
            self.manager.set_inference_page_visible(self.owner, False)
        self._visible = False

    def settings_changed(self, *_):
        if not self._supported or getattr(self.page, "_loading", False):
            return
        if self.page.isVisible() and not self._visible and not getattr(self.page, "_closed", False):
            self._entered()
            return
        if not self._visible or not self.page.isVisible() or self._suppressed:
            return
        self._debounce.start()

    def _warm(self):
        if (not self._supported or not self._visible or not self.page.isVisible()
                or self._suppressed or getattr(self.page, "_closed", False)):
            return
        try:
            request = self.request_factory()
            key = self.configuration_key(request)
            if key == self._last_requested:
                return
            # The manager freezes prewarm input in a session-private directory.
            # It alone decides when the serial GPU queue permits initialization.
            accepted = self.manager.request_prewarm(request, self.owner)
            if accepted is not False:
                self._last_requested = key
        except (OSError, ValueError, RuntimeError) as exc:
            self.status.setText(tr('推理会话 · {value0}', value0=(localize_message(str(exc)))))
            self.status.setToolTip(str(exc))

    def generation_started(self):
        """An explicit real generation may start again after manual release."""
        self._suppressed = False
        # Actual submit drives the queue. Do not submit a redundant prewarm
        # behind it or create a second worker through this UI hook.
        self._debounce.stop()
        try:
            self._last_requested = self.configuration_key(self.request_factory())
        except (OSError, ValueError, RuntimeError):
            pass

    def release(self):
        if not self._supported:
            return
        accepted = self.manager.release_inference_session()
        if accepted is False:
            return
        self._suppressed = True
        self._debounce.stop()
        self._last_requested = ""
        self.status.setText(tr('推理会话 · 已释放；下次生成或重新进入时加载'))

    def _session_changed(self, value):
        if not isinstance(value, dict):
            return
        self._state = copy.deepcopy(value)
        self._state_received_at = time.monotonic()
        state = self._state.get("state", self._state.get("status", ""))
        if state in _WARMING_STATES:
            if self._warm_started is None:
                self._warm_started = self._state_received_at
            if self._visible:
                self._elapsed.start()
        else:
            self._elapsed.stop()
            self._warm_started = None
        self._render_state()

    def _render_state(self):
        state = self._state.get("state", self._state.get("status", ""))
        names = {"starting": tr('启动中'), "warming": tr('预热中'), "preflighting": tr('预检中'),
            "checking": tr('环境核验中'), "loading": tr('加载中'), "ready": tr('就绪'),
            "running": tr('生成中'), "busy": tr('处理中'), "releasing": tr('正在释放'), "closing": tr('正在释放'),
            "released": tr('已释放'), "closed": tr('未预热'), "stopped": tr('未预热'),
            "failed": tr('预热失败'), "error": tr('预热失败'), "unhealthy": tr('会话失效'), "queued": tr('等待GPU队列'),
            "waiting": tr('等待GPU队列'), "idle": tr('待预热')}
        pieces = [tr('推理会话'), names.get(state, state or tr('待配置模型与参考'))]
        raw_phase = self._state.get("phase")
        phase_names = {"initialization": tr('模型、语言前端与参考预热'), "ready": "",
            "request": "", "cleanup": "", "released": "", "imports": tr('导入运行环境'),
            "models": tr('加载模型'), "reference": tr('准备参考条件'), "frontend": tr('初始化语言前端')}
        phase = (self._state.get("message") if state in {"failed", "error", "unhealthy"}
                 else phase_names.get(raw_phase, raw_phase) or self._state.get("message"))
        if phase in {'推理会话就绪', '会话已释放', '正在执行单条生成', '未预热'}:
            phase = ""
        if phase and str(phase) != pieces[-1]:
            pieces.append(localize_message(str(phase)))
        elapsed = self._state.get("elapsed_seconds", self._state.get("elapsed"))
        if isinstance(elapsed, (int, float)) and elapsed >= 0 and state not in {"closed", "released", "idle"}:
            # The helper reports session lifetime, not this request's duration.
            # Advance from its latest observation during long initialization
            # without needing another backend progress event.
            if state in _WARMING_STATES and self._state_received_at is not None:
                elapsed += max(0., time.monotonic() - self._state_received_at)
            pieces.append(tr('会话运行 %.1f秒') % elapsed)
        elif state in _WARMING_STATES and self._warm_started is not None:
            pieces.append(tr('预热 %.1f秒') % max(0., time.monotonic() - self._warm_started))
        if self._suppressed and state in {"released", "closed", "stopped", "idle"}:
            pieces.append(tr('下次生成或重新进入时加载'))
        self.status.setText(" · ".join(pieces))
        self.status.setToolTip(json.dumps(self._state, ensure_ascii=False, indent=2, default=str))
        self.release_button.setEnabled(state in {"starting", "warming", "preflighting",
            "checking", "loading", "ready", "idle", "queued", "waiting"} and
            bool(self._state.get("session_id") or self._state.get("pid") or state not in {"idle", "queued", "waiting"}))
