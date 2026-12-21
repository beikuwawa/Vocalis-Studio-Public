"""Read TensorBoard scalars and epoch evidence without importing a training runtime.

TensorBoard samples keep their original step/value; epoch evidence remains the
authority for completed rounds and the existing weight-retention ranking.
"""

from __future__ import annotations

import json
import math
import re
import struct
import uuid
from pathlib import Path

SERIES_BY_VERSION = {
    "v2proplus": ("g", "d"), "v4": ("g",), "v5dev": ("g",),
    "v5turbo": ("g",), "gpt": ("total_loss",),
}
EVIDENCE_PREFIX = "VOICEWT_TRAIN_EPOCH "
_STREAM_PREFIX = re.compile(r"^\[(?:stdout|stderr)\]\s*")
_BATCH_LOSS = re.compile(r"(?:total_loss\s*[=:]|\[[^\[\]]*\d[^\[\]]*\]\s*$)", re.IGNORECASE)
_GPT_STEP = re.compile(r"\bEpoch\s+(\d+):\s*[\d.]+%\|[^|]*\|\s*(\d+)/(\d+)\s*\[[^\]]*?"
                       r"\btotal_loss_step=([-+.\deE]+)(?=[,\]\s])")


def _crc32c_table():
    result = []
    for value in range(256):
        for _bit in range(8):
            value = (value >> 1) ^ (0x82F63B78 if value & 1 else 0)
        result.append(value)
    return tuple(result)


_CRC32C = _crc32c_table()


def _masked_crc32c(payload):
    checksum = 0xFFFFFFFF
    for value in payload:
        checksum = _CRC32C[(checksum ^ value) & 0xFF] ^ (checksum >> 8)
    checksum ^= 0xFFFFFFFF
    return (((checksum >> 15) | (checksum << 17)) + 0xA282EAD8) & 0xFFFFFFFF


class _EventCursor:
    """Read complete TensorBoard TFRecords without importing its analysis stack."""

    def __init__(self, path):
        self.path = path
        self.offset = 0

    def load(self):
        from google.protobuf.message import DecodeError
        from tensorboard.compat.proto.event_pb2 import Event

        with self.path.open("rb") as stream:
            size = stream.seek(0, 2)
            stream.seek(self.offset)
            while size - stream.tell() >= 12:
                header = stream.read(12)
                if len(header) != 12:
                    break
                length, checksum = struct.unpack("<QI", header)
                if checksum != _masked_crc32c(header[:8]):
                    raise ValueError("TensorBoard 事件记录头校验失败：%s" % self.path)
                if size - stream.tell() < length + 4:
                    break  # The training process may still be writing this record.
                payload = stream.read(length)
                tail = stream.read(4)
                if len(payload) != length or len(tail) != 4:
                    break
                if struct.unpack("<I", tail)[0] != _masked_crc32c(payload):
                    raise ValueError("TensorBoard 事件记录校验失败：%s" % self.path)
                try:
                    event = Event.FromString(payload)
                except DecodeError as exc:
                    raise ValueError("TensorBoard 事件内容无效：%s" % self.path) from exc
                self.offset = stream.tell()
                yield event


def _tensor_scalar(tensor):
    from tensorboard.compat.proto import types_pb2 as types

    shape = tensor.tensor_shape
    if shape.unknown_rank or any(dim.size != 1 for dim in shape.dim):
        return None
    numeric = {types.DT_FLOAT: ("f", "float_val"), types.DT_DOUBLE: ("d", "double_val"),
               types.DT_INT32: ("i", "int_val"), types.DT_INT64: ("q", "int64_val"),
               types.DT_UINT32: ("I", "uint32_val"), types.DT_UINT64: ("Q", "uint64_val"),
               types.DT_BOOL: ("?", "bool_val"), types.DT_HALF: ("e", "half_val"),
               types.DT_BFLOAT16: ("H", "half_val")}
    layout = numeric.get(tensor.dtype)
    if layout is None:
        return None
    fmt, field = layout
    if tensor.tensor_content:
        if len(tensor.tensor_content) != struct.calcsize("<" + fmt):
            return None
        value = struct.unpack("<" + fmt, tensor.tensor_content)[0]
    else:
        values = getattr(tensor, field)
        value = values[0] if values else 0
        if tensor.dtype == types.DT_HALF:
            value = struct.unpack("<e", struct.pack("<H", value & 0xFFFF))[0]
    if tensor.dtype == types.DT_BFLOAT16:
        value = struct.unpack("<f", struct.pack("<I", (value & 0xFFFF) << 16))[0]
    return float(value)


