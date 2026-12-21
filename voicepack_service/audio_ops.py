"""M3 音频页 op（docs/ipc_protocol.md §6）：`audio.session.open` / `audio.waveform`。

分工与纪律：
- 会话：复用 `ProjectOps.open` 的完整校验与「最近打开」租约，绝不复制一套边界判定；
  同一路径已在 `project.open` 打开过时直接复用，不重复校验、不重复写索引（与
  `train.session.set_project` 同口径）。
- 条目投影：陆战读 `load_land_store`（可达 1103 条，按上限截断并给 `truncated`），
  空战读 `load_air_store` 的当前语种分区。只投影页面需要的字段（KB 级元数据）。
- 波形：**大块采样不过 IPC**（协议 §2）。服务用既有 `audio_edits.read_pcm_wave` /
  `waveform_peaks` 算包络，写成内容寻址的二进制 peaks 文件，信封只回
  `{path, sha256, columns}`；C++ 侧按 SHA 命中缓存、文件缺失即降级空态。
"""

import hashlib
import os
import struct
import tempfile
from pathlib import Path

from voicepack_service.project_ops import ProjectOps, ProjectOpsError

#: 一次 `audio.session.open` 最多投影多少条目（KB 级；截断由 `truncated` 显式交还）。
AUDIO_ITEM_LIMIT = 120
#: 峰值列数：1024 列在 1180px 宽的音频页上约 1.1px/列，足够看出包络且文件仅 8KB。
PEAKS_COLUMNS = 1024
PEAKS_COLUMNS_MAX = 4096
#: peaks 文件魔数/版本，必须与 frontend_cpp/app/waveform_item.h 的 PeaksHeader 一致。
PEAKS_MAGIC = b"VOCP"
PEAKS_VERSION = 1


def peaks_directory() -> Path:
    """peaks 缓存目录。

    生产：`<程序>/user_data/cache/waveform`（application_paths 定位，不用工作目录）。
    隔离测试/预算门：`VOCALIS_PEAKS_CACHE` 指向临时目录，避免写真实 user_data。
    """
    override = os.environ.get("VOCALIS_PEAKS_CACHE", "").strip()
    if override:
        return Path(override)
    from voicepack_backend.application_paths import get_app_paths

    return get_app_paths().cache_dir / "waveform"


def encode_peaks(peaks):
    """把 [(min,max), ...] 编成 VOCP 二进制（小端，与 C++ 侧逐字段对齐）。"""
    columns = len(peaks)
    body = bytearray()
    for low, high in peaks:
        body.extend(struct.pack("<ff", float(low), float(high)))
    header = PEAKS_MAGIC + struct.pack("<HHI", PEAKS_VERSION, 0, columns)
    return bytes(header + body)


def peaks_from_file(audio_path: Path, bins: int = PEAKS_COLUMNS) -> dict:
    """WAV → 内容寻址 peaks 缓存；音频页与裁剪页共用这一条管线。

    ``tools.clip.waveform`` 不另建缓存/编码：先把素材音轨解码成 WAV，再走这里，
    输出与 ``AudioOps.waveform`` 的 ``peaks`` 子字典逐字段一致。异常交给调用方
    按各自错误码包装（音频页 audio_unreadable / 裁剪页作业失败事件）。
    """
    from voicepack_backend.audio_io import cached_value
    key = "vocp:%s:%d" % (peaks_directory(), bins)
    info = cached_value(audio_path, key, lambda: _build_peaks(audio_path, bins))
    return info if Path(info["path"]).is_file() else _build_peaks(audio_path, bins)


