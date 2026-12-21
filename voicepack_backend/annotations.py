"""Python 3.9 annotation revisions shared by UI and workers; no model imports."""

from voicepack_backend.project_paths import project_descriptor_path

from voicepack_backend.project_access import ProjectBusyError, project_writer
from voicepack_backend.project_paths import project_record
import copy
import hashlib
import os
import threading
import uuid
import shutil
from pathlib import Path

from . import storage
from .clip_annotations import escape_list_field, split_list_line, unescape_list_field
from .configuration import LANGUAGES, normalize_project_language
from .storage import contained_path, file_hash, read_json, safe_id, utc_now, write_json, write_text_atomic


# 标注 metadata.json 的行数随样本线性增长（本机实测一行约 0.5–0.7 KB：绝对路径 +
# SHA-256 + 文本），一个数千行的语音包项目轻易越过 storage.MAX_JSON_BYTES 的 4 MiB
# 默认值。这份文档是合法的「会变大」记录，所以在这里显式放宽到 32 MiB（约 4.5 万行，
# 远超单个说话人的实际规模），而不是抬高全局默认值。
MANIFEST_JSON_BYTES = 32 * 1024 * 1024


class AnnotationError(ValueError):
    pass


class AnnotationConflict(AnnotationError):
    pass


_LOCKS = {}
_LOCK_GUARD = threading.Lock()
_AUDIO_EXTENSIONS = {".wav", ".mp3", ".flac", ".ogg", ".opus", ".m4a", ".aac", ".wma", ".aif", ".aiff"}
_INDEX_BUSY = "标注索引正由另一个程序改写；本次未写入，请稍后重试。"


def _lock(path):
    key = os.path.normcase(str(Path(path).resolve()))
    with _LOCK_GUARD:
        return _LOCKS.setdefault(key, threading.RLock())


def _cell(value, label, empty=False):
    value = str(value)
    if (not value.strip() and not empty) or any(char in value for char in ("|", "\r", "\n", "\x00")):
        raise AnnotationError("%s不能为空或含有竖线、换行、空字符" % label)
    return value


def _cell_text(value, label, empty=False):
    """标注文本字段专用校验——允许竖线/换行（.list 转义层已保护格式），
    仍拒空字符；空/空白语义与 _cell 一致。说话人/路径/语种等字段仍走 _cell
    （这些字段不许含分隔符）。"""
    value = str(value)
    if (not value.strip() and not empty) or "\x00" in value:
        raise AnnotationError("%s不能为空或含有空字符" % label)
    return value


def prepare_asr_inventory(audio_dir, recursive=False, progress=None):
    """Freeze readable audio identities. Call off the GUI thread for large data."""
    root = Path(audio_dir).resolve()
    if not root.is_dir():
        raise AnnotationError("音频目录不存在：%s" % root)
    iterator = root.rglob("*") if recursive else root.iterdir()
    paths = sorted((path for path in iterator if path.is_file()),
                   key=lambda path: str(path).casefold())
    if not any(path.suffix.lower() in _AUDIO_EXTENSIONS for path in paths):
        raise AnnotationError("音频目录没有支持的音频文件")
    items, names = [], set()
    for index, path in enumerate(paths):
        name = _cell(path.name, "音频文件名")
        skipped = path.suffix.lower() not in _AUDIO_EXTENSIONS
        if not skipped and name.casefold() in names:
            raise AnnotationError("音频文件名重复；GSV按文件名生成特征：%s" % name)
        if not skipped:
            names.add(name.casefold())
        path = path.resolve()
        _cell(path, "音频路径")
        before = path.stat()
        digest = file_hash(path) if not skipped else "0" * 64
        after = path.stat()
        if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
            raise AnnotationError("扫描期间音频发生改变：%s" % path)
        item_id = hashlib.sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()[:24]
        items.append({"item_id": item_id, "path": str(path), "name": name,
                      "size": after.st_size, "mtime_ns": after.st_mtime_ns, "sha256": digest})
        if skipped:
            items[-1]["skip_reason"] = "不支持的文件类型"
        if progress:
            progress(index + 1, len(paths))
    return {"schema_version": 1, "audio_dir": str(root), "items": items}