def normalize_version(version: str) -> str:
    key = str(version).strip().lower()
    if key not in SERIES_BY_VERSION:
        raise ValueError("未知模型版本：%r（可用：%s）" % (version, "、".join(sorted(SERIES_BY_VERSION))))
    return key


def series_for(kind: str, version: str) -> tuple:
    return SERIES_BY_VERSION["gpt"] if str(kind) == "gpt_train" else SERIES_BY_VERSION[normalize_version(version)]


def _finite(value) -> bool:
    return type(value) in (int, float) and math.isfinite(float(value))


def rank_epoch_stability(records: list, metric: str) -> list:
    """Rank one task's real three-consecutive-epoch ranges; never rank audio."""
    by_epoch = {row["epoch"]: row for row in records}
    ranked = []
    for epoch, row in sorted(by_epoch.items()):
        window = [by_epoch.get(number) for number in range(epoch - 2, epoch + 1)]
        complete = all(item and metric in item["losses"] for item in window)
        values = [item["losses"][metric] for item in window] if complete else []
        ranked.append({"epoch": epoch, "loss": row["losses"].get(metric),
                       "range": max(values) - min(values) if complete else None,
                       "rank": None})
    ranked.sort(key=lambda row: (row["range"] is None, row["range"] or 0, row["epoch"]))
    last_range, last_rank = None, None
    for position, row in enumerate(ranked, 1):
        if row["range"] is None:
            continue
        if last_range != row["range"]:
            last_range, last_rank = row["range"], position
        row["rank"] = last_rank
    return ranked


