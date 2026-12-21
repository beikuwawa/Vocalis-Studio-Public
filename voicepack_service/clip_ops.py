"""工具枢纽 · 视频裁剪（原 `voicepack_ui/clip_tool_page.py` 的服务侧）。

对齐旧页面的能力清单：素材库（根目录读写 / 说话人文件夹 / 导入）、
probe / 缩略图 / filmstrip / 静音检测、时间轴（复用纯逻辑 `ClipTimelineModel`）、
台词表（每段文本 + 导出勾选）、唯一命名预览、导出（WAV 或 stream copy，可取消）。

分工纪律：
- 时间轴语义**不重写**：`ClipTimelineModel` 原样在服务里跑，op 只是它的翻译层；
- 帧图/缩略图**不进 IPC**：`make_thumbnail` / `make_filmstrip` 写文件，
  信封只回 `{path, sha256, frames}`；
- 导出/探测/静音检出都是作业（ffmpeg/ffprobe 秒级到分钟级），进度走
  `tools.clip.state`；服务串行线程不能被这些动作冻住。
"""

from __future__ import annotations

import hashlib
import json
import logging
import math
import os
import shutil
import subprocess
import tempfile
from collections import OrderedDict
from pathlib import Path

from voicepack_backend import video_clip_service as clip_backend
from voicepack_service.project_ops import ProjectOpsError
from voicepack_service.tools_job import JobRunner

_LOGGER = logging.getLogger("vocalis.clip_ops")

#: 素材库扫描上限（只投影名字/时长/大小）。
ASSET_LIMIT = 300
#: 静音检出的默认值/命令/正则唯一来源已下沉到 voicepack_backend.video_clip_service
#: （任务 D · M5）：这里只保留后处理门限（过短语音丢弃、相邻段合并）。
DEFAULT_NOISE_DB = clip_backend.SILENCE_DEFAULT_NOISE_DB
DEFAULT_MIN_SILENCE_MS = clip_backend.SILENCE_DEFAULT_MIN_MS
MIN_SPEECH_MS = 300
MERGE_GAP_MS = 150
#: 每个素材各留一份 ClipTimelineModel（段表 + 撤销栈）。超过上限按 LRU 淘汰，
#: 永远保留当前素材——切回旧素材时段数与撤销栈都还在，不用重做。
MODEL_CACHE_LIMIT = 12


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        for chunk in iter(lambda: handle.read(1 << 20), b""):
            digest.update(chunk)
    return digest.hexdigest()


def unique_target(target: Path, limit: int = 1000) -> Path:
    """落盘不覆盖：撞名按 -2/-3 顺延（唯一实现在 video_clip_service）。"""
    try:
        return clip_backend.unique_clip_target(target, limit)
    except clip_backend.ClipNameExhausted as exc:
        raise ProjectOpsError("tools_clip_name_exhausted", {"name": target.name}) from exc


#: 逐条导出失败的下一步动作码：前端按码查文案，不解析异常原文。
NEXT_ACTION_CHECK_COMPONENTS = "check_components"
NEXT_ACTION_CHECK_FOLDER = "check_folder"
NEXT_ACTION_RETRY = "retry_export"


def failure_next_action(error: str) -> str:
    """把 ffmpeg/IO 异常归成稳定的下一步动作码（旧页面只显示一行字符串）。"""
    text = (error or "").lower()
    if any(token in text for token in ("ffmpeg", "ffprobe", "not found", "no such file",
                                       "system cannot find", "找不到")):
        return NEXT_ACTION_CHECK_COMPONENTS
    if any(token in text for token in ("permission", "access is denied", "winerror 5",
                                       "拒绝访问")):
        return NEXT_ACTION_CHECK_FOLDER
    return NEXT_ACTION_RETRY


def export_failure_row(target: Path, error: BaseException) -> dict:
    """逐文件失败行：文件名 / 原因 / 下一步（不把整段 stderr 丢给界面）。"""
    reason = str(error) or error.__class__.__name__
    return {"filename": target.name, "reason": reason,
            "next_action": failure_next_action(reason)}


def write_sibling_list(target: Path, text: str, write_list: bool,
                       speaker: str, language: str, failures: list) -> None:
    """B5：成品落位后写同名 .list（GSV 四字段）；空台词段不写、
    write_list=false 关闭。失败进 failures 行，不影响成品本身。
    普通导出与分离导出（finalize 换入 vocals 后）都调用它。"""
    if not write_list or not text:
        return
    list_target = target.with_suffix(".list")
    try:
        from voicepack_backend import clip_annotations
        clip_annotations.export_text(
            list_target,
            [{"path": str(target), "speaker": speaker,
              "language": language, "text": text}], replace=False)
    except OSError as exc:
        failures.append(export_failure_row(list_target, exc))


def _progress_adapter(progress):
    def callback(ratio):
        progress(float(max(0.0, min(1.0, ratio))), "")

    return callback


def _int_ms(value, default, field: str) -> int:
    """毫秒参数的严格解析：坏类型必须回稳定码，不能掉进 internal_error。"""
    if value is None:
        return int(default)
    if isinstance(value, bool):
        raise ProjectOpsError("bad_params", {"field": field})
    try:
        number = int(value)
    except (TypeError, ValueError) as exc:
        raise ProjectOpsError("bad_params", {"field": field}) from exc
    if number < 0:
        raise ProjectOpsError("bad_params", {"field": field})
    return number


