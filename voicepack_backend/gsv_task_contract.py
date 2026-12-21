"""Application task types; the Python 3.9 worker exchanges plain JSON only."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from pathlib import Path
from typing import Any


class TaskKind(StrEnum):
    ASR = "asr"
    INFERENCE = "inference"
    DATASET_1A = "dataset_1a"
    DATASET_1B = "dataset_1b"
    DATASET_1C = "dataset_1c"
    DATASET_ALL = "dataset_all"
    SOVITS_TRAIN = "sovits_train"
    GPT_TRAIN = "gpt_train"


class EventKind(StrEnum):
    STARTED = "started"
    PROGRESS = "progress"
    LOG = "log"
    RESULT = "result"
    ERROR = "error"


class TaskStatus(StrEnum):
    QUEUED = "queued"
    PREFLIGHTING = "preflighting"
    RUNNING = "running"
    CANCELLING = "cancelling"
    SUCCEEDED = "succeeded"
    PARTIAL = "partial"
    PAUSED = "paused"
    FAILED = "failed"
    CANCELLED = "cancelled"
    INTERRUPTED = "interrupted"


ACTIVE_STATUSES = frozenset({
    TaskStatus.QUEUED, TaskStatus.PREFLIGHTING, TaskStatus.RUNNING,
    TaskStatus.CANCELLING,
})


def training_order(status, created, retry_of, updated):
    """训练列表、泳道与审计共用。先看执行中，再看排队；历史按创建时间取最新。"""
    priority = 2 if status in ("running", "preflighting", "cancelling") else int(status == "queued")
    return priority, created or "", bool(retry_of), updated or ""


@dataclass(frozen=True)
class TaskRequest:
    kind: TaskKind
    project_id: str
    project_path: Path
    speaker_id: str
    gsv_version: str
    inputs: dict[str, Any]
    parameters: dict[str, Any]
    expected_outputs: tuple[Path, ...] = ()
    resume_from: Path | None = None
    dataset_id: str = ""
    relocation: dict[str, Any] = field(default_factory=dict)
    backend_bundle_id: str = ""
    device_selection: dict[str, Any] = field(default_factory=dict)
    postprocess_settings: dict[str, Any] = field(default_factory=dict)
    runtime_profile: dict[str, Any] = field(default_factory=dict)

    def to_dict(self, task_id: str = "") -> dict[str, Any]:
        result = {
            "schema_version": 1, "protocol_version": 1, "task_id": task_id,
            "kind": str(self.kind), "project_id": self.project_id,
            "project_path": str(self.project_path), "speaker_id": self.speaker_id,
            "gsv_version": self.gsv_version, "inputs": self.inputs,
            "parameters": self.parameters,
            "expected_outputs": [str(path) for path in self.expected_outputs],
            "dataset_id": self.dataset_id,
            "relocation": self.relocation,
        }
        if self.backend_bundle_id:
            result["backend_bundle_id"] = self.backend_bundle_id
        if self.device_selection:
            result["device_selection"] = self.device_selection
        if self.postprocess_settings:
            result["postprocess_settings"] = self.postprocess_settings
        if self.runtime_profile:
            result["runtime_profile"] = self.runtime_profile
        if self.resume_from is not None:
            result["resume_from"] = str(self.resume_from)
        return result

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> TaskRequest:
        return cls(
            kind=TaskKind(data["kind"]), project_id=data["project_id"],
            project_path=Path(data["project_path"]), speaker_id=data["speaker_id"],
            gsv_version=data["gsv_version"], inputs=dict(data["inputs"]),
            parameters=dict(data["parameters"]),
            expected_outputs=tuple(Path(path) for path in data.get("expected_outputs", [])),
            resume_from=Path(data["resume_from"]) if data.get("resume_from") else None,
            dataset_id=str(data.get("dataset_id", "")),
            relocation=dict(data.get("relocation") or {}),
            backend_bundle_id=str(data.get("backend_bundle_id") or ""),
            device_selection=dict(data.get("device_selection") or {}),
            postprocess_settings=dict(data.get("postprocess_settings") or {}),
            runtime_profile=dict(data.get("runtime_profile") or {}),
        )


@dataclass(frozen=True)
class TaskEvent:
    kind: EventKind
    task_id: str
    message: str = ""
    progress: float | None = None  # A measured fraction in [0, 1], or None.
    data: dict[str, Any] = field(default_factory=dict)