class TrainingLossMonitor:
    """Incrementally follow one task's evidence or retained training log."""

    def __init__(self) -> None:
        self.reset("", "", None, "")

    def reset(self, kind: str = "", version: str = "", path=None, source_note: str = "") -> None:
        self.kind = str(kind)
        self.version = normalize_version(version) if kind != "gpt_train" and version else (
            "gpt" if kind == "gpt_train" else "")
        self.path = Path(path) if path else None
        self.source_note = str(source_note)
        self.offset = 0
        self._buffer = ""
        self.names = series_for(kind, version) if kind else ()
        self._records = {}
        self.completed_epochs = set()
        self.native_step_epochs = {}
        self._batch_bases = {0: 0}
        self._last_batch = None
        self.native_steps = {}
        self._pending_native_epoch = None
        self.has_step_samples = False
        self.error = ""

    def configure(self, kind: str, version: str, path, source_note: str = "") -> None:
        self.reset(kind, version, path, source_note)
        self.poll_to_end()

    def records(self) -> list:
        return [dict(self._records[epoch], losses=dict(self._records[epoch]["losses"]))
                for epoch in sorted(self._records)]

    @property
    def ready(self) -> bool:
        return any(row["complete"] for row in self._records.values())

    @property
    def missing_series(self) -> list:
        latest = self._records[max(self._records)] if self._records else None
        return [name for name in self.names if name not in latest["losses"]] if latest else []

    def point_count(self, name: str) -> int:
        return sum(row["complete"] and name in row["losses"] for row in self._records.values())

    def series(self) -> dict:
        rows = [row for row in self.records() if row["complete"]]
        return {name: [row["losses"][name] for row in rows] for name in self.names} if rows else {}

    @property
    def epochs(self) -> list:
        return [row["epoch"] for row in self.records() if row["complete"]]

    @property
    def steps(self) -> list:
        return [row["global_step"] for row in self.records() if row["complete"]]

    def latest(self) -> float | None:
        rows = [row for row in self.records() if row["complete"]]
        return rows[-1]["losses"][self.names[0]] if rows else None

    def latest_epoch(self) -> int | None:
        return self.epochs[-1] if self.epochs else None

    def latest_step(self) -> int | None:
        return self.steps[-1] if self.steps else None

    def poll(self) -> bool:
        if self.path is None or not self.path.is_file():
            return False
        try:
            size = self.path.stat().st_size
            if size < self.offset:
                self.offset = 0
                self._buffer = ""
                self._records.clear()
                self.completed_epochs.clear()
                self.native_step_epochs.clear()
                self._batch_bases = {0: 0}
                self._last_batch = None
                self.native_steps.clear()
                self._pending_native_epoch = None
                self.has_step_samples = False
            if size == self.offset:
                return False
            with self.path.open("rb") as handle:
                handle.seek(self.offset)
                chunk = handle.read(min(size - self.offset, 512 * 1024))
                self.offset = handle.tell()
        except OSError as exc:
            self.error = str(exc)
            return False
        text = (self._buffer + chunk.decode("utf-8", errors="replace"))
        lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
        self._buffer = lines.pop()
        changed = False
        for line in lines:
            changed = self._consume(line) or changed
        return changed

    def poll_to_end(self) -> bool:
        changed = False
        while self.path is not None and self.path.is_file():
            previous = self.offset
            changed = self.poll() or changed
            if self.offset == previous:
                break
        return changed

    def _consume(self, line: str) -> bool:
        line = _STREAM_PREFIX.sub("", str(line).strip())
        if line.startswith(EVIDENCE_PREFIX):
            return self._consume_evidence(line[len(EVIDENCE_PREFIX):])
        if line.startswith("{"):
            return self._consume_evidence(line)
        # Native completion markers are progress only; they contain no epoch means.
        if self.kind == "gpt_train":
            sample = _GPT_STEP.search(line)
            if sample:
                self._read_gpt_step(sample)
            end = re.search(r"\bEpoch\s+(\d+):\s+100(?:\.0+)?%\|[^|]*\|\s*(\d+)/(\d+)", line)
            if end and end[2] == end[3] and int(end[2]) > 0:
                self.completed_epochs.add(int(end[1]) + 1)
        elif self.kind == "sovits_train":
            end = re.search(r"====> Epoch:\s*(\d+)\s*$", line)
            if end:
                self.completed_epochs.add(int(end[1]))
        if self.kind == "sovits_train" and self.path and self.path.name == "train.log":
            # The native logger pairs Train Epoch with [losses..., global_step, lr].
            # Use the actual logged step to label existing TensorBoard samples.
            message = line.rsplit("\t", 1)[-1]
            previous = self._pending_native_epoch
            header = re.fullmatch(r"Train Epoch:\s*(\d+) \[[\d.]+%\]", message)
            self._pending_native_epoch = int(header.group(1)) if header else None
            if previous is not None and message.startswith("["):
                try:
                    values = json.loads(message)
                except ValueError:
                    values = []
                if isinstance(values, list) and len(values) >= 3 and type(values[-2]) is int:
                    self.native_step_epochs[values[-2]] = previous
        if _BATCH_LOSS.search(line):
            self.has_step_samples = True
        return False

    def _read_gpt_step(self, match):
        # Lightning refreshes tqdm twice: first with the previous batch's
        # postfix and then with the current metric. Ignore the stale repaint.
        epoch, batch, total = map(int, match.group(1, 2, 3))
        if epoch not in self._batch_bases or not 0 < batch <= total:
            return
        try:
            value = float(match[4])
        except ValueError:
            return
        if not math.isfinite(value):
            return
        step = self._batch_bases[epoch] + batch - 1
        previous = self._last_batch
        if previous is None and step != 0:
            return  # A truncated/resumed progress log does not prove global offsets.
        if batch == total:
            self._batch_bases[epoch + 1] = step + 1
        self._last_batch = step, value
        if previous and previous[0] != step and previous[1] == value:
            return
        self.native_step_epochs[step] = epoch + 1
        self.native_steps[step] = value

    def _consume_evidence(self, payload: str) -> bool:
        try:
            record = json.loads(payload)
        except ValueError:
            return False
        if not isinstance(record, dict) or record.get("event") != "epoch_completed":
            return False
        if record.get("kind", self.kind) != self.kind or record.get("rank", 0) != 0:
            return False
        epoch, step = record.get("epoch"), record.get("global_step")
        if type(epoch) is not int or epoch < 1:
            return False
        if step is not None and (type(step) is not int or step < 0):
            return False
        losses = record.get("losses")
        if not isinstance(losses, dict):
            return False
        keys = {"gpt": "total_loss"} if self.kind == "gpt_train" else {"g": "g", "d": "d"}
        means = {}
        for key, name in keys.items():
            if name not in self.names:
                continue
            stats = losses.get(key)
            if (isinstance(stats, dict) and type(stats.get("count")) is int
                    and stats["count"] > 0 and _finite(stats.get("mean"))):
                means[name] = float(stats["mean"])
        row = {"epoch": epoch, "global_step": step, "losses": means,
               "complete": all(name in means for name in self.names)}
        changed = self._records.get(epoch) != row
        self._records[epoch] = row
        self.completed_epochs.add(epoch)
        return changed


