"""M1 项目 op（docs/ipc_protocol.md §6）：project.recent.list / project.open。

只做「服务侧语义 + 稳定消息码」：打开走廊沿用 ProjectStore 的权威校验与最近
索引租约（record_opened），不新造缓存、不改 for_display 口径。GUI 侧的对话框
（同 ID 多位置选择/恢复确认）在 M1 不搬——服务以显式消息码交还，界面渲染文案。
"""

import os
from pathlib import Path

from voicepack_backend.project_access import (
    ProjectBusyError,
    access_state,
    assert_project_writable,
)
from voicepack_backend.project_paths import ProjectPathError, project_record, project_root_from_descriptor
from voicepack_backend.project_store import ProjectError, ProjectStore
from voicepack_backend.storage import read_audio_track_index, read_json

RECENT_LIMIT_MAX = 12


def _cover_revision(config):
    cover = config.get("cover")
    return str(cover.get("sha256") or "") if isinstance(cover, dict) else ""


def _cover_path(root, config):
    """描述符里的封面相对路径 → 绝对路径；缺/坏/被换成符号链接都当作没有封面。"""
    from voicepack_backend.cover_image import (COVER_LEGACY_RELATIVE_PATH,
                                               COVER_RELATIVE_PATH, cover_file_ok)
    from voicepack_backend.project_store import ProjectError, _safe_relative_path
    cover = config.get("cover") if isinstance(config, dict) else None
    relative = str(cover.get("path") or "") if isinstance(cover, dict) else ""
    # 只验文件头与形态，不重算 sha：列表每次刷新都要问 12 行，哈希 2MB×12 是白付的
    # 同步开销；sha 留在描述符里作来源凭证（迁移门用它比对文件）。
    # 越界/重解析点检查走仓内同一把尺子（_safe_relative_path 解析后再验包含关系）。
    candidates = []
    for value in (relative, COVER_RELATIVE_PATH, COVER_LEGACY_RELATIVE_PATH):
        if not value:
            continue
        try:
            candidates.append(_safe_relative_path(value, root))
        except ProjectError:
            continue
    for candidate in candidates:
        if cover_file_ok(candidate):
            return str(candidate)
    # 描述符记的路径查不到时兜底看两个规范位置：布局迁移把描述符从根挪到 info/ 后，
    # 老 config 里的 cover.path 会指空，这里不兜底就是「封面无声消失」。
    return ""

def _descriptor_problem(root):
    """描述入口的稳定分类（只判文件形态，不嗅探后端文案）。

    返回 project_descriptor_missing / project_descriptor_dual，或空串（可继续
    走完整校验）。界面按码渲染主文案，细节仍留在 detail/error 里。
    """
    try:
        old = root / "project.json"
        current = root / "info" / "project.json"
        old_exists = old.exists()
        current_exists = current.exists()
        if old_exists and current_exists:
            return "project_descriptor_dual"
        entry = current if current_exists else old
        if not entry.is_file():
            return "project_descriptor_missing"
    except OSError:
        return ""
    return ""


class ProjectOpsError(Exception):
    """映射为 rep 失败：code 是协议 §6 登记的消息码，params 只放原始值。"""

    def __init__(self, code, params=None):
        self.code = code
        self.params = dict(params or {})
        super().__init__(code)


def _unavailable_reason(root, error):
    """不可用条目的（码, 参数）分类：路径缺失/描述入口问题/其余走通用码。

    通用码仍带 detail（后端原文），界面主文案按码翻译；detail 只进日志。
    """
    try:
        if not root.exists():
            return "project_not_found", {"path": str(root)}
    except OSError:
        return "project_invalid", {"detail": error}
    problem = _descriptor_problem(root)
    if problem:
        return problem, {"path": str(root)}
    return "project_invalid", {"detail": error}


