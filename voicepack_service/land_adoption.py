# -*- coding: utf-8 -*-
"""陆战生成成果采纳（M6 服务侧）：任务终态后把真实产物登记回槽位。

与 Widgets 的 `LandResultCoordinator` 同一条语义，但跑在服务进程（QCoreApplication）：

- 只在任务**终态**时采纳；陆战一次提交一个条目，不需要 checkpoint 中途采纳；
- 采纳本身要校验/哈希真实文件，放串行线程池，不阻塞主线程的 IPC；
- `adopt_generated_result` 会逐条比对 `land_context` 里的冻结文本与当前槽位：
  生成期间台词被改或当前音频被换 → 只留历史，不覆盖（冲突如实上报）。
"""

from __future__ import annotations

import copy
from pathlib import Path

from PySide6.QtCore import QObject, QRunnable, QThreadPool, Signal, Slot

from voicepack_backend.storage import object_hash
from voicepack_backend.gsv_task_contract import TaskKind, TaskStatus


class _Signals(QObject):
    done = Signal(str, object, str)  # task_id, store|None, error


class _Adopt(QRunnable):
    def __init__(self, task_id, project, request, result, signals, adopter=None):
        super().__init__()
        self.task_id = task_id
        self.project = project
        self.request = request
        self.result = result
        self.signals = signals
        self.adopter = adopter

    def run(self):
        try:
            adopter = self.adopter
            if adopter is None:
                from voicepack_backend.land_voicepack import adopt_generated_result
                adopter = adopt_generated_result
            store = adopter(self.project, self.request, self.result)
            error = ""
        except Exception as exc:  # 采纳失败不能带走服务：原文进事件 detail
            store, error = None, str(exc)
        try:
            self.signals.done.emit(self.task_id, store, error)
        except RuntimeError:
            pass  # 服务退出一瞬间接收者可能已销毁


def adopt_air_generated_result(project, request, result):
    """Reuse inventory verification and the original Air ownership/text CAS."""
    from voicepack_backend.air_voicepack import ENABLED_LANGUAGES, apply_air_task_result
    from voicepack_backend.inference import validate_inference_items

    context = request.get("parameters", {}).get("air_context")
    if (not isinstance(context, dict) or context.get("language") not in ENABLED_LANGUAGES
            or not isinstance(context.get("items"), list) or not context["items"]):
        raise ValueError("空战生成任务缺少冻结条目及语言")
    checked = validate_inference_items(request, result, allow_pending=False, project_root=project)
    return apply_air_task_result(project, request, checked, context["language"])


class LandAdoption(QObject):
    """串行采纳终态结果；默认陆战，空战注入上下文键及原后端采纳函数。"""

    adopted = Signal(str, object, str)  # task_id, store, error
    settled = Signal()

    def __init__(self, manager, parent=None, *, context_key="land_context", adopter=None):
        super().__init__(parent)
        self.manager = manager
        self.context_key = context_key
        self.adopter = adopter
        self.pool = QThreadPool(self)
        self.pool.setMaxThreadCount(1)
        self._signals = _Signals(self)
        self._signals.done.connect(self._done)
        self._seen = set()
        self.pending = set()
        manager.record_changed.connect(self._record_changed)

    @Slot(str)
    def _record_changed(self, task_id):
        record = self.manager.get(task_id)
        if record is None or record.request.kind != TaskKind.INFERENCE:
            return
        # A checkpoint can contain finished WAVs even when the task was cancelled
        # or paused. Keep it for recovery without adopting it or masking the error.
        if record.status not in (TaskStatus.SUCCEEDED, TaskStatus.PARTIAL):
            return
        parameters = record.request.parameters
        if parameters.get("production_candidate_batch"):
            return  # A private candidate is adopted only by the user's explicit selection.
        if parameters.get("air_production_batch") and record.status != TaskStatus.SUCCEEDED:
            return
        context = parameters.get(self.context_key)
        if (not isinstance(context, dict) or not isinstance(context.get("items"), list)
                or not context["items"]):
            return
        result = record.result_data
        if not isinstance(result, dict) or not isinstance(result.get("items"), list):
            # 终态但没有产物清单（提交前失败/被取消）：没有可采纳的音频。
            return
        fingerprint = object_hash({"result": result, "status": str(record.status)})
        if (task_id, fingerprint) in self._seen:
            return
        self._seen.add((task_id, fingerprint))
        request = copy.deepcopy(record.request.to_dict(task_id))
        project = Path(request["project_path"]).resolve()
        self.pending.add(task_id)
        self.pool.start(_Adopt(task_id, project, request, copy.deepcopy(result), self._signals, self.adopter))

    @Slot(str, object, str)
    def _done(self, task_id, store, error):
        try:
            self.adopted.emit(task_id, store, error)
        finally:
            self.pending.discard(task_id)
            self.settled.emit()