def _build_peaks(audio_path, bins):
    from voicepack_backend.audio_edits import read_pcm_wave, waveform_peaks
    pcm = read_pcm_wave(audio_path)
    peaks = waveform_peaks(audio_path, bins=bins)
    if not peaks:
        raise ValueError("empty")
    blob = encode_peaks(peaks)
    digest = hashlib.sha256(blob).hexdigest()
    try:
        target = AudioOps._write_peaks(digest, blob)
    except OSError as exc:
        raise OSError("peaks 缓存不可写：%s" % exc) from exc
    return {
        "path": str(target),
        "sha256": digest,
        "columns": len(peaks),
        "duration_ms": int(round(float(pcm.get("duration") or 0.0) * 1000.0)),
        "sample_rate": int(pcm.get("rate") or 0),
        "channels": int(pcm.get("channels") or 0),
    }


class AudioOps:
    """服务内的音频页会话（单会话；多客户端一期不做，见 handoff §10.7）。"""

    def __init__(self, project_ops=None) -> None:
        self.project_ops = project_ops or ProjectOps()
        self.session = None  # {path, config, workflow, speaker_id, language, items, order}

    # ------------------------------------------------------------------ 会话

    def open_session(self, path, language=None) -> dict:
        raw = str(path or "").strip()
        if not raw:
            raise ProjectOpsError("bad_params", {"field": "path"})
        requested = Path(raw)
        try:
            requested = requested.resolve()
        except OSError as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)})

        opened = self.project_ops.opened
        if opened is None or Path(opened["path"]).resolve() != requested:
            self.project_ops.open(str(requested))
            opened = self.project_ops.opened
        if opened is None:
            raise ProjectOpsError("internal_error", {"op": "audio.session.open"})

        root, config = Path(opened["path"]), dict(opened["config"])
        workflow = str(config.get("workflow") or "")
        speaker_id = ""
        speakers = config.get("speakers") or []
        if speakers and isinstance(speakers[0], dict):
            speaker_id = str(speakers[0].get("id") or "")

        items, order = self._read_items(root, config, language)
        truncated = len(order) > AUDIO_ITEM_LIMIT
        order = order[:AUDIO_ITEM_LIMIT]
        self.session = {
            "path": root,
            "config": config,
            "workflow": workflow,
            "speaker_id": speaker_id,
            "language": language or str(config.get("language") or ""),
            "items": items,
            "order": order,
        }
        return {
            "path": str(root),
            "workflow": workflow,
            "speaker_id": speaker_id,
            "language": self.session["language"],
            "name": str(config.get("name") or root.name),
            "count": len(items),
            "returned": len(order),
            "truncated": truncated,
            "items": [self._project_item(items[key]) for key in order],
        }

    def _read_items(self, root, config, language):
        """按**项目类别**读权威逐槽记录（air/land 各有自己的存储与校验）。

        类别决定读哪个库，workflow 只决定页面形态（工具项目与制作项目共用同一批
        槽位记录）——这与 Widgets 侧 `ToolsWorkspaceController.air` 的判据一致。
        """
        category = str(config.get("category") or "")
        if category == "land":
            return self._read_land(root)
        if category == "air":
            return self._read_air(root, config, language)
        raise ProjectOpsError("project_invalid", {"detail": "未知项目类别：%s" % category})

    def _read_land(self, root):
        from voicepack_backend.land_voicepack import load_land_store

        try:
            store = load_land_store(root)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)})
        items, order = {}, []
        for key in store.get("order") or []:
            row = store.get("items", {}).get(key)
            if not isinstance(row, dict):
                continue
            items[key] = self._land_item(key, row)
            order.append(key)
        return items, order

    def _read_air(self, root, config, language):
        from voicepack_backend.air_voicepack import load_air_store

        try:
            store = load_air_store(root)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)})
        partitions = store.get("languages") or {}
        wanted = language or str(config.get("language") or "zh")
        partition = partitions.get(wanted)
        if not isinstance(partition, dict):
            # 语种还没有分区：合法空态（不是错误），页面显示「暂无音频」。
            return {}, []
        items, order = {}, []
        for key in partition.get("order") or []:
            row = partition.get("items", {}).get(key)
            if not isinstance(row, dict):
                continue
            items[key] = self._air_item(key, row)
            order.append(key)
        return items, order

    @staticmethod
    def _audio_of(row):
        audio = row.get("current_audio")
        if not isinstance(audio, dict):
            return None
        path = str(audio.get("audio_path") or audio.get("path") or "")
        if not path:
            return None
        return audio, path

    def _land_item(self, key, row):
        audio = self._audio_of(row)
        return {
            "item_id": str(key),
            "label": str(row.get("filename") or key),
            "text": str(row.get("text") or "")[:120],
            "group": str(row.get("group_id") or ""),
            "has_audio": audio is not None,
            "audio_path": audio[1] if audio else "",
            "audio_sha256": str((audio[0] or {}).get("sha256") or "") if audio else "",
        }

    def _air_item(self, key, row):
        audio = self._audio_of(row)
        return {
            "item_id": str(key),
            "label": str(row.get("filename") or row.get("trigger_id") or key),
            "text": str(row.get("text") or "")[:120],
            "group": str(row.get("sheet") or ""),
            "has_audio": audio is not None,
            "audio_path": audio[1] if audio else "",
            "audio_sha256": str((audio[0] or {}).get("sha256") or "") if audio else "",
        }

    @staticmethod
    def _project_item(item):
        """列表投影：路径不进列表（KB 级纪律），播放/波形按 item_id 再取。"""
        return {
            "item_id": item["item_id"],
            "label": item["label"],
            "text": item["text"],
            "group": item["group"],
            "has_audio": item["has_audio"],
        }

    # ------------------------------------------------------------------ 波形

    def waveform(self, item_id, bins=PEAKS_COLUMNS) -> dict:
        if self.session is None:
            raise ProjectOpsError("session_required", {})
        if not isinstance(item_id, str) or not item_id:
            raise ProjectOpsError("bad_params", {"field": "item_id"})
        try:
            columns = int(bins)
        except (TypeError, ValueError):
            raise ProjectOpsError("bad_params", {"field": "bins"})
        if not 1 <= columns <= PEAKS_COLUMNS_MAX:
            raise ProjectOpsError("bad_params", {"field": "bins"})

        item = self.session["items"].get(item_id)
        if item is None:
            raise ProjectOpsError("audio_item_unknown", {"item_id": item_id})
        if not item["has_audio"]:
            raise ProjectOpsError("audio_missing", {"item_id": item_id})

        audio_path = Path(item["audio_path"])
        if not audio_path.is_file():
            raise ProjectOpsError("audio_missing", {"item_id": item_id, "path": str(audio_path)})

        try:
            info = peaks_from_file(audio_path, bins=columns)
        except (OSError, ValueError, EOFError) as exc:
            raise ProjectOpsError("audio_unreadable",
                                  {"item_id": item_id, "detail": str(exc)}) from exc
        return {
            "item_id": item_id,
            "audio_path": str(audio_path),
            "duration_ms": info["duration_ms"],
            "sample_rate": info["sample_rate"],
            "channels": info["channels"],
            "peaks": {"path": info["path"], "sha256": info["sha256"],
                      "columns": info["columns"]},
        }

    @staticmethod
    def _write_peaks(digest, blob):
        """内容寻址写入：同名即同一份字节，命中直接复用（不再写盘）。"""
        folder = peaks_directory()
        folder.mkdir(parents=True, exist_ok=True)
        target = folder / (digest + ".peaks")
        if target.is_file() and target.stat().st_size == len(blob):
            return target
        # Thumbnails and an opened editor may publish the same envelope concurrently.
        scratch = None
        try:
            with tempfile.NamedTemporaryFile(dir=folder, suffix=".tmp", delete=False) as output:
                scratch = Path(output.name)
                output.write(blob)
            try:
                os.replace(scratch, target)
            except PermissionError:
                if not target.is_file() or target.stat().st_size != len(blob):
                    raise
        finally:
            if scratch is not None:
                scratch.unlink(missing_ok=True)
        return target