def _list_fields(list_path):
    with Path(list_path).open("r", encoding="utf-8-sig") as handle:
        for line_number, line in enumerate(handle, 1):
            if not line.strip():
                continue
            fields = split_list_line(line.rstrip("\r\n"))
            if len(fields) != 4 or not all(field.strip() for field in fields):
                raise AnnotationError(".list 第%s行必须为音频|说话人|语种|文本四个非空字段" % line_number)
            yield line_number, fields


def list_speaker_labels(list_path):
    labels = sorted({fields[1] for _, fields in _list_fields(list_path)})
    if not labels:
        raise AnnotationError(".list没有有效标注")
    return labels


def _audio_field(value):
    return Path(value.strip(" '\"\n\u202a").replace("\\", os.sep).replace("/", os.sep))


def preview_list_sources(list_path, audio_dir=""):
    """Resolve only the paths named in the list, independently for each source label."""
    parent = Path(list_path).resolve().parent
    current = Path(audio_dir).resolve() if audio_dir else None
    sources = {}
    for number, (audio, label, _, _) in _list_fields(list_path):
        entry = sources.setdefault(label, {"audio_dir": "", "reason": ""})
        if entry["reason"]:
            continue
        field = _audio_field(audio)
        try:
            candidates = [field] if field.is_absolute() else [parent / field]
            if not field.is_absolute() and current:
                # A missing speaker subdirectory cannot silently become another
                # speaker's same-named WAV in the current dataset.
                candidates.append(current / field)
                if field.parent != Path(".") and candidates[0].is_file():
                    candidates.append(current / field.name)
            files = {p.resolve() for p in candidates if p.is_file() and p.stat().st_size}
        except (OSError, ValueError):
            files = set()
        if not files:
            entry["reason"] = f".list 第{number}行找不到可用音频：{audio}。请手动选择音频目录。"
        elif len(files) > 1:
            entry["reason"] = f".list 第{number}行的 {field.name} 有多个匹配。请手动选择音频目录。"
        else:
            directory = str(files.pop().parent)
            if entry["audio_dir"] and entry["audio_dir"] != directory:
                entry["reason"] = "此标签的音频分布在多个目录。请手动选择包含这些文件的目录。"
            else:
                entry["audio_dir"] = directory
        if entry["reason"]:
            entry["audio_dir"] = ""
    if not sources:
        raise AnnotationError(".list没有有效标注")
    return sources


def read_list(list_path, audio_dir="", source_label=None, *, use_selected_directory=False):
    rows, seen = [], set()
    directory = Path(audio_dir).resolve() if audio_dir else None
    for line_number, (audio, label, source_language, text) in _list_fields(list_path):
        if source_label is not None and label != source_label:
            continue
        language = LANGUAGES.get(source_language.strip())
        if language is None:
            raise AnnotationError(".list 第%s行语种不支持：%s" % (line_number, source_language))
        path = _audio_field(audio)
        if use_selected_directory or not path.is_absolute() or not path.is_file():
            if directory is None:
                raise AnnotationError(".list 第%s行找不到音频：%s；可选择当前音频目录按文件名关联" % (line_number, audio))
            path = directory / path.name
            if not path.is_file():
                raise AnnotationError(".list 第%s行找不到音频：%s；当前音频目录中也没有 %s" % (line_number, audio, path))
            # 保留原相对写法供另存。跨机器重选的旧绝对地址必须指向实际关联文件。
            if _audio_field(audio).is_absolute():
                audio = str(path)
        path = path.resolve()
        stat = path.stat()
        if not stat.st_size:
            raise AnnotationError(".list 第%s行音频文件为空：%s" % (line_number, path))
        if path.name.casefold() in seen:
            raise AnnotationError(".list 第%s行音频文件名重复：%s" % (line_number, path.name))
        seen.add(path.name.casefold())
        rows.append({"item_id": hashlib.sha256(os.path.normcase(str(path)).encode("utf-8")).hexdigest()[:24],
                     "path": str(path), "name": path.name, "size": stat.st_size, "mtime_ns": stat.st_mtime_ns,
                     "sha256": file_hash(path), "speaker_label": _cell(label, "说话人标签"),
                     "source_audio": audio, "source_language": source_language,
                     "language": language, "text": _cell_text(unescape_list_field(text), "标注文本"), "status": "succeeded",
                     "error": "", "edited": False, "reviewed": False})
    if not rows:
        raise AnnotationError("所选来源标签在 .list 中没有条目：%s" % source_label if source_label is not None else ".list没有有效标注")
    return rows