class ProjectOps:
    def __init__(self, store=None):
        self._store = store
        #: 最近一次成功打开的 {path, config}；train.* 复用它，避免同一动作里
        #: 再跑一遍完整校验（协议 §7 的每动作消息预算）。
        self.opened: dict | None = None
        self._lyrics_runner = None
        self._lyrics_context = None
        self._lyrics_sender = None
        self._removal_runner = None
        self._location_hook = None

    def bind_location_hook(self, callback):
        """Use the service's existing work/task owners before changing location."""
        self._location_hook = callback

    @property
    def store(self):
        if self._store is None:
            # 隔离测试/预算门专用：VOCALIS_RECENT_INDEX 指向临时索引，
            # 避免验证跑写真实 user_data（生产不设置该变量）。
            override = os.environ.get("VOCALIS_RECENT_INDEX", "").strip()
            self._store = ProjectStore(Path(override)) if override else ProjectStore()
        return self._store

    def list_recent(self, limit=8):
        if not isinstance(limit, int) or isinstance(limit, bool) or not (
                1 <= limit <= RECENT_LIMIT_MAX):
            raise ProjectOpsError("bad_params", {"field": "limit"})
        try:
            entries = self.store.list_recent_details(limit=limit, include_unavailable=True)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("recent_index_error", {"detail": str(exc)})
        out = []
        for entry in entries:
            config = entry.config or {}
            row = {
                "path": str(entry.path),
                "name": str(config.get("name") or entry.path.name),
                "project_id": str(config.get("project_id") or ""),
                "category": str(config.get("category") or ""),
                "language": str(config.get("language") or ""),
                "workflow": str(config.get("workflow") or ("gsv" if not entry.error else "")),
                "last_opened_at": (entry.last_opened_at.isoformat()
                                   if entry.last_opened_at else None),
                "available": not entry.error,
                "error": entry.error or "",
                # 封面：项目内文件的绝对路径；没有或读不到就是空串（界面回退占位徽标）。
                "cover_path": _cover_path(Path(entry.path), config),
                "cover_revision": _cover_revision(config),
                # 只读展示投影（工作区表格/详情面板）：说话人数与创建时间
                "speakers": len(config.get("speakers") or []) if isinstance(config.get("speakers"), list) else 0,
                "created_at": str(config.get("created_at") or ""),
            }
            if entry.error:
                # 不可用条目的主文案走稳定码（三语可译）；error 仍是后端原文，
                # 只作诊断细节，不再直接当副标题显示。
                row["error_code"], row["error_params"] = _unavailable_reason(
                    Path(entry.path), entry.error)
            out.append(row)
        return {"entries": out}

    def recent_stages(self, payload):
        from voicepack_backend.workspace_canvas import recent_stage_lanes

        root = self._root_arg(payload, "path")
        try:
            config = self.store.recent_config(root, payload.get("project_id"))
            return {"lanes": recent_stage_lanes(root, config) if config.get("workflow") != "tools" else []}
        except (ProjectError, OSError, ValueError) as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)}) from exc

    def speaker_sources(self):
        from voicepack_backend.speaker_reuse import read_source

        projects = []
        for entry in self.store.list_recent_details(limit=None):
            config = entry.config
            if not config or config.get("workflow") == "tools":
                continue
            project = {"project_id": config["project_id"], "path": str(entry.path),
                       "name": str(config.get("name") or entry.path.name), "speakers": []}
            for speaker in config["speakers"]:
                row = read_source(entry.path, config["project_id"], speaker["id"],
                                  config=config, use_copies=False, catalogue=True)
                project["speakers"].append({key: row[key] for key in
                    ("speaker_id", "name", "version", "model_configured", "card_count")})
            projects.append(project)
        return {"projects": projects}

    def resolve_speaker_source(self, payload, *, use_copies=True):
        from voicepack_backend.speaker_reuse import read_source

        path, project_id, speaker_id = (payload.get(key) for key in ("path", "project_id", "speaker_id"))
        if not all(isinstance(value, str) and value.strip() for value in (path, project_id, speaker_id)):
            raise ProjectOpsError("bad_params", {"field": "speaker_source"})
        try:
            root = Path(path).resolve()
            if root not in {Path(item).resolve() for item in self.store.locations_for_id(project_id)}:
                raise ValueError("来源项目已移出项目列表或身份已改变，请刷新。")
            return read_source(root, project_id, speaker_id, use_copies=use_copies)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)}) from exc

    def open(self, path, confirmed_project_id="", *, expected_workflow="", _relocation=None, _patch=False):
        raw = path.strip() if isinstance(path, str) else ""
        if not raw:
            raise ProjectOpsError("bad_params", {"field": "path"})
        # 先归一化为绝对路径：same_id 比对用的是 locations_for_id 的解析路径，
        # 相对路径曾被当成「第二个副本」（真窗缺陷：--open 相对路径必报重名）。
        try:
            root = Path(raw).resolve()
        except OSError:
            root = Path(raw)  # 解析失败（超长/坏路径）交给后续存在性/校验判定
        if root.name in ("project.json", "info"):
            try:
                root = project_root_from_descriptor(root if root.name == "project.json"
                                                    else root / "project.json")
            except ProjectPathError as exc:
                raise ProjectOpsError("project_invalid", {"detail": str(exc)})
        if not root.exists():
            raise ProjectOpsError("project_not_found", {"path": str(root)})
        descriptor_problem = _descriptor_problem(root)
        if descriptor_problem:
            raise ProjectOpsError(descriptor_problem, {"path": str(root)})

        try:
            state = access_state(root)
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)})
        if state.get("state") == "deleting":
            params = {"path": str(root)}
            try:
                # 恢复要的是项目身份而不是路径文本：带上它，界面才能直接恢复。
                params["project_id"] = str(self.store.load_project(root).get("project_id") or "")
            except (ProjectError, ValueError, OSError):
                pass
            raise ProjectOpsError("project_needs_restore", params)
        try:
            assert_project_writable(root)
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)})

        try:
            config = self.store.load_project(root)
        except (ProjectError, ValueError) as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)})

        if expected_workflow not in ("", "gsv", "tools"):
            raise ProjectOpsError("bad_params", {"field": "expected_workflow"})
        if expected_workflow and config.get("workflow", "gsv") != expected_workflow:
            raise ProjectOpsError("project_invalid", {"detail":
                "请选择语音工作台项目。" if expected_workflow == "tools" else "请选择项目制作项目。"})
        identity = str(config.get("project_id") or "")
        if confirmed_project_id and confirmed_project_id != identity:
            raise ProjectOpsError("project_location_identity_changed", {"path": str(root)})
        if _relocation is not None and _relocation[1] != identity:
            raise ProjectOpsError("project_relocation_failed",
                                  {"detail": "所选目录是另一个项目，ID 不匹配；未更改最近项目。"})

        same_location = (self.opened and self.opened["config"]["project_id"] == identity
                         and self.opened["path"] == root and _relocation is None)
        if not same_location:
            others = [str(p) for p in self.store.locations_for_id(identity)
                      if os.path.normcase(str(p)) != os.path.normcase(str(root))]
            if others and confirmed_project_id != identity:
                raise ProjectOpsError("project_same_id_copies",
                                      {"path": str(root), "project_id": identity, "others": others})
            if self._location_hook is not None:
                self._location_hook(root, config)

        from voicepack_backend import audio_state_migration
        try:
            audio_state_migration.ensure(root)
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)}) from exc
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)}) from exc

        if _relocation is not None:
            try:
                config = self.store.relocated(_relocation[0], root, _relocation[1])
            except (OSError, ValueError, ProjectBusyError) as exc:
                raise ProjectOpsError("project_relocation_failed", {"detail": str(exc)})
            self.opened = {"path": root.resolve(), "config": config}
            return {"path": str(root), "config": config, "cover_path": _cover_path(root, config), "recent_recorded": True}

        if _patch:
            # The update tool owns its project list. Retain the checked session for the
            # normal production/training/packaging controllers without a recent entry.
            self.opened = {"path": root.resolve(), "config": config}
            return {"path": str(root), "config": config, "patch_project": True}
        try:
            self.store.record_opened(root, config=config)
        except (ProjectError, ProjectBusyError) as exc:
            # 打开本身成功；索引被别的写者占用 → 显式降级，不静默也不假装成功。
            self.opened = {"path": root.resolve(), "config": config}
            return {"path": str(root), "config": config, "cover_path": _cover_path(root, config), "recent_recorded": False,
                    "warning": "recent_index_busy", "detail": str(exc)}
        self.opened = {"path": root.resolve(), "config": config}
        return {"path": str(root), "config": config, "cover_path": _cover_path(root, config), "recent_recorded": True}

    def relocate(self, payload):
        """Bind an explicitly selected descriptor to one known project identity."""
        old = self._root_arg(payload, "old_path")
        expected = payload.get("expected_project_id")
        descriptor = payload.get("descriptor_path")
        if not isinstance(expected, str) or not expected.strip():
            raise ProjectOpsError("project_relocation_identity_missing", {})
        if not isinstance(descriptor, str) or not descriptor.strip():
            raise ProjectOpsError("bad_params", {"field": "descriptor_path"})
        try:
            root = project_root_from_descriptor(descriptor)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("project_relocation_failed", {"detail": str(exc)})
        return self.open(str(root), payload.get("confirmed_project_id", ""),
                         expected_workflow=payload.get("expected_workflow", ""),
                         _relocation=(old, expected))

    def production_speakers(self):
        """Navigation evidence only. TrainingOps independently checks the active weight pair."""
        from voicepack_backend import audio_state
        if not self.opened:
            return []
        root, config = self.opened["path"], self.opened["config"]
        if config.get("workflow") == "tools":
            return []
        owner = config["project_id"]
        speakers = {row["id"] for row in config["speakers"]}
        bookmark = project_record(root, "workspace_navigation.json")
        if bookmark.exists():
            saved = read_json(bookmark)
            if (isinstance(saved, dict) and saved.get("schema_version") == 1
                    and saved.get("project_id") == owner and saved.get("page") == "production"
                    and saved.get("speaker_id") in speakers):
                return [saved["speaker_id"]]
            return []
        # Projects made before bookmarks already have an authoritative track index.
        # Read its owner metadata only. No scanning, rendering or writing on open.
        tracks = project_record(root, "audio_tracks.json")
        database = audio_state.enabled(root)
        if not database and not tracks.is_file():
            return []
        try:
            if database:
                return audio_state.production_speakers(root, owner, (row["id"] for row in config["speakers"]))
            index = read_audio_track_index(tracks)
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)}) from exc
        if index.get("schema_version") != 1:
            raise ProjectOpsError("project_invalid", {"detail": "音轨登记版本无效：%s" % tracks})
        records = index.get("records")
        if not isinstance(records, dict):
            raise ProjectOpsError("project_invalid", {"detail": "音轨记录结构无效：%s" % tracks})
        last_used = {}
        for row in records.values():
            if (isinstance(row, dict) and row.get("project_id") == owner
                    and row.get("speaker_id") in speakers and row.get("kind") == "audio_track"
                    and row.get("ready_status") == "ready" and row.get("base_id")):
                speaker = row["speaker_id"]
                last_used[speaker] = max(last_used.get(speaker, ""), str(row.get("sealed_at") or ""))
        return sorted(last_used, key=last_used.get, reverse=True)

    # ---------------------------------------------- M5-A 项目生命周期（新建/删除/恢复）

    def _root_arg(self, payload, field="path", *, resolve=True):
        raw = payload.get(field)
        if not isinstance(raw, str) or not raw.strip():
            raise ProjectOpsError("bad_params", {"field": field})
        path = Path(raw.strip())
        try:
            return path.resolve() if resolve else path
        except OSError:
            return path

    @staticmethod
    def _lyrics_source_arg(source):
        if not isinstance(source, str) or not source.strip():
            raise ProjectOpsError("bad_params", {"field": "lyrics_source"})
        path = Path(source.strip())
        if not path.is_absolute():
            raise ProjectOpsError("bad_params", {"field": "lyrics_source"})
        return path

    def validate_draft_step(self, payload):
        """只读的向导步骤预检；不创建目录、复制原表或解析台词。

        与最终创建使用同一组 ProjectStore 校验函数。预检不保留“已验证”
        通行证，实际创建仍需重新核对当时的目录冲突及来源文件。
        """
        from voicepack_backend.project_store import validate_project_name, validate_xlsx

        step = payload.get("step")
        if step == "name":
            name, parent = payload.get("name"), payload.get("parent_dir")
            if not isinstance(name, str):
                raise ProjectOpsError("bad_params", {"field": "name"})
            if not isinstance(parent, str) or not parent.strip():
                raise ProjectOpsError("bad_params", {"field": "parent_dir"})
            parent = Path(parent.strip())
            if not parent.is_absolute():
                raise ProjectOpsError("bad_params", {"field": "parent_dir"})
            try:
                validate_project_name(name, parent)
            except (ProjectError, ValueError, OSError) as exc:
                raise ProjectOpsError("project_create_failed", {"detail": str(exc)})
        elif step == "lyrics":
            from voicepack_backend.land_lyrics import read_land_speaker_roster
            from xml.etree.ElementTree import ParseError
            from zipfile import BadZipFile
            if payload.get("workflow") != "gsv":
                raise ProjectOpsError("bad_params", {"field": "workflow"})
            if payload.get("category") != "land":
                raise ProjectOpsError("bad_params", {"field": "category"})
            mode, source = payload.get("lyrics_mode"), payload.get("lyrics_source")
            if mode == "file":
                path = self._lyrics_source_arg(source)
                try:
                    validate_xlsx(path)
                    return {"step": step, "valid": True, "speaker_roster": read_land_speaker_roster(path)}
                except (ValueError, OSError, BadZipFile, ParseError) as exc:
                    raise ProjectOpsError("project_create_failed", {"detail": str(exc)})
            elif mode == "later":
                if source not in (None, ""):
                    raise ProjectOpsError("bad_params", {"field": "lyrics_source"})
                return {"step": step, "valid": True, "speaker_roster": []}
            else:
                raise ProjectOpsError("bad_params", {"field": "lyrics_mode"})
        else:
            raise ProjectOpsError("bad_params", {"field": "step"})
        return {"step": step, "valid": True}

    @staticmethod
    def tts_options():
        from voicepack_backend.local_gsv import LocalGsvStore, version_source
        versions = []
        try:
            families = LocalGsvStore().snapshot()["families"]
            for family in ("legacy", "v5"):
                row = families[family]
                declared = (row.get("active") or {}).get("capabilities", {})
                for version in dict.fromkeys((*declared, *row.get("retained_versions", {}))):
                    source = version_source(row, version)
                    if version not in versions and Path(source["python"]).is_file() and any(
                            check.get("available") for check in source["capabilities"].get(version, {}).values()):
                        versions.append(version)
            versions.sort(key=lambda version: version != "v2ProPlus")
        except (OSError, ValueError):
            pass
        return {"engines": [{"id": "gpt_sovits", "name": "GPT-SoVITS"}] if versions else [],
                "versions": versions}

    def _wizard_speaker_imports(self, speakers):
        """Resolve the chosen source IDs again when the user confirms creation."""
        imports, sources = {}, {}
        for row in speakers:
            if not isinstance(row, dict) or "reuse" not in row:
                continue
            choice = row["reuse"]
            if not isinstance(choice, dict) or not isinstance(row.get("id"), str):
                raise ProjectError("所选说话人的导入信息无效，请重新选择。")
            model = choice.get("include_model", False)
            follow = choice.get("follow_model", False)
            card_id = choice.get("card_id", "")
            if type(model) is not bool or type(follow) is not bool or not isinstance(card_id, str) or (follow and not model):
                raise ProjectError("请重新确认要导入的模型和参考卡。")
            if not model and not card_id:
                continue
            source = {key: choice.get(key) for key in ("project_id", "path", "speaker_id")}
            if not all(isinstance(value, str) and value for value in source.values()):
                raise ProjectError("导入来源缺少项目或说话人标识，请刷新列表。")
            key = tuple(source.values())
            if key not in sources:
                sources[key] = self.resolve_speaker_source(source)
            detail = sources[key]
            name = row.get("name") or "当前说话人"
            selected = {"source": source}
            if model:
                if not detail.get("pair") or detail["version"] != row.get("model_training_version"):
                    reason = detail.get("model_error") or "所选版本与来源不符或没有可用组合"
                    raise ProjectError(f"{name}：{reason}。请刷新来源或选择不带入模型。")
                selected["pair"] = dict(detail["pair"])
                if follow:
                    selected["pair"]["follow_source"] = source
            if card_id:
                if not any(card["id"] == card_id for card in detail["cards"]):
                    raise ProjectError(f"{name}：所选参考卡已不可用，请重新选择或不带入参考卡。")
                selected["card_id"] = card_id
            imports[row["id"]] = selected
        return imports

    def create(self, payload):
        """新建项目：gsv 与 tools 两种工作流共用一条 op（`workflow` 区分）。"""
        from voicepack_backend.project_store import ProjectDraft

        category = str(payload.get("category") or "").strip()
        name = str(payload.get("name") or "").strip()
        parent = str(payload.get("parent_dir") or "").strip()
        language = str(payload.get("language") or "").strip()
        workflow = str(payload.get("workflow") or "gsv").strip()
        lyrics_mode = str(payload.get("lyrics_mode") or "").strip()
        speakers = payload.get("speakers")
        engine = payload.get("tts_engine")
        layout = payload.get("layout_version", 2)
        if workflow not in ("gsv", "tools"):
            raise ProjectOpsError("bad_params", {"field": "workflow"})
        if category not in ("air", "land"):
            raise ProjectOpsError("bad_params", {"field": "category"})
        # 工具项目由后端固定「音频」归属；只有 gsv 项目要用户填说话人。
        if (not isinstance(speakers, list) or (workflow != "tools" and not speakers)
                or any(not isinstance(item, (str, dict) if workflow == "gsv" else str) for item in speakers)):
            raise ProjectOpsError("bad_params", {"field": "speakers"})
        if engine is not None:
            if workflow != "gsv" or engine != "gpt_sovits":
                raise ProjectOpsError("bad_params", {"field": "tts_engine"})
            tts = self.tts_options()
            if not tts["engines"]:
                raise ProjectOpsError("local_gsv_required", {"detail": "所选本地 TTS 来源已不可用，请在向导中重新选择。"})
            if any(not isinstance(row, dict) or row.get("model_training_version") not in tts["versions"]
                   for row in speakers):
                raise ProjectOpsError("local_gsv_required", {"detail": "所选版本已不在当前 GPT-SoVITS 来源中。"})
        if lyrics_mode not in ("", "later", "file"):
            raise ProjectOpsError("bad_params", {"field": "lyrics_mode"})
        lyrics_source = None
        source = payload.get("lyrics_source")
        if lyrics_mode == "file":
            # 文件只属于 GSV 陆战向导。工具项目没有台词导入步骤，不能因
            # 多余字段读取或复制文件；空战继续使用既有随附台词流程。
            if workflow != "gsv" or category != "land":
                raise ProjectOpsError("bad_params", {"field": "lyrics_mode"})
            lyrics_source = self._lyrics_source_arg(source)
            # 存在性、扩展名、XLSX 内容和暂存复制仍由 ProjectStore 统一处理。
        elif source not in (None, ""):
            raise ProjectOpsError("bad_params", {"field": "lyrics_source"})
        if type(layout) is not int or layout not in (1, 2):
            raise ProjectOpsError("bad_params", {"field": "layout_version"})
        # 封面（可选）：服务侧归一化 + 真解码校验，失败就不建项目——
        # 参考实现也是「冒充件直接拒」，我们比它多一条：错误映射成稳定码给界面。
        cover_png = None
        cover = payload.get("cover")
        if cover not in (None, "", {}):
            if not isinstance(cover, dict) or not isinstance(cover.get("source_path"), str):
                raise ProjectOpsError("bad_params", {"field": "cover"})
            source_path = cover["source_path"].strip()
            if not source_path or not os.path.isabs(source_path) or not os.path.exists(source_path):
                raise ProjectOpsError("bad_params", {"field": "cover.source_path"})
            from voicepack_backend.cover_image import normalize_cover_png
            try:
                crop = cover.get("crop")
                cover_png = (normalize_cover_png(source_path) if crop is None
                             else normalize_cover_png(source_path, crop=crop))
            except ValueError as exc:
                raise ProjectOpsError("project_cover_invalid", {"detail": str(exc)})
        if not parent:
            from voicepack_backend.project_store import default_project_parent

            parent = str(default_project_parent(self.store.settings_store))
        try:
            imports = self._wizard_speaker_imports(speakers) if workflow == "gsv" else {}
            root = self.store.create_project(
                ProjectDraft(category=category, name=name, parent_dir=Path(parent),
                             language=language, speakers=list(speakers),
                             lyrics_mode=lyrics_mode or None, lyrics_source=lyrics_source,
                             workflow=workflow, tts_engine=engine,
                             default_speaker_id=payload.get("default_speaker_id") if (
                                 workflow == "gsv" and category == "land") else None,
                             cover_png=cover_png, speaker_imports=imports),
                layout_version=layout)
        except (ProjectError, ValueError, OSError) as exc:
            raise ProjectOpsError("project_create_failed", {"detail": str(exc)})
        # 新建即打开：已存在的同名目录、同 ID 副本等仍由 open 的权威校验裁决。
        result = self.open(str(root))
        if imports:
            owner = result["config"]["lyrics"].get("default_speaker_id") or result["config"]["speakers"][0]["id"]
            if imports.get(owner, {}).get("pair") and imports[owner].get("card_id"):
                result["reuse_ready_speaker_id"] = owner
        return result

    def bind_lyrics_events(self, sender):
        """Only this original-XLSX import uses the shared asynchronous job core."""
        self._lyrics_sender = sender

    def _lyrics_event(self, op, payload):
        context = self._lyrics_context or {}
        value = dict(payload, **context)
        if payload.get("phase") == "done":
            result = payload.get("result") or {}
            current = self.opened
            if (current and str(Path(current["path"]).resolve()) == context.get("project_path")
                    and (current.get("config") or {}).get("project_id") == context.get("project_id")):
                # The worker returns persisted metadata; never navigate/open again.
                current["config"] = result["config"]
                value["metadata_updated"] = True
        if self._lyrics_sender is not None:
            self._lyrics_sender(op, value)

    def start_lyrics_import(self, payload):
        """Import dialogue into the selected land speaker using the existing background job."""
        from voicepack_service.tools_job import JobRunner

        root = self._root_arg(payload)
        expected = str(payload.get("project_id") or "")
        current = self.opened
        if (not expected or not current or Path(current["path"]).resolve() != root
                or (current.get("config") or {}).get("project_id") != expected):
            raise ProjectOpsError("project_invalid", {"detail": "项目上下文已变化，请重新打开后再导入。"})
        config = current["config"]
        if config.get("category") != "land" or config.get("workflow") == "tools":
            raise ProjectOpsError("bad_params", {"field": "category"})
        speakers = [row["id"] for row in config["speakers"]]
        speaker_id = payload.get("speaker_id", speakers[0] if len(speakers) == 1 else None)
        language = payload.get("language", config["language"])
        if speaker_id not in speakers or language != config["language"]:
            raise ProjectOpsError("project_invalid", {"detail": "请确认本项目的导入说话人和制作语种。"})
        source = self._lyrics_source_arg(payload.get("source_path"))
        if self._lyrics_runner is None:
            self._lyrics_runner = JobRunner(self._lyrics_event, "project.lyrics.import")
        if self._lyrics_runner.running():
            raise ProjectOpsError("project_busy", {})
        self._lyrics_context = {"project_id": expected, "project_path": str(root)}
        store = self.store

        def work(progress, cancelled):
            from xml.etree.ElementTree import ParseError
            from zipfile import BadZipFile
            from voicepack_backend.annotations import _lock
            from voicepack_backend.land_lyrics import parse_land_import
            from voicepack_backend.land_voicepack import (
                adopt_land_texts, ensure_project_land_lyrics, resolve_land_item_speakers)
            from voicepack_backend.land_display_groups import production_groups
            from voicepack_backend.project_access import project_write_scope
            from voicepack_backend.project_paths import project_descriptor_path

            if cancelled():
                return {}
            try:
                with project_write_scope(root), _lock(project_descriptor_path(root, must_exist=True)):
                    config = store.load_project(root)
                    if (config.get("project_id") != expected or config.get("category") != "land"
                            or config.get("workflow") == "tools" or config.get("language") != language
                            or speaker_id not in [row["id"] for row in config["speakers"]]):
                        raise ProjectError("项目、说话人或语种已变化，请重新选择台词表。")

                    def apply_texts(workbook):
                        parsed = parse_land_import(workbook, groups=production_groups(config))
                        bindings = resolve_land_item_speakers(
                            parsed, config, default_speaker_id=(config.get("lyrics", {}).get("default_speaker_id")
                                                                or speaker_id))
                        current_store = ensure_project_land_lyrics(root, config)
                        updated = adopt_land_texts(root, parsed, current_store["revision"],
                                                   speaker_id=speaker_id, language=language,
                                                   item_speakers=bindings)
                        counts.update(updated["text_import_summary"]["import_counts"])
                        speaker_errors.extend(updated["text_import_summary"].get("speaker_errors", ()))

                    counts = {}
                    speaker_errors = []
                    progress(0, "importing")
                    if config["lyrics"]["status"] == "pending_import":
                        config = store.import_lyrics(root, source, apply_texts=apply_texts, speaker_id=speaker_id)
                    else:
                        apply_texts(source)
            except ProjectBusyError as exc:
                raise ProjectOpsError("project_busy", {"detail": str(exc)})
            except (ProjectError, ValueError, OSError, BadZipFile, ParseError) as exc:
                raise ProjectOpsError("project_lyrics_import_failed", {"detail": str(exc)}) from exc
            return {"path": str(root), "config": config, "speaker_id": speaker_id,
                    "language": language, "import_counts": counts, "speaker_errors": speaker_errors}

        return {**self._lyrics_runner.start("import", work), **self._lyrics_context}

    @property
    def removing(self):
        return self._removal_runner is not None

    def remove(self, payload, complete, *, guard=None):
        """在现有后台线程池回收项目，完成后在服务线程回原请求。"""
        from voicepack_backend.project_removal import recycle_project
        from voicepack_service.tools_job import JobRunner

        root = self._root_arg(payload, resolve=False)
        expected = str(payload.get("expected_project_id") or "")
        if not expected:
            raise ProjectOpsError("bad_params", {"field": "expected_project_id"})
        if self.removing:
            raise ProjectOpsError("project_busy", {"detail": "正在将选中的项目移到回收站。"})
        if guard is not None:
            guard(root)

        def work(_progress, _cancelled):
            try:
                return recycle_project(root, expected)
            except ProjectBusyError as exc:
                raise ProjectOpsError("project_busy", {"detail": str(exc)}) from exc
            except (OSError, ValueError) as exc:
                raise ProjectOpsError("project_remove_failed", {"detail": str(exc)}) from exc

        def settled(_event, state):
            phase = state["phase"]
            if phase not in ("done", "failed", "cancelled"):
                return
            self._removal_runner = None
            if phase == "done":
                result = state["result"]
                result["recent_removed"] = self._forget(Path(result["root"]))
                complete(result, None)
            else:
                params = state.get("params") or {"detail": state.get("detail", "")}
                code = state["error_code"] if state["error_code"] == "project_busy" else "project_remove_failed"
                complete(None, ProjectOpsError(code, params))

        self._removal_runner = JobRunner(settled, "project.remove")
        try:
            self._removal_runner.start("remove", work)
        except Exception:
            self._removal_runner = None
            raise

    def restore(self, payload):
        """只恢复「同一项目的未关闭删除记录」，不解除别的写入屏障。"""
        from voicepack_backend.project_access import ProjectBusyError
        from voicepack_backend.project_removal import ProjectRemovalError, restore_recycled_project

        root = self._root_arg(payload)
        expected = str(payload.get("expected_project_id") or "")
        if not expected:
            raise ProjectOpsError("bad_params", {"field": "expected_project_id"})
        try:
            result = restore_recycled_project(root, expected)
        except ProjectRemovalError as exc:
            raise ProjectOpsError("project_restore_failed", {"detail": str(exc)})
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)})
        except (OSError, ValueError) as exc:
            raise ProjectOpsError("project_restore_failed", {"detail": str(exc)})
        return result

    def rename_tool_project(self, payload):
        root = self._root_arg(payload)
        identity, name = payload.get("expected_project_id"), payload.get("name")
        if not isinstance(identity, str) or not identity or not isinstance(name, str):
            raise ProjectOpsError("bad_params", {"field": "expected_project_id/name"})
        try:
            config = self.store.rename_tool_project(root, identity, name)
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)}) from exc
        except (ProjectError, OSError, ValueError) as exc:
            raise ProjectOpsError("project_invalid", {"detail": str(exc)}) from exc
        if self.opened and self.opened["path"] == root and self.opened["config"]["project_id"] == identity:
            self.opened["config"] = config
        return {"path": str(root), "project_id": identity, "name": config["name"]}

    def set_cover(self, payload):
        """换已有项目的封面：与 project.create 同一条解码归一化，只是目标已存在。

        ``mode`` 只有两条：``replace``（必须给绝对 ``source_path``）与
        ``clear``（恢复默认封面 = 删掉项目内那张，描述符不再引用它）。
        项目可能正开着，所以写入走 `project_write_scope` 租约；迁移试开只读、
        删除未收尾等情况按既有稳定码回，不在这里另立一套。
        """
        from voicepack_backend.cover_image import normalize_cover_png
        from voicepack_backend.project_access import ProjectBusyError, project_write_scope
        from voicepack_backend.project_store import ProjectError

        root = self._root_arg(payload)
        mode = payload.get("mode")
        if mode not in ("replace", "clear"):
            raise ProjectOpsError("bad_params", {"field": "mode"})
        png = None
        if mode == "replace":
            source = payload.get("source_path")
            if not isinstance(source, str) or not source.strip():
                raise ProjectOpsError("bad_params", {"field": "source_path"})
            source_path = source.strip()
            if not os.path.isabs(source_path) or not os.path.exists(source_path):
                raise ProjectOpsError("bad_params", {"field": "cover.source_path"})
            try:
                png = normalize_cover_png(source_path)
            except ValueError as exc:
                raise ProjectOpsError("project_cover_invalid", {"detail": str(exc)})
        if not root.is_dir():
            raise ProjectOpsError("project_not_found", {"path": str(root)})
        try:
            with project_write_scope(root):
                config = self.store.set_cover(root, png)
        except ProjectBusyError as exc:
            raise ProjectOpsError("project_busy", {"detail": str(exc)})
        except (ProjectError, OSError, ValueError) as exc:
            raise ProjectOpsError("project_cover_failed", {"detail": str(exc)})
        if self.opened and os.path.normcase(str(self.opened["path"])) == os.path.normcase(str(root)):
            # 会话里那份 config 是打开时的快照；不换掉，本次会话后续读到的还是旧封面。
            self.opened["config"] = config
        return {"path": str(root), "cover_path": _cover_path(root, config),
                "cover_revision": _cover_revision(config)}

    def forget_recent(self, payload):
        """只从最近列表移除条目，不碰磁盘上的项目。"""
        root = self._root_arg(payload)
        return {"removed": self._forget(root), "path": str(root)}

    def _forget(self, root):
        try:
            removed = self.store.remove_recent(root)
        except (ProjectError, OSError, ValueError):
            removed = False
        if self.opened and os.path.normcase(str(self.opened["path"])) == os.path.normcase(str(root)):
            self.opened = None
        return removed