def _decibel(value, default, field: str) -> float:
    # `or DEFAULT` 会把 0 dB 当成缺省吞掉，而 0 dB 是合法请求（只切纯静音）。
    if value is None:
        return float(default)
    if isinstance(value, bool):
        raise ProjectOpsError("bad_params", {"field": field})
    try:
        number = float(value)
    except (TypeError, ValueError) as exc:
        raise ProjectOpsError("bad_params", {"field": field}) from exc
    if not math.isfinite(number) or number > 0.0:
        raise ProjectOpsError("bad_params", {"field": field})
    return number


class ClipOps:
    def __init__(self, *, settings=None, settings_directory=None) -> None:
        self._settings = settings
        self._settings_directory = settings_directory
        self._emit = None
        self._runner = JobRunner(self._forward, "tools.clip")
        self._model = None          # ClipTimelineModel（当前素材）
        # 素材路径（resolve 后）→ 该素材独立的段表与撤销栈；末尾＝最近使用。
        self._models: "OrderedDict[str, object]" = OrderedDict()
        self._model_key = ""
        self._asset_path: Path | None = None
        self._imported: list[dict] = []
        self._last = {}

    # ---- 事件 ----
    def bind_events(self, emit):
        self._emit = emit

    def _forward(self, op, payload):
        self._last = dict(payload)
        if self._emit is not None:
            self._emit(op, payload)

    def _event(self, payload):
        self._last = dict(payload)
        if self._emit is not None:
            self._emit("tools.clip.state", payload)

    # ---- 设置 ----
    def _qsettings(self):
        if self._settings is not None:
            return self._settings
        from voicepack_backend.portable_settings import make_qsettings

        self._settings = make_qsettings()
        return self._settings

    def _root(self) -> Path:
        from voicepack_backend.video_clip_service import default_clips_root

        return default_clips_root()

    def _env_override(self) -> bool:
        import os

        return bool(os.environ.get("VOICEWT_CLIP_LIBRARY"))

    # ---- 素材库 ----
    def library_get(self) -> dict:
        root = self._root()
        speakers = []
        assets = []
        if root.is_dir():
            from voicepack_backend.video_clip_service import list_speaker_folders

            speakers = [row.name for row in list_speaker_folders(root)]
            from voicepack_backend.video_clip_service import duration_manifest

            manifest = duration_manifest()
            internal = clip_backend.INTERNAL_DIR_NAMES
            for path in sorted(root.rglob("*")):
                if len(assets) >= ASSET_LIMIT:
                    break
                # `.thumbs` / `.strips` 是缩略图、胶片带缓存，不是说话人素材；
                # 跳过整棵子树，避免缓存里出现视频扩展名时被误列为素材。
                if any(part in internal for part in path.relative_to(root).parts[:-1]):
                    continue
                if not path.is_file() or path.suffix.lower() not in _VIDEO_SUFFIXES:
                    continue
                try:
                    stat = path.stat()
                except OSError:
                    continue
                duration = None
                try:
                    duration = manifest.duration_ms(path)
                except Exception:  # noqa: BLE001 - 清单坏了只影响时长显示
                    duration = None
                assets.append({
                    "path": str(path),
                    "name": path.stem,
                    "folder": path.parent.name,
                    "duration_ms": int(duration or 0),
                    "size": int(stat.st_size),
                })
        for row in self._imported:
            if all(item["path"] != row["path"] for item in assets):
                assets.append(dict(row))
        return {"root": str(root), "env_override": self._env_override(),
                "speakers": speakers, "assets": assets, "count": len(assets),
                "truncated": len(assets) >= ASSET_LIMIT,
                "current": str(self._asset_path or ""),
                "busy": self._runner.running()}

    def library_set_root(self, payload: dict) -> dict:
        raw = str(payload.get("path") or "").strip()
        if not raw:
            raise ProjectOpsError("bad_params", {"field": "path"})
        target = Path(raw)
        if not target.is_dir():
            raise ProjectOpsError("tools_clip_root_missing", {"path": raw})
        if self._env_override():
            raise ProjectOpsError("tools_clip_root_locked", {})
        settings = self._qsettings()
        settings.setValue("clip_tool/library_root", str(target.resolve()))
        settings.sync()
        return {"root": str(self._root())}

    def library_reset_root(self) -> dict:
        if self._env_override():
            raise ProjectOpsError("tools_clip_root_locked", {})
        settings = self._qsettings()
        settings.remove("clip_tool/library_root")
        settings.sync()
        return {"root": str(self._root())}

    def folder_add(self, payload: dict) -> dict:
        from voicepack_backend.video_clip_service import add_speaker_folder

        name = str(payload.get("name") or "").strip()
        if not name:
            raise ProjectOpsError("bad_params", {"field": "name"})
        try:
            path = add_speaker_folder(name, self._root())
        except Exception as exc:  # noqa: BLE001
            raise ProjectOpsError("tools_clip_folder_failed", {"detail": str(exc)}) from exc
        return {"path": str(path)}

    def folder_rename(self, payload: dict) -> dict:
        from voicepack_backend.video_clip_service import rename_speaker_folder

        old = Path(str(payload.get("path") or ""))
        name = str(payload.get("name") or "").strip()
        if not old.is_dir() or not name:
            raise ProjectOpsError("bad_params", {"field": "path"})
        try:
            path = rename_speaker_folder(old, name)
        except Exception as exc:  # noqa: BLE001
            raise ProjectOpsError("tools_clip_folder_failed", {"detail": str(exc)}) from exc
        return {"path": str(path)}

    def folder_remove(self, payload: dict) -> dict:
        from voicepack_backend.video_clip_service import remove_speaker_folder

        target = Path(str(payload.get("path") or ""))
        if not target.is_dir():
            raise ProjectOpsError("bad_params", {"field": "path"})
        if any(target.iterdir()):
            raise ProjectOpsError("tools_clip_folder_not_empty", {"path": str(target)})
        try:
            remove_speaker_folder(target)
        except Exception as exc:  # noqa: BLE001
            raise ProjectOpsError("tools_clip_folder_failed", {"detail": str(exc)}) from exc
        return {"removed": str(target)}

    def ensure_folders(self) -> dict:
        from voicepack_backend.video_clip_service import ensure_speaker_folders

        rows = ensure_speaker_folders(self._root())
        return {"speakers": [row.name for row in rows]}

    # ---- 探测 / 帧图 / 静音（作业） ----
    def probe(self, payload: dict) -> dict:
        path = Path(str(payload.get("path") or ""))
        if not path.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(path)})

        def work(progress, cancelled):
            from voicepack_backend.video_clip_service import probe_video

            progress(0.1, "probe")
            asset = probe_video(path)
            progress(1.0, "probe")
            return {"asset": self._asset_projection(path, asset)}

        return self._runner.start("probe", work)

    def _asset_projection(self, path: Path, asset) -> dict:
        return {
            "path": str(path),
            "name": path.stem,
            "folder": path.parent.name,
            "duration_ms": int(getattr(asset, "duration_ms", 0) or 0),
            "size": int(getattr(asset, "size_bytes", 0) or 0),
            "fps": getattr(asset, "fps", None),
            "width": getattr(asset, "width", None),
            "height": getattr(asset, "height", None),
            "has_audio": getattr(asset, "has_audio", None),
        }

    def import_video(self, payload: dict) -> dict:
        path = Path(str(payload.get("path") or ""))
        if not path.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(path)})

        def work(progress, cancelled):
            from voicepack_backend.video_clip_service import probe_video

            progress(0.1, "probe")
            asset = probe_video(path)
            progress(1.0, "probe")
            row = self._asset_projection(path, asset)
            if all(item["path"] != row["path"] for item in self._imported):
                self._imported.append(row)
            return {"asset": row}

        return self._runner.start("import", work)

    def waveform(self, payload: dict) -> dict:
        """素材音轨包络：复用 audio_ops 的 peaks 管线与内容寻址缓存。

        旧版 ``clip_audio_workers.WaveformWorker`` 有独立的多级 envelope 缓存，
        与 ``audio_ops.waveform`` 是两套。这里不建第三套：ffmpeg 把音轨解码成
        WAV → ``audio_ops.peaks_from_file`` 算 VOCP peaks → 事件只回
        ``{path, sha256, columns}``，PCM/采样不进 IPC（协议 §2）。
        """
        from voicepack_service import audio_ops

        path = Path(str(payload.get("path") or ""))
        if not path.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(path)})
        bins = _int_ms(payload.get("bins"), audio_ops.PEAKS_COLUMNS, "bins")
        if not 1 <= bins <= audio_ops.PEAKS_COLUMNS_MAX:
            raise ProjectOpsError("bad_params", {"field": "bins"})

        def work(progress, cancelled):
            import tempfile

            from voicepack_backend.video_clip_service import _BACKGROUND_FLAGS, _ffmpeg_exe

            progress(0.1, "waveform")
            with tempfile.TemporaryDirectory(prefix="clip_waveform_") as scratch:
                wav = Path(scratch) / "audio.wav"
                # stdin 必须 DEVNULL：继承服务 IPC 管道时实测会卡到超时。
                proc = subprocess.run(
                    [_ffmpeg_exe(), "-hide_banner", "-v", "error", "-i", str(path),
                     "-vn", "-ac", "1", "-ar", "16000", "-c:a", "pcm_s16le",
                     "-y", str(wav)],
                    stdin=subprocess.DEVNULL, capture_output=True,
                    creationflags=_BACKGROUND_FLAGS, timeout=300)
                if cancelled():
                    return {"cancelled": True}
                if proc.returncode != 0 or not wav.is_file():
                    raise RuntimeError("音轨解码失败：%s" %
                                       proc.stderr.decode("utf-8", "replace")[-200:])
                info = audio_ops.peaks_from_file(wav, bins=bins)
            progress(1.0, "waveform")
            return {"path": info["path"], "sha256": info["sha256"],
                    "columns": info["columns"]}

        return self._runner.start("waveform", work)

    def thumbnail(self, payload: dict) -> dict:
        path = Path(str(payload.get("path") or ""))
        if not path.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(path)})

        def work(progress, cancelled):
            from voicepack_backend.video_clip_service import make_thumbnail

            progress(0.1, "thumbnail")
            target = make_thumbnail(path, clip_backend.thumbnail_dir(self._root()))
            progress(1.0, "thumbnail")
            return {"path": str(target), "sha256": _sha256(target)}

        return self._runner.start("thumbnail", work)

    def filmstrip(self, payload: dict) -> dict:
        path = Path(str(payload.get("path") or ""))
        duration_ms = int(payload.get("duration_ms") or 0)
        if not path.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(path)})
        if duration_ms <= 0:
            raise ProjectOpsError("bad_params", {"field": "duration_ms"})

        def work(progress, cancelled):
            from voicepack_backend.video_clip_service import filmstrip_frames, make_filmstrip

            progress(0.05, "filmstrip")
            count = filmstrip_frames(duration_ms)
            target = make_filmstrip(path, clip_backend.filmstrip_dir(self._root()),
                                    duration_ms=duration_ms)
            progress(1.0, "filmstrip")
            return {"path": str(target), "sha256": _sha256(target), "frames": count}

        return self._runner.start("filmstrip", work)

    def silence(self, payload: dict) -> dict:
        path = Path(str(payload.get("path") or ""))
        if not path.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(path)})
        start_ms = _int_ms(payload.get("start_ms"), 0, "start_ms")
        end_ms = _int_ms(payload.get("end_ms"), 0, "end_ms")
        if end_ms <= start_ms:
            raise ProjectOpsError("bad_params", {"field": "end_ms"})
        noise = _decibel(payload.get("noise_db"), DEFAULT_NOISE_DB, "noise_db")
        minimum = _int_ms(payload.get("min_silence_ms"), DEFAULT_MIN_SILENCE_MS,
                          "min_silence_ms")

        def work(progress, cancelled):
            from voicepack_service.tools_job import run_cancellable

            if cancelled():
                return {"cancelled": True}
            progress(0.05, "silence")
            # 与 waveform/缩略图/胶片带同一个隔离 ffmpeg（tool/ffmpeg）。以前这里用
            # get_tool_paths().ffmpeg（GSV 运行时自带的那个）：既违反「裁剪/导出域
            # 用隔离实例」的分工，也让没装 GSV 的机器上静音检测直接失败。
            command = clip_backend.silence_command(
                clip_backend._ffmpeg_exe(), path, start_ms, end_ms, noise, minimum)
            # 不用同步调用：取消令牌一置位就杀掉 ffmpeg，否则「已取消」仍要把整段
            # 音频跑完，界面停在假的运行中。旧页面同样带 -nostdin（clip_audio_workers.py:305）：
            # 服务进程的 stdin 是 IPC 管道，子进程去读它会阻塞（实测共享管道下会卡到超时）。
            kind, _code, stderr = run_cancellable(command, cancelled)
            if kind == "cancelled":
                return {"cancelled": True}
            if kind == "timeout":
                # 超时不是「没检出静音」：残段 stderr 解析出来是空区间，报 done 就是假成功。
                raise ProjectOpsError("tools_clip_silence_timeout",
                                      {"field": "end_ms", "duration_ms": end_ms - start_ms})
            if kind == "failed":
                raise ProjectOpsError("tools_clip_silence_failed",
                                      {"field": "path", "detail": str(stderr)[-200:]})
            intervals = clip_backend.parse_silence(stderr, start_ms)
            progress(1.0, "silence")
            return {"silence": intervals, "speech": self._speech_ranges(intervals, start_ms, end_ms)}

        return self._runner.start("silence", work)

    @staticmethod
    def _parse_silence(stderr: str, offset_ms: int) -> list[list[int]]:
        """薄包装：正则与解析的唯一实现在 video_clip_service.parse_silence。"""
        return clip_backend.parse_silence(stderr, offset_ms)

    @staticmethod
    def _speech_ranges(silences: list[list[int]], start_ms: int, end_ms: int) -> list[list[int]]:
        """静音区间的补集，按旧页面同一条口径：过短语音丢弃、相邻段合并。

        旧实现（clip_tool_page.py:2730-2753）有 `_MIN_SPEECH_MS` 与 `_MERGE_GAP_MS`
        两步后处理；之前这里只取补集，呼吸声和顿挫会被切成独立段，
        分段数与旧页面不一致——这是结果差异，不是外观差异。
        """
        ranges: list[list[int]] = []
        cursor = start_ms
        for begin, finish in sorted(silences):
            if begin - cursor >= MIN_SPEECH_MS:
                ranges.append([cursor, begin])
            cursor = max(cursor, finish)
        if end_ms - cursor >= MIN_SPEECH_MS:
            ranges.append([cursor, end_ms])
        merged: list[list[int]] = []
        for begin, finish in ranges:
            if merged and begin - merged[-1][1] < MERGE_GAP_MS:
                merged[-1][1] = finish
            else:
                merged.append([begin, finish])
        return merged

    # ---- 时间轴 ----
    def timeline_open(self, payload: dict) -> dict:
        """打开（或切回）某素材的剪辑态：同一素材的段表与撤销栈会被复用。

        以前这里每次 `selectAsset` 都新建模型，切走再切回来剪辑全丢。
        """
        from voicepack_backend import clip_annotations
        from voicepack_backend.video_clip_service import ClipSegment, ClipTimelineModel

        path = Path(str(payload.get("path") or ""))
        duration_ms = int(payload.get("duration_ms") or 0)
        if not path.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(path)})
        if duration_ms <= 0:
            raise ProjectOpsError("bad_params", {"field": "duration_ms"})
        key = str(path.resolve())
        model = self._models.pop(key, None)
        from_cache = model is not None
        if model is None or model.duration_ms != duration_ms:
            # 缓存里时长对不上（素材被替换过）：旧段表不再可信，重建。
            model = ClipTimelineModel(duration_ms)
            # 在首次读取时恢复原切点。静音合并会吞掉首尾相接的相邻台词，
            # 再发一条异步编辑请求还会覆盖切换素材后的新草稿。
            rows = clip_annotations.load(path, duration_ms)["rows"]
            if rows:
                model.segments = [ClipSegment(**row) for row in rows]
            from_cache = False
        self._models[key] = model  # 末尾＝最近使用
        while len(self._models) > MODEL_CACHE_LIMIT:
            oldest = next(iter(self._models))
            if oldest == key:
                break
            self._models.pop(oldest)
        self._model_key = key
        self._model = model
        self._asset_path = path
        return self._timeline_projection(from_cache=from_cache)

    def _require_model(self):
        if self._model is None:
            raise ProjectOpsError("tools_clip_timeline_missing", {})
        return self._model

    def _timeline_projection(self, *, from_cache: bool = False) -> dict:
        model = self._model
        if model is None:
            return {"segments": [], "selected": -1, "playhead_ms": 0,
                    "duration_ms": 0, "can_undo": False, "can_redo": False,
                    "asset": "", "from_cache": False}
        return {
            "asset": str(self._asset_path or ""),
            "duration_ms": model.duration_ms,
            "segments": [{"start": s.start_ms, "end": s.end_ms, "text": s.text,
                          "export": bool(s.export)} for s in model.segments],
            "selected": -1 if model.selected is None else int(model.selected),
            "playhead_ms": int(model.playhead_ms),
            "can_undo": bool(model.can_undo),
            "can_redo": bool(model.can_redo),
            # 走查用：这次是新建模型还是命中了本会话缓存（撤销栈是否还在）。
            "from_cache": bool(from_cache),
        }

    def timeline_op(self, payload: dict) -> dict:
        model = self._require_model()
        action = str(payload.get("op") or "")
        value = payload.get("value")
        # 编辑动作可以带 value：先把播放头定位到那里再动刀（前端不必先发一条 seek）。
        # 所有毫秒/索引参数走 _int_ms：坏类型必须回 bad_params，不能掉进
        # internal_error（旧实现直接 int(...) 会抛 ValueError）。
        if action in ("trimLeft", "trimRight", "split", "delete") and value is not None:
            model.seek(_int_ms(value, 0, "value"))
        if (action in ("trimLeft", "trimRight", "split", "delete")
                and payload.get("index") is not None):
            # 一条请求完成「按索引选中 + 在 value 处动刀」：修边手柄抬起时只发这一条，
            # 否则 selectIndex 与 trim 两条回执会先后把播放头拨回去再拨回来。
            index = _int_ms(payload.get("index"), 0, "index")
            if index >= len(model.segments):
                raise ProjectOpsError("bad_params", {"field": "index"})
            model.selected = index
        if action == "seek":
            model.seek(_int_ms(value, 0, "value"))
        elif action == "gesture":
            # 拖拽手势：begin 时压一步撤销，中途的多次改动不再重复入栈，
            # end 收尾、abort 连压入的那一步一起丢掉（等同这次拖拽没发生）。
            phase = str(payload.get("kind") or "")
            if phase == "begin":
                model.begin_gesture(str(payload.get("value") or "trim"))
            elif phase == "end":
                model.end_gesture()
            elif phase == "abort":
                model.abort_gesture()
            else:
                raise ProjectOpsError("bad_params", {"field": "kind"})
        elif action == "select":
            # 点时间轴＝「定位并选中」：模型播放头一起走，否则回执会带着旧播放头
            # 把界面刚拖到的位置拽回去（真实素材走查实测：擦洗松手回 0）。
            position = _int_ms(value, 0, "value")
            model.seek(position)
            model.select_at(position)
        elif action == "selectIndex":
            # 旧版右键先按索引选中再分割（clip_tool_page.py:2863）：边界处用
            # 毫秒选中会因取整落到相邻段，索引才是稳定的命中口径。
            if payload.get("index") is None:
                raise ProjectOpsError("bad_params", {"field": "index"})
            index = _int_ms(payload.get("index"), 0, "index")
            if index >= len(model.segments):
                raise ProjectOpsError("bad_params", {"field": "index"})
            model.selected = index
        elif action == "clear":
            # Esc 取消选中：段表不动，只清选中态（旧页面点空隙 deselect 同语义）。
            model.selected = None
        elif action == "trimLeft":
            model.trim_left()
        elif action == "trimRight":
            model.trim_right()
        elif action == "split":
            model.split_at()
        elif action == "delete":
            model.delete_selected()
        elif action == "undo":
            model.undo()
        elif action == "redo":
            model.redo()
        elif action == "add":
            start = _int_ms(payload.get("start"), 0, "start")
            end = _int_ms(payload.get("end"), 0, "end")
            model.add_segment(start, end)
        elif action == "move":
            model.move_selected(_int_ms(value, 0, "value"))
        elif action == "replace":
            ranges = payload.get("ranges")
            if not isinstance(ranges, list):
                raise ProjectOpsError("bad_params", {"field": "ranges"})
            parsed = []
            for row in ranges:
                if not isinstance(row, (list, tuple)) or len(row) != 2:
                    raise ProjectOpsError("bad_params", {"field": "ranges"})
                try:
                    parsed.append((_int_ms(row[0], 0, "ranges"),
                                   _int_ms(row[1], 0, "ranges")))
                except ProjectOpsError as exc:
                    raise ProjectOpsError("bad_params", {"field": "ranges"}) from exc
            model.replace_segments(parsed)
        else:
            raise ProjectOpsError("bad_params", {"field": "op"})
        return self._timeline_projection()

    def script_set(self, payload: dict) -> dict:
        model = self._require_model()
        index = int(payload.get("index") if payload.get("index") is not None else -1)
        if payload.get("text") is not None:
            model.set_text(index, str(payload.get("text") or ""))
        if payload.get("export") is not None:
            model.set_export(index, bool(payload.get("export")))
        return self._timeline_projection()

    def paths_preview(self, payload: dict) -> dict:
        from voicepack_backend.video_clip_service import (next_clip_paths, sanitize_clip_prefix)

        folder_raw = str(payload.get("folder") or "").strip()
        folder = Path(folder_raw) if folder_raw else self._root()
        prefix = sanitize_clip_prefix(str(payload.get("prefix") or "clip"))
        fmt = str(payload.get("format") or "wav")
        suffix = clip_backend.export_suffix(fmt, self._asset_path)
        count = max(1, int(payload.get("count") or 1))
        naming = str(payload.get("naming") or "auto")
        if naming == "source" and self._asset_path is not None:
            names = clip_backend.source_stamped_names(self._asset_path.stem, count, suffix)
            return {"folder": str(folder), "names": names}
        try:
            targets = next_clip_paths(folder, prefix, suffix, count)
        except Exception as exc:  # noqa: BLE001
            raise ProjectOpsError("tools_clip_name_failed", {"detail": str(exc)}) from exc
        return {"folder": str(folder), "names": [path.name for path in targets]}

    # ---- 默认说话人（list 说话人字段的缺省值） ----

    def default_speaker_get(self) -> dict:
        from voicepack_backend.portable_settings import make_qsettings

        value = ""
        try:
            value = str(make_qsettings().value("clip_tool/default_speaker", "") or "").strip()
        except Exception:  # noqa: BLE001 - 偏好读失败按未设置处理
            value = ""
        return {"name": value}

    def default_speaker_set(self, payload: dict) -> dict:
        from voicepack_backend.portable_settings import make_qsettings

        name = str(payload.get("name") or "").strip()
        settings = make_qsettings()
        settings.setValue("clip_tool/default_speaker", name)
        settings.sync()
        return {"name": name}

    # ---- 台词/切点落盘（素材库根索引文件，原子保存） ----

    def annotations_get(self, payload: dict) -> dict:
        from voicepack_backend import clip_annotations

        path = Path(str(payload.get("path") or ""))
        duration_ms = int(payload.get("duration_ms") or 0)
        if not path.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(path)})
        return clip_annotations.load(path, duration_ms)

    def annotations_save(self, payload: dict) -> dict:
        from voicepack_backend import clip_annotations

        path = Path(str(payload.get("path") or ""))
        duration_ms = int(payload.get("duration_ms") or 0)
        if not path.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(path)})
        rows = payload.get("rows")
        if not isinstance(rows, list):
            raise ProjectOpsError("bad_params", {"field": "rows"})
        return clip_annotations.save(path, duration_ms, rows)

    def annotations_export_text(self, payload: dict) -> dict:
        from voicepack_backend import clip_annotations

        file_raw = str(payload.get("file") or "").strip()
        if not file_raw:
            raise ProjectOpsError("bad_params", {"field": "file"})
        rows = payload.get("rows")
        if not isinstance(rows, list):
            raise ProjectOpsError("bad_params", {"field": "rows"})
        try:
            return clip_annotations.export_text(Path(file_raw), rows)
        except OSError as exc:
            raise ProjectOpsError("tools_clip_list_write_failed",
                                  {"detail": str(exc)}) from exc

    # ---- 导出（作业） ----
    def export_start(self, payload: dict) -> dict:
        model = self._require_model()
        asset = self._asset_path
        if asset is None or not asset.is_file():
            raise ProjectOpsError("tools_clip_asset_missing", {"path": str(asset or "")})
        ranges = payload.get("ranges")
        if not isinstance(ranges, list) or not ranges:
            ranges = [[s.start_ms, s.end_ms] for s in model.export_segments()]
        if not ranges:
            raise ProjectOpsError("tools_clip_nothing_checked", {})
        folder_raw = str(payload.get("folder") or "").strip()
        folder = Path(folder_raw) if folder_raw else self._root()
        prefix = str(payload.get("prefix") or "clip")
        fmt = str(payload.get("format") or "wav")
        if fmt not in clip_backend.EXPORT_MODES:
            raise ProjectOpsError("bad_params", {"field": "format"})
        # 去背景音乐：环境/权重由用户配置；未配置时明确拒绝，绝不退化成未分离音频。
        if clip_backend.is_separated_mode(fmt):
            from voicepack_backend import clip_separation as separation

            state = separation.separation_status()
            if not state["configured"]:
                raise ProjectOpsError(state["code"], {"detail": state["detail"]})
        else:
            separation = None
        naming = str(payload.get("naming") or "auto")
        try:
            folder.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            raise ProjectOpsError("tools_clip_folder_failed", {"detail": str(exc)}) from exc
        preview = self.paths_preview({"folder": str(folder), "prefix": prefix,
                                      "format": fmt, "count": len(ranges),
                                      "naming": naming})
        names = preview.get("names") or []
        if len(names) != len(ranges):
            # 旧实现用 zip() 静默截断：目标名少于片段时只导出前几段却报完成。
            # 数量不符必须中止并回报两个数字，不能少报（clip_tool_page.py:3199-3205）。
            raise ProjectOpsError("tools_clip_target_count_mismatch",
                                  {"expected": len(ranges), "actual": len(names)})
        targets = [unique_target(folder / name) for name in names]
        # 段行可带台词：[start, end] 或 [start, end, text] 兼容。
        jobs = []
        for row, target in zip(ranges, targets):
            start_ms, end_ms = int(row[0]), int(row[1])
            text = str(row[2]) if len(row) > 2 else ""
            jobs.append((start_ms, end_ms, target, text))
        write_list = bool(payload.get("write_list", True))
        language = str(payload.get("language") or "zh").strip() or "zh"
        speaker = _default_speaker() or _speaker_of(asset)

        def work(progress, cancelled):
            from voicepack_backend.video_clip_service import (ExportCancelled,
                                                              cut_audio_segment, cut_segment)

            produced, failures = [], []
            total = len(jobs)
            separated = clip_backend.is_separated_mode(fmt)
            # 分离导出的 scratch 必须与导出目标同卷（os.replace 跨卷会抛
            # WinError 17）：放导出目录下的隐藏子目录，用完即删。普通导出
            # 不建任何 scratch。应用可控的 user_data/temp 在程序盘，与用户
            # 自选的导出目录不保证同卷，故不能用它。
            sep_root = None
            scratch_root = None
            if separated and jobs:
                sep_root = folder / ".vocalis-sep-tmp"
                sep_root.mkdir(parents=True, exist_ok=True)
                scratch_root = Path(tempfile.mkdtemp(prefix="clipsep_",
                                                     dir=str(sep_root)))
            manifest_items, seg_meta = [], {}
            try:
                for index, (start_ms, end_ms, target, text) in enumerate(jobs):
                    if cancelled():
                        return {"cancelled": True, "files": produced, "failures": failures}
                    try:
                        if fmt == "wav":
                            cut_audio_segment(asset, start_ms, end_ms, target,
                                              cancel_event=_Event(cancelled))
                            # 普通 WAV 同目录写同名 .list（默认开，
                            # write_list=false 关闭）；空台词段不写。
                            write_sibling_list(target, text, write_list,
                                               speaker, language, failures)
                        elif separated:
                            seg_dir = scratch_root / ("seg%03d" % index)
                            seg_dir.mkdir(parents=True, exist_ok=True)
                            wav_in = seg_dir / "clip.wav"
                            progress((index + 0.05) / total, "separation-cut")
                            cut_audio_segment(asset, start_ms, end_ms, wav_in,
                                              cancel_event=_Event(cancelled))
                            seg_meta[index] = {"dir": seg_dir, "start": start_ms,
                                               "ms": end_ms - start_ms,
                                               "target": target,
                                               "text": text}
                            manifest_items.append({
                                "index": index, "input": str(wav_in),
                                "output": str(seg_dir / "vocals_raw.wav")})
                        else:
                            cut_segment(asset, start_ms, end_ms, target,
                                        on_progress=lambda ratio, i=index, t=total: progress(
                                            (i + ratio) / t, "export"),
                                        cancel_event=_Event(cancelled))
                        if not separated:
                            produced.append({"filename": target.name, "path": str(target),
                                             "start": start_ms, "end": end_ms})
                    except ExportCancelled:
                        return {"cancelled": True, "files": produced, "failures": failures}
                    except RuntimeError as exc:
                        if str(exc) == "separation_cancelled":
                            return {"cancelled": True, "files": produced, "failures": failures}
                        failures.append(export_failure_row(target, exc))
                    except Exception as exc:  # noqa: BLE001 - 逐项失败不影响其它段
                        failures.append(export_failure_row(target, exc))
                    progress((index + 1) / total, "export")

                # ---- 阶段 B：整批一个 worker（模型只加载一次），逐项换入 ----
                if separated and manifest_items:
                    failed = set()
                    handled_indexes = set()  # M1：按索引去重 worker 重复行

                    def finalize(index):
                        meta = seg_meta[index]
                        seg_dir = meta["dir"]
                        raw = seg_dir / "vocals_raw.wav"
                        converted = seg_dir / "vocals16.wav"
                        separation.convert_to_pcm16(raw, converted)
                        check = separation.validate_output(converted, meta["ms"])
                        if not check["ok"]:
                            # B8：按稳定码结构化失败（前端可映射文案），detail
                            # 单独携带——不再拼 "%s:%s" 裸字符串。
                            raise ProjectOpsError(check["code"],
                                                  {"detail": check.get("detail", "")})
                        if meta["target"].exists():
                            raise RuntimeError("tools_clip_target_exists:%s" % meta["target"])
                        os.replace(str(converted), str(meta["target"]))
                        # B5：分离成品同样补同名 .list（与普通导出同一函数、
                        # 同两条语义：空台词不写、write_list=false 关闭）。
                        write_sibling_list(meta["target"], meta["text"],
                                           write_list, speaker, language,
                                           failures)
                        produced.append({"filename": meta["target"].name,
                                         "path": str(meta["target"]),
                                         "start": meta["start"],
                                         "end": meta["start"] + meta["ms"]})

                    def on_item(index, payload):
                        if index not in seg_meta:
                            # M2：未知/越界索引不再静默丢——记结构化失败行；
                            # 否则该段从导出摘要消失且 handled 掩盖补偿检查。
                            failures.append({
                                "filename": "index-%s" % index,
                                "code": "unexpected_index",
                                "detail": str(payload.get("error") or ""),
                                "reason": "unexpected_index:%s" % index,
                                "reason_code": "unexpected_index",
                                "next_action": failure_next_action(
                                    "unexpected_index")})
                            return
                        if index in handled_indexes:
                            # M1：worker 重复行直接忽略并记日志，成功项不被
                            # 二次 finalize 撞 target.exists() 改判失败。
                            _LOGGER.warning(
                                "separation worker duplicated index %s; ignored", index)
                            return
                        handled_indexes.add(index)
                        try:
                            if not payload.get("ok"):
                                raise ProjectOpsError(
                                    "separation_worker_failed",
                                    {"detail": str(payload.get("error") or "")})
                            finalize(index)
                        except ProjectOpsError as exc:
                            # B8：结构化失败行——code/detail 独立成字段，
                            # reason/reason_code 供前端显示与后续本地化。
                            failed.add(index)
                            detail = str(dict(exc.params).get("detail") or "")
                            failures.append({
                                "filename": seg_meta[index]["target"].name,
                                "code": exc.code,
                                "detail": detail,
                                "reason": ("%s:%s" % (exc.code, detail)) if detail else exc.code,
                                "reason_code": exc.code,
                                "next_action": failure_next_action(exc.code),
                            })
                        except Exception as exc:  # noqa: BLE001 - 单项失败不影响其它段
                            failed.add(index)
                            failures.append(export_failure_row(seg_meta[index]["target"], exc))

                    progress(0.05, "separation-loading")
                    try:
                        manifest_path = scratch_root / "manifest.json"
                        manifest_path.write_text(
                            json.dumps({"items": manifest_items}, ensure_ascii=False),
                            encoding="utf-8")
                        done = separation.run_separation_batch(
                            manifest_path, cancel_event=_Event(cancelled),
                            log=lambda line: progress(
                                min(0.99, (len(produced) + len(failed) + 0.2) / total),
                                "separation-running"),
                            on_item=on_item)
                    except RuntimeError as exc:
                        if str(exc) == "separation_cancelled":
                            return {"cancelled": True, "files": produced,
                                    "failures": failures}
                        done = {"handled": set()}
                        for index in seg_meta:
                            if index not in failed:
                                failures.append(export_failure_row(
                                    seg_meta[index]["target"], exc))
                                failed.add(index)
                    for index in seg_meta:
                        if index not in failed and index not in done["handled"]:
                            failures.append(export_failure_row(
                                seg_meta[index]["target"],
                                RuntimeError("separation_worker_no_result")))
                return {"files": produced, "failures": failures}
            finally:
                # 半成品（切出的 WAV、模型输出、16bit 中间件）一律清掉；
                # 已 os.replace 到目标的成品不在 scratch 里，取消也保留。
                if scratch_root is not None:
                    shutil.rmtree(scratch_root, ignore_errors=True)
                    try:
                        sep_root.rmdir()  # 空则删；非空说明有异常残留，留给用户看。
                    except OSError:
                        pass

        return self._runner.start("export", work)

    # ---- 去背景音乐设置（用户自备环境与权重；不下载、不打包） ----

    def separation_get(self) -> dict:
        from voicepack_backend import clip_separation as separation

        status = separation.separation_status()
        load_seconds, factor = separation.estimate_params(status.get("backend"))
        status["estimate_load_seconds"] = load_seconds
        status["estimate_factor"] = factor
        # 没测得过的后端：界面显示「未测得」，不许拿旧数字冒充。
        status["estimate_known"] = separation.estimate_known(status.get("backend"))
        return status

    def separation_set(self, payload: dict) -> dict:
        from voicepack_backend import clip_separation as separation

        python = str(payload.get("python") or "").strip()
        model = str(payload.get("model") or "").strip()
        # 旧请求不写 backend 字段 → 按缺省 mini_onnx 处理（向后兼容）。
        backend = separation.normalize_backend(payload.get("backend"))
        try:
            status = separation.write_settings(python, model, backend)
        except ValueError as exc:
            raise ProjectOpsError(str(exc), {"detail": "python=%s model=%s" % (python, model)})
        load_seconds, factor = separation.estimate_params(status.get("backend"))
        status["estimate_load_seconds"] = load_seconds
        status["estimate_factor"] = factor
        status["estimate_known"] = separation.estimate_known(status.get("backend"))
        return status

    # ---- 路由 ----
    def cancel(self) -> dict:
        return self._runner.cancel()

    def state(self) -> dict:
        return dict(self._last)

    def handle(self, op: str, payload: dict):
        handlers = {
            "tools.clip.library.get": lambda: self.library_get(),
            "tools.clip.library.set_root": lambda: self.library_set_root(payload),
            "tools.clip.library.reset_root": lambda: self.library_reset_root(),
            "tools.clip.folder.add": lambda: self.folder_add(payload),
            "tools.clip.folder.rename": lambda: self.folder_rename(payload),
            "tools.clip.folder.remove": lambda: self.folder_remove(payload),
            "tools.clip.folder.ensure": lambda: self.ensure_folders(),
            "tools.clip.import": lambda: self.import_video(payload),
            "tools.clip.probe": lambda: self.probe(payload),
            "tools.clip.thumb": lambda: self.thumbnail(payload),
            "tools.clip.filmstrip": lambda: self.filmstrip(payload),
            "tools.clip.waveform": lambda: self.waveform(payload),
            "tools.clip.silence": lambda: self.silence(payload),
            "tools.clip.timeline.open": lambda: self.timeline_open(payload),
            "tools.clip.timeline.op": lambda: self.timeline_op(payload),
            "tools.clip.script.set": lambda: self.script_set(payload),
            "tools.clip.annotations.get": lambda: self.annotations_get(payload),
            "tools.clip.annotations.save": lambda: self.annotations_save(payload),
            "tools.clip.annotations.export_text": lambda: self.annotations_export_text(payload),
            "tools.clip.default_speaker.get": lambda: self.default_speaker_get(),
            "tools.clip.default_speaker.set": lambda: self.default_speaker_set(payload),
            "tools.clip.paths.preview": lambda: self.paths_preview(payload),
            "tools.clip.export.start": lambda: self.export_start(payload),
            "tools.clip.export.cancel": lambda: self.cancel(),
            "tools.clip.separation.get": lambda: self.separation_get(),
            "tools.clip.separation.set": lambda: self.separation_set(payload),
            "tools.clip.state": lambda: self.state(),
        }
        handler = handlers.get(op)
        return handler() if handler is not None else None


class _Event:
    """把 `is_cancelled()` 适配成 cut_* 需要的 `threading.Event` 形状。"""

    def __init__(self, is_cancelled):
        self._is_cancelled = is_cancelled

    def is_set(self) -> bool:
        return bool(self._is_cancelled())


def _speaker_of(asset: Path) -> str:
    """素材路径里的说话人目录名（clips/<说话人>/<子夹>/<文件>）；取不到为空。"""
    parents = asset.parents
    if len(parents) >= 2:
        return parents[1].name
    return ""


def _default_speaker() -> str:
    """用户设置的默认说话人；未设置为空。"""
    from voicepack_backend.portable_settings import make_qsettings

    try:
        return str(make_qsettings().value("clip_tool/default_speaker", "") or "").strip()
    except Exception:  # noqa: BLE001 - 偏好读失败按未设置处理
        return ""


_VIDEO_SUFFIXES = frozenset({
    ".mp4", ".mkv", ".mov", ".avi", ".webm", ".flv", ".wmv", ".m4v", ".ts", ".wav",
})