def _rows(metadata):
    if isinstance(metadata.get("rows"), list):
        return copy.deepcopy(metadata["rows"])
    items = metadata.get("items", [])
    results = metadata.get("results", [])
    if isinstance(results, dict):
        results = [dict(value, item_id=key) for key, value in results.items()]
    by_id = {entry.get("item_id"): entry for entry in results}
    if len(by_id) != len(results):
        raise AnnotationError("识别结果包含重复item ID")
    if set(by_id) - {entry.get("item_id") for entry in items}:
        raise AnnotationError("识别结果包含输入清单以外的item ID")
    return [dict(item, **{key: value for key, value in by_id.get(item.get("item_id"), {}).items()
                        if key not in {"path", "size", "mtime_ns", "sha256", "name"}}) for item in items]


def row_stats(rows):
    succeeded = sum(row["status"] == "succeeded" for row in rows)
    failed = sum(row["status"] == "failed" for row in rows)
    skipped = sum(row["status"] == "skipped" for row in rows)
    return {"total": len(rows), "processed": succeeded + failed + skipped, "succeeded": succeeded,
            "failed": failed, "skipped": skipped, "pending": len(rows) - succeeded - failed - skipped}


def review_summary(rows):
    """Count explicit human flags separately from ASR completion outcomes."""
    valid = [row for row in rows if row["status"] == "succeeded"]
    reviewed = sum(row.get("reviewed") is True for row in valid)
    return {"total": len(rows), "succeeded": len(valid), "reviewed": reviewed,
            "unreviewed": len(valid) - reviewed,
            "edited": sum(row.get("edited") is True for row in rows),
            "all_successes_reviewed": bool(valid) and reviewed == len(valid)}


def _asr_source(record):
    existing = record.get("asr_source")
    if existing:
        return copy.deepcopy(existing)
    task_id = record.get("source_task_id") or record.get("task_id")
    if not task_id:
        return None
    result = {"task_id": task_id, "revision": record["revision"],
              "metadata_path": record["metadata_path"], "list_path": record["list_path"],
              "validated": record.get("validated"), "outcome": record.get("outcome"),
              "stats": copy.deepcopy(record["stats"])}
    for key in ("engine", "device", "compute_type", "language", "model_identity", "model_path", "completed_at"):
        if key in record:
            result[key] = copy.deepcopy(record[key])
    return result