class TensorBoardLossMonitor:
    """Read each task's event files incrementally; retain epoch evidence for weights."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.path = None
        self.evidence_path = None
        self.kind = ""
        self.version = ""
        self._loaders = {}
        self._samples = {}
        self._gpt_indices = {}
        self._event_epochs = {}
        self._evidence = TrainingLossMonitor()
        self._cursor = ""
        self._sent = {}
        self._unlabelled = {}
        self._labels = ()
        self.error = ""

    def configure(self, kind, version, path, evidence_path, evidence=None):
        self.reset()
        self.kind, self.version = kind, normalize_version(version)
        self.path = Path(path) if path else None
        self.evidence_path = Path(evidence_path) if evidence_path else None
        if evidence is not None:
            self._evidence = evidence
        self.poll_to_end()

    def poll_to_end(self, evidence_path=None):
        if evidence_path is not None:
            self.evidence_path = Path(evidence_path)
        self.read_epochs(self.kind, self.version, self.evidence_path)
        for step, value in self._evidence.native_steps.items():
            self._gpt_step(step, value)
        self._evidence.native_steps.clear()
        if self.path is None or not self.path.is_dir():
            return
        pattern = "checkpoints/version_*/events.out.tfevents.*" if self.kind == "gpt_train" else "events.out.tfevents.*"
        paths = sorted(self.path.glob(pattern))
        self.error = ""
        for path in paths:
            cursor = self._loaders.get(path)
            if cursor is None:
                cursor = self._loaders[path] = _EventCursor(path)
            try:
                for event in cursor.load():
                    for value in event.summary.value:
                        tag = value.tag
                        is_loss = (tag in ("total_loss", "total_loss_step", "total_loss_epoch")
                                   if self.kind == "gpt_train" else tag.startswith("loss/"))
                        epoch_tag = "epoch" if self.kind == "gpt_train" else "vocalis/epoch"
                        if not is_loss and tag != epoch_tag:
                            continue
                        if value.HasField("simple_value"):
                            scalar = float(value.simple_value)
                        elif value.HasField("tensor"):
                            scalar = _tensor_scalar(value.tensor)
                            if scalar is None:
                                continue
                        else:
                            continue
                        if not math.isfinite(scalar):
                            continue
                        if tag == epoch_tag:
                            if scalar >= 0 and scalar.is_integer():
                                # Lightning writes zero-based epoch values alongside the actual step.
                                self._event_epochs[event.step] = int(scalar) + int(self.kind == "gpt_train")
                        elif self.kind == "gpt_train" and tag == "total_loss_step":
                            self._gpt_step(event.step, scalar, event.wall_time)
                        else:
                            self._samples.setdefault(tag, []).append(
                                {"step": event.step, "value": scalar, "wall_time": event.wall_time})
            except (OSError, ValueError) as exc:
                self.error = str(exc)

    def _gpt_step(self, step, value, wall_time=None):
        # A precise TensorBoard value supersedes a rounded progress display.
        tag = "total_loss_step"
        series = self._samples.setdefault(tag, [])
        index = self._gpt_indices.get(step)
        sample = {"step": step, "value": value, "wall_time": wall_time}
        if index is None:
            self._gpt_indices[step] = len(series)
            series.append(sample)
        elif series[index]["wall_time"] is None and sample != series[index]:
            series[index] = sample
            self._sent[tag] = min(index, self._sent.get(tag, 0))

    def records(self):
        return self._evidence.records()

    def weight_records(self):
        # Native Lightning reports the epoch mean alongside its zero-based epoch.
        # Never substitute a step sample, or infer an epoch from its position.
        records = {row["epoch"]: row for row in self.records()}
        if self.kind == "gpt_train":
            for sample in self._samples.get("total_loss_epoch", ()):
                epoch = self._event_epochs.get(sample["step"])
                if epoch is not None and "total_loss" not in records.get(epoch, {}).get("losses", {}):
                    records[epoch] = {"epoch": epoch, "global_step": sample["step"],
                                      "losses": {"total_loss": sample["value"]}, "complete": True}
        return [records[n] for n in sorted(records)]

    @property
    def completed_epochs(self):
        return self._evidence.completed_epochs

    def read_epochs(self, kind, version, path):
        if self._evidence.kind != kind or self._evidence.path != path:
            self._evidence.configure(kind, version, path)
        else:
            self._evidence.poll_to_end()
        return self._evidence.records()

    def snapshot(self, cursor=None):
        """Old callers get a full snapshot. The open chart requests only changed tails.

        The cursor is reader-local. Losing a reply, replacing a task or reconnecting
        therefore causes a fresh snapshot instead of splicing unrelated samples.
        """
        preferred = (("total_loss_step", "total_loss_epoch", "total_loss") if self.kind == "gpt_train"
                     else ("loss/g/total", "loss/d/total"))
        names = [tag for tag in preferred if tag in self._samples]
        names += sorted(tag for tag in self._samples if tag not in names)
        records = self.records()
        boundaries = {row["epoch"]: row["global_step"] for row in records
                      if row["global_step"] is not None}
        labels = (len(self._event_epochs), len(self._evidence.native_step_epochs), len(boundaries))
        incremental = bool(cursor) and cursor == self._cursor
        offsets = {}
        samples = {}
        def label(step):
            epoch = self._event_epochs.get(step, self._evidence.native_step_epochs.get(step))
            if epoch is None and self.kind == "sovits_train":
                for number, end in boundaries.items():
                    start = 0 if number == 1 else boundaries.get(number - 1)
                    # SoVITS writes the scalar before incrementing global_step.
                    if start is not None and start <= step < end:
                        return number
            return epoch

        for tag in names:
            series = self._samples[tag]
            start = self._sent.get(tag, 0) if incremental else 0
            if any((series[i]["step"], series[i]["wall_time"]) < (series[i-1]["step"], series[i-1]["wall_time"])
                   for i in range(max(1, start), len(series))):
                series.sort(key=lambda point: (point["step"], point["wall_time"]))
                if tag == "total_loss_step":
                    self._gpt_indices = {point["step"]: i for i, point in enumerate(series)}
                start = 0
            # The epoch can arrive after its scalar in a later log/TFRecord write.
            if labels != self._labels:
                start = min(start, self._unlabelled.get(tag, start))
            if start < len(series):
                offsets[tag] = start
                samples[tag] = [dict(point, epoch=label(point["step"])) for point in series[start:]]
                if cursor is not None:
                    if self._unlabelled.get(tag, start) >= start:
                        self._unlabelled.pop(tag, None)
                    for i, point in enumerate(samples[tag], start):
                        if point["epoch"] is None:
                            self._unlabelled.setdefault(tag, i)
                            break
        first = max((self._samples[tag][-1] for tag in names),
                    key=lambda point: point["step"], default=None)
        expected = (("total_loss_step", "total_loss_epoch") if self.kind == "gpt_train"
                    else ("loss/g/total", "loss/d/total") if self.version == "v2proplus"
                    else ("loss/g/total",))
        result = {"series_names": names,
                "series": {tag: [point["value"] for point in points] for tag, points in samples.items()},
                "series_steps": {tag: [point["step"] for point in points] for tag, points in samples.items()},
                "series_epochs": {tag: [point["epoch"] for point in points] for tag, points in samples.items()},
                "epochs": sorted(boundaries),
                "available_epochs": sorted(set(boundaries) | set(self._event_epochs.values()) | set(self._evidence.native_step_epochs.values())),
                "steps": [boundaries[number] for number in sorted(boundaries)],
                "latest": first["value"] if first else None,
                "latest_step": first["step"] if first else None,
                "latest_epoch": label(first["step"]) if first else None,
                "ready": bool(names),
                "source": "TensorBoard + worker.log" if self.kind == "gpt_train" and self._evidence.native_step_epochs else "TensorBoard",
                "event_files": [str(path) for path in self._loaders],
                "error": self.error,
                "missing_series": [tag for tag in expected if tag not in names] if names else []}
        if cursor is None:
            result["records"] = records
        else:
            if offsets or not incremental:
                self._cursor = uuid.uuid4().hex
                self._sent = {tag: len(self._samples[tag]) for tag in names}
                self._labels = labels
            result.update(cursor=self._cursor, splice_from=offsets)
        return result