class AnnotationStore:
    def __init__(self, project_path, speaker_id, project_id=None):
        self.project_path = Path(project_path).resolve()
        self.speaker_id = safe_id(speaker_id, "说话人ID")
        config = read_json(project_descriptor_path(self.project_path))
        try:
            speaker = next(entry for entry in config["speakers"] if entry["id"] == speaker_id)
        except (KeyError, StopIteration):
            raise AnnotationError("项目中不存在目标说话人")
        dataset = contained_path(self.project_path, self.project_path / speaker["dataset_path"])
        if not dataset.is_dir():
            raise AnnotationError("说话人数据目录不存在")
        self.root = contained_path(self.project_path, dataset / "annotations")
        self.index_path = contained_path(self.root, self.root / "index.json")
        self.speaker_label = self.speaker_id
        self.language = normalize_project_language(config["language"])
        draft_path = project_record(self.project_path, "training_workspace.json")
        saved_id = read_json(draft_path).get("project_id") if draft_path.is_file() else None
        if project_id and saved_id and project_id != saved_id:
            raise AnnotationError("标注请求的项目ID与已保存项目不一致")
        self.project_id = project_id or saved_id
        if not self.project_id:
            raise AnnotationError("请先保存项目训练草稿，以确定项目ID")

    def _index(self):
        if not self.index_path.is_file():
            return {"schema_version": 1, "project_id": self.project_id, "speaker_id": self.speaker_id,
                    "active_revision": "", "revisions": {}}
        index = read_json(self.index_path)
        if (index.get("schema_version") != 1 or index.get("project_id") != self.project_id
                or index.get("speaker_id") != self.speaker_id or not isinstance(index.get("revisions"), dict)):
            raise AnnotationError("标注索引格式或项目说话人归属无效")
        return index

    def current_revision(self):
        return self._index().get("active_revision", "")

    def list_revisions(self):
        return list(self._index()["revisions"].values())

    def _normalize(self, rows, requested_language=None):
        normalized, ids, names = [], set(), set()
        for source in rows:
            row = copy.deepcopy(source)
            item_id = safe_id(row.get("item_id", ""), "标注item ID")
            path = Path(row.get("path", ""))
            if not path.is_absolute():
                raise AnnotationError("标注音频路径必须为绝对路径")
            path = path.resolve()
            name = path.name
            if item_id in ids or name.casefold() in names:
                raise AnnotationError("标注包含重复item ID或音频文件名")
            ids.add(item_id)
            names.add(name.casefold())
            raw_language = str(row.get("language") or requested_language or self.language).strip()
            language = LANGUAGES.get(raw_language, raw_language)
            text = _cell_text(row.get("text", ""), "标注文本", empty=True)
            status = row.get("status", "pending")
            if status == "ok":
                status = "succeeded"
            if status not in {"succeeded", "failed", "pending", "skipped"} or status == "succeeded" and not text:
                raise AnnotationError("标注状态无效，成功项必须有文本")
            if row.get("skip_reason") and status != "skipped":
                raise AnnotationError("不支持的跳过项不能编辑成可训练标注")
            if status == "succeeded" and language not in LANGUAGES.values():
                raise AnnotationError("成功标注的语种不受支持")
            row.setdefault("source_label", row.get("speaker_label", ""))
            if row.get("source_audio"):
                original_audio = _cell(row["source_audio"], "原标注音频字段")
                cleaned = original_audio.strip(" '\"\n\u202a").replace("\\", os.sep).replace("/", os.sep)
                original_path = Path(cleaned)
                if original_path.name != name or (original_path.is_absolute() and
                                                  original_audio != str(path) and original_path.resolve() != path):
                    raise AnnotationError("原标注音频字段与已关联音频不一致")
            if row.get("source_language"):
                _cell(row["source_language"], "原标注语种字段")
            row.update(item_id=item_id, path=_cell(path, "音频路径"), name=_cell(name, "音频文件名"),
                       language=language, text=text, status=status,
                       speaker_label=_cell(row.get("speaker_label") or self.speaker_label, "说话人标签"), error=str(row.get("error", "")),
                       edited=bool(row.get("edited", False)), reviewed=bool(row.get("reviewed", False)))
            normalized.append(row)
        if not normalized:
            raise AnnotationError("标注不能没有样本")
        if len({row["speaker_label"] for row in normalized if row["status"] == "succeeded"}) > 1:
            raise AnnotationError("单个说话人标注不能混入多个来源标签")
        return normalized

    @staticmethod
    def _list_text(rows):
        lines = []
        for row in rows:
            if row["status"] != "succeeded":
                continue
            source_language = row.get("source_language", "")
            language = source_language if LANGUAGES.get(source_language.strip()) == row["language"] else row["language"]
            lines.append("%s|%s|%s|%s\n" % (row.get("source_audio") or row["path"],
                                            row["speaker_label"], language,
                                            escape_list_field(row["text"])))
        return "".join(lines)

    def read_manifest(self, metadata_path):
        from .project_relocation import project_path_context, resolve_project_path
        # 一批逐行解析共用同一份描述符/迁移证明快照：旧写法每行都要重读并重解析
        # 描述符、重读迁移证明、重 resolve 根与锚点，1000 行标注的这一次校验实测
        # 7.4s（2026-10-26 分相剖析，每行 ~7ms 全是重复文件系统调用）。校验项一个
        # 没减；末尾 verify_unchanged 保证整批读取期间描述符与证明没被换掉，比逐行
        # 各读各的更强（不会混用两份迁移记录）。
        context = project_path_context(self.project_path)
        path = contained_path(self.root, resolve_project_path(self.project_path, metadata_path,
                                                              _context=context))
        metadata = read_json(path, limit=MANIFEST_JSON_BYTES)
        if (metadata.get("schema_version") != 1 or metadata.get("project_id") != self.project_id
                or metadata.get("speaker_id") != self.speaker_id):
            raise AnnotationError("标注文件的项目或说话人归属不一致")
        revision = safe_id(metadata.get("revision") or metadata.get("task_id"), "标注revision")
        if path.parent != contained_path(self.root, self.root / revision):
            raise AnnotationError("标注revision与私有目录不一致")
        rows = self._normalize(_rows(metadata), metadata.get("language"))
        stats = row_stats(rows)
        saved_stats = dict(metadata.get("stats") or {})
        if saved_stats:
            saved_stats.setdefault("skipped", 0)
        if saved_stats and (saved_stats != stats or any(type(value) is not int or value < 0 for value in saved_stats.values())):
            raise AnnotationError("标注计数与逐项结果不一致")
        list_path = contained_path(path.parent, resolve_project_path(self.project_path, metadata.get("list_path") or path.parent / "annotations.list", _context=context))
        if stats["succeeded"] and (metadata.get("validated") is not False or list_path.is_file()):
            if not list_path.is_file():
                raise AnnotationError("标注缺少成功项.list文件")
            # A worker label may differ from the display name. Check the actual
            # rows with that original single label before normalizing ownership.
            expected = self._list_text(rows)
            list_bytes = list_path.read_bytes()
            actual = list_bytes.decode("utf-8-sig")
            if actual.splitlines() != expected.splitlines():
                fields = [split_list_line(line) for line in actual.splitlines() if line.strip()]
                if len(fields) != stats["succeeded"] or any(len(field) != 4 for field in fields):
                    raise AnnotationError("标注.list与逐项结果不一致")
                expected_fields = [split_list_line(line) for line in expected.splitlines()]
                # 兼容旧版未转义的文本，仍须通过逐项及原始清单摘要校验。
                if any((a[0], a[1], LANGUAGES.get(a[2].strip())) != (b[0], b[1], LANGUAGES.get(b[2].strip()))
                       or a[3] not in (b[3], unescape_list_field(b[3]))
                       for a, b in zip(fields, expected_fields)) or len({f[1] for f in fields}) != 1:
                    raise AnnotationError("标注.list与逐项结果不一致")
            if metadata.get("list_sha256") and hashlib.sha256(list_bytes).hexdigest() != metadata["list_sha256"]:
                raise AnnotationError("标注.list内容已改变")
        # Validate original list bytes and row correspondence BEFORE resolving
        # historical paths. Original metadata and review evidence stay intact.
        # _normalize 已解析音频绝对地址。同址项目没有历史根或迁移表时，
        # 不为每个字段再查一遍项目描述和文件。旧布局、迁移及重命名仍走原解析。
        same_root = (not context.proof and context.config.get("recorded_root")
                     and all(anchor == context.root for anchor in context.anchors))
        for row in rows:
            original = row["path"]
            if not same_root:
                row["path"] = str(resolve_project_path(self.project_path, original, _context=context))
            if row.get("source_audio") == original:
                row["source_audio"] = row["path"]
            elif row.get("source_audio") and Path(row["source_audio"]).is_absolute():
                row["source_audio"] = str(resolve_project_path(self.project_path, row["source_audio"],
                                                               _context=context))
        context.verify_unchanged()
        return dict(metadata, revision=revision, rows=rows, stats=stats, list_path=str(list_path),
                    metadata_path=str(path), active_revision=self.current_revision())

    def read_revision(self, revision=None):
        revision = revision or self.current_revision()
        if not revision:
            raise AnnotationError("该说话人尚无标注revision")
        return self.read_manifest(self.root / safe_id(revision, "标注revision") / "metadata.json")

    @project_writer('self', 'project_path')
    def register_result(self, metadata_path):
        with _lock(self.index_path):
            try:
                # 索引是「读出→加一条修订→整份写回」：两进程各写各的修订时，后写者会
                # 把前者刚登记的条目整份抹掉。独占租约（E2）盖住整段，拿不到就报冲突。
                # 锁文件放在 annotations/ 的上一级（dataset）：annotations/ 是纯修订数据
                # 目录，失败的发布必须能让它回到零条目；锁名仍由 index.json 派生。
                with storage.exclusive_store_lease(self.index_path, lock_dir=self.root.parent):
                    record = self.read_manifest(metadata_path)
                    index = self._index()
                    index["revisions"][record["revision"]] = {
                        "revision": record["revision"], "metadata_path": record["metadata_path"],
                        "list_path": record["list_path"], "stats": record["stats"],
                        "source_task_id": record.get("source_task_id") or record.get("task_id", ""),
                        "created_at": record.get("created_at", utc_now()), "candidate": True,
                    }
                    write_json(self.index_path, index)
                    return record
            except ProjectBusyError as exc:
                raise AnnotationConflict(_INDEX_BUSY) from exc

    @project_writer('self', 'project_path')
    def activate_revision(self, revision, expected_revision, confirmed_partial=False):
        with _lock(self.index_path):
            try:
                with storage.exclusive_store_lease(self.index_path, lock_dir=self.root.parent):
                    index = self._index()
                    if index.get("active_revision", "") != expected_revision:
                        raise AnnotationConflict("另一处已修改当前标注；请重新加载后再保存")
                    record = self.read_revision(revision)
                    if record.get("validated") is False:
                        raise AnnotationError("该运行未完成验证；请校对并保存新revision后采用")
                    if not record["stats"]["succeeded"]:
                        raise AnnotationError("没有成功标注，不能用于格式化")
                    if record["stats"]["failed"] + record["stats"]["pending"] and not confirmed_partial:
                        raise AnnotationError("标注存在失败或未处理项；须明确确认只采用成功项")
                    index["active_revision"] = record["revision"]
                    index["revisions"].setdefault(record["revision"], {"revision": record["revision"],
                        "metadata_path": record["metadata_path"], "list_path": record["list_path"], "stats": record["stats"]})["candidate"] = False
                    index["revisions"][record["revision"]]["partial_confirmed"] = bool(confirmed_partial)
                    write_json(self.index_path, index)
                    return dict(record, active_revision=record["revision"])
            except ProjectBusyError as exc:
                raise AnnotationConflict(_INDEX_BUSY) from exc

    @project_writer('self', 'project_path')
    def save_revision(self, rows, expected_revision, allow_partial=False, source_task_id="", activate=True,
                      base_revision=None, metadata=None):
        rows = self._normalize(rows)
        stats = row_stats(rows)
        if activate and not stats["succeeded"]:
            raise AnnotationError("没有成功标注，不能保存为当前标注")
        if activate and stats["failed"] + stats["pending"] and not allow_partial:
            raise AnnotationError("存在失败或未处理项；请确认只采用成功项")
        with _lock(self.index_path):
            try:
                # 租约必须从 CAS 检查一直盖到写回索引（含末尾 register/activate）：
                # 只锁写那一步时，两进程都已读到同一个 expected_revision，第二份写入
                # 会以同样的修订号覆盖第一份，CAS 形同虚设（E2）。
                with storage.exclusive_store_lease(self.index_path, lock_dir=self.root.parent):
                    return self._publish_revision(rows, stats, expected_revision, source_task_id,
                                                  activate, base_revision, metadata, allow_partial)
            except ProjectBusyError as exc:
                raise AnnotationConflict(_INDEX_BUSY) from exc

    def _publish_revision(self, rows, stats, expected_revision, source_task_id, activate,
                          base_revision, metadata, allow_partial):
        if self.current_revision() != expected_revision:
            raise AnnotationConflict("当前标注revision已改变；请重新加载，未覆盖原文件")
        revision = uuid.uuid4().hex
        directory = contained_path(self.root, self.root / revision)
        staging = contained_path(self.root, self.root / (".revision-" + revision + ".tmp"))
        list_path = directory / "annotations.list"
        document = {}
        inherited_revision = base_revision if base_revision is not None else expected_revision
        base = None
        if inherited_revision:
            base = self.read_revision(inherited_revision)
            for key in ("imported_from", "source_list_paths", "audio_dir", "asr_source", "asr_history"):
                if key in base:
                    document[key] = copy.deepcopy(base[key])
            source_task_id = source_task_id or base.get("source_task_id") or base.get("task_id") or ""
            source = _asr_source(base)
            if source:
                document["asr_source"] = source
            document["base_snapshot"] = {
                "revision": base["revision"], "metadata_path": base["metadata_path"],
                "metadata_sha256": file_hash(base["metadata_path"]),
                "list_path": base["list_path"],
                "list_sha256": file_hash(base["list_path"]) if Path(base["list_path"]).is_file() else "",
                "source_task_id": base.get("source_task_id") or base.get("task_id") or "",
            }
        document.update(metadata or {})
        if document.get("retry_manifest"):
            retry = self.read_manifest(document["retry_manifest"])
            source = _asr_source(retry)
            if source:
                history = list(document.get("asr_history") or [])
                previous = document.get("asr_source")
                if previous and previous.get("task_id") != source["task_id"] and not any(entry.get("task_id") == previous.get("task_id") for entry in history):
                    history.append(previous)
                document["asr_history"], document["asr_source"] = history, source
        document.update(schema_version=1, project_id=self.project_id, speaker_id=self.speaker_id,
                        revision=revision, parent_revision=base_revision if base_revision is not None else expected_revision,
                        source_task_id=source_task_id, created_at=utc_now(), rows=rows, stats=stats,
                        review_summary=review_summary(rows),
                        validated=True, outcome="partial" if stats["failed"] + stats["pending"] else "succeeded",
                        list_path=str(list_path))
        try:
            staging.mkdir(parents=True, exist_ok=False)
            with (staging / "annotations.list").open("w", encoding="utf-8", newline="\n") as handle:
                handle.write(self._list_text(rows))
                handle.flush()
                os.fsync(handle.fileno())
            document["list_sha256"] = file_hash(staging / "annotations.list")
            write_json(staging / "metadata.json", document)
            # staging→修订目录的换入会被杀软/索引器的瞬时句柄打断（WinError 5/32，本机
            # 全量测试实测过）；短暂退避重试，其他错误立即抛出。
            storage.retry_on_transient_handle(lambda: os.replace(str(staging), str(directory)))
        finally:
            if staging.exists():
                # 清理不得盖掉 393 换入的真实失败：整棵暂存树刚写完，正是杀软/索引器最爱
                # 短暂握住的形态，裸 rmtree 一旦被 WinError 32/5 拒绝，排障者看到的就是
                # 「删不掉临时目录」而不是「换入被拒」。先按瞬时句柄退避重试，仍然失败就
                # 留着这棵私有的 .revision-*.tmp：修订列表与读取都走 index，且 safe_id 不
                # 接受点号，孤儿目录不会被当成一个修订。
                try:
                    # attempts=3 是有意的短阶梯：这条链由 annotation_editor 的按钮槽直接同步
                    # 调用（GUI 线程），换入那一档已经最多等 1.55s，清理再叠满就会到 3.1s。
                    # 本机实测这类句柄在 121–160ms 内自己释放，0.05+0.1=0.15s 已经覆盖，
                    # 上限 1.7s 而不是 3.1s。
                    storage.retry_on_transient_handle(
                        lambda: shutil.rmtree(str(contained_path(self.root, staging))), attempts=3)
                except OSError:
                    pass
        record = self.register_result(directory / "metadata.json")
        return self.activate_revision(revision, expected_revision, allow_partial) if activate else record

    @project_writer('self', 'project_path')
    def import_list(self, list_path, audio_dir="", confirmed_mapping=False, source_labels=None,
                    expected_revision="", activate=True, *, use_selected_directory=False, mark_reviewed=False):
        if not confirmed_mapping:
            raise AnnotationError("导入前须明确确认外部标签映射到当前项目说话人")
        if source_labels is not None and len(set(source_labels)) != 1:
            raise AnnotationError("必须选择单个来源说话人标签；不能把多个标签合并为一位说话人")
        rows = read_list(list_path, audio_dir, source_labels[0] if source_labels else None,
                         use_selected_directory=use_selected_directory)
        if len({row["speaker_label"] for row in rows}) != 1:
            raise AnnotationError("外部标注包含多个说话人；请选择要映射的标签")
        if mark_reviewed is True:
            for row in rows:
                row["reviewed"] = True
        # GSV uses a single directory as an unconditional basename override.
        # A managed list spanning directories already names each resolved file.
        parents = {Path(row["path"]).parent for row in rows}
        directory = str(parents.pop()) if len(parents) == 1 else ""
        return self.save_revision(rows, expected_revision=expected_revision, activate=activate,
                                  metadata={"imported_from": str(Path(list_path).resolve()), "audio_dir": directory})

    @project_writer('self', 'project_path')
    def export_list(self, destination, revision=None):
        record = self.read_revision(revision)
        destination = Path(destination).resolve()
        if destination.is_relative_to(self.root):
            raise AnnotationError("另存为不能覆盖私有标注revision")
        protected = [row["path"] for row in record["rows"]] + record.get("source_list_paths", [])
        if record.get("imported_from"):
            protected.append(record["imported_from"])
        if any(os.path.normcase(str(Path(path).resolve())) == os.path.normcase(str(destination)) for path in protected):
            raise AnnotationError("另存为不能覆盖原音频或原外部标注")
        if not record["stats"]["succeeded"]:
            raise AnnotationError("没有可导出的成功标注")
        destination.parent.mkdir(parents=True, exist_ok=True)
        # 门面替掉这里的裸 os.replace + 裸 unlink：刚落盘的 .list 正是杀软/索引器最爱短暂握住的
        # 形态（WinError 5/32），而 finally 里的清理一旦抛异常就会盖掉换入的真实失败。临时名
        # 仍是「隐藏 + 目标名派生 + 每次调用私有随机 + .tmp」，newline 沿用默认（Windows CRLF）
        # 保住旧 .list 的换行语义。
        write_text_atomic(destination, self._list_text(record["rows"]))
        return destination

    @project_writer('self', 'project_path')
    def merge_result(self, metadata_path, parent_revision):
        new = self.register_result(metadata_path)
        if not parent_revision:
            return new
        parent = self.read_revision(parent_revision)
        replacements = {row["item_id"]: row for row in new["rows"]}
        rows = []
        for row in parent["rows"]:
            replacement = replacements.pop(row["item_id"], None)
            if replacement and row.get("sha256") != replacement.get("sha256"):
                raise AnnotationError("重试音频身份已改变，不能合并到旧标注")
            rows.append(row if row.get("edited") or replacement is None else replacement)
        if replacements:
            raise AnnotationError("重试包含原revision以外的音频，不能合并")
        return self.save_revision(rows, expected_revision=self.current_revision(), activate=False,
                                  base_revision=parent_revision, source_task_id=new.get("task_id", ""),
                                  metadata={"retry_manifest": str(metadata_path)})


def validate_managed_list(project_path, speaker_id, list_path, project_id=None):
    """Guard managed partial output even when a user pastes its path manually."""
    store = AnnotationStore(project_path, speaker_id, project_id)
    source = Path(list_path).resolve()
    if not source.is_relative_to(store.root):
        return None
    record = store.read_manifest(source.parent / "metadata.json")
    if Path(record["list_path"]).resolve() != source or record.get("validated") is not True:
        raise AnnotationError("托管标注未完成验证或标注路径与revision不一致")
    if record["stats"]["failed"] + record["stats"]["pending"]:
        entry = store._index()["revisions"].get(record["revision"], {})
        if not entry.get("partial_confirmed"):
            raise AnnotationError("部分ASR结果尚未确认采用；请先确认仅使用成功项")
    return record
