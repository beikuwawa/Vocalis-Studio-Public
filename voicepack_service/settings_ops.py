"""M4 设置 op（docs/ipc_protocol.md §6）：settings.get / settings.save.profile / settings.save.general。

纪律：
- 设置权威存储是 AppSettingsStore；本层只做投影与显式保存，不新增第二套校验。
- 头像不过 IPC（协议 §2）：replace 时经 avatar_image 归一化，get 时把受管理 PNG
  写成内容寻址快照 user_data/cache/avatars/<sha>.png，信封只回路径+SHA。
- 错误映射唯一入口 _map_error：AppSettingsError 子类按类型映射（协议 §6.1），
  不按文案嗅探；OSError 不在本层捕获，交给 dispatcher 的 internal_error。
"""

import hashlib
import os
import sys
import tempfile
import threading
from pathlib import Path

from voicepack_backend.app_settings import (
    LINK_KEYS,
    AppSettingsBusy,
    AppSettingsConflict,
    AppSettingsError,
    AppSettingsFieldError,
    AppSettingsStore,
)
from voicepack_backend.avatar_image import normalize_avatar_png
from voicepack_backend.training_presets import PRESET_VERSIONS, preset_parameter_definitions, training_preset
from voicepack_service.diagnostic import diagnostic
from voicepack_service.project_ops import ProjectOpsError

_PROFILE_KEYS = ("name", "bio", "links")
_GENERAL_KEYS = ("project_parent", "fmod_executable", "fmod_project")


class SettingsOps:
    """服务内设置面；AppSettingsStore 在实例里只建一次（CAS 基线随之稳定）。"""

    def __init__(self, data_dir=None, legacy_directory=None):
        if data_dir is None:
            from voicepack_backend.application_paths import get_app_paths

            data_dir = get_app_paths().data_dir
        self.store = AppSettingsStore(data_dir, legacy_directory=legacy_directory)

    # ------------------------------------------------------------------ 投影

    def get(self):
        try:
            return self._project(*self.store.load_profile_snapshot())
        except AppSettingsError as exc:
            raise self._map_error("settings.get", exc)

    def _project(self, document, image, warning):
        # 保存使用同一写租约下的已提交快照，避免二次获取读锁失败后误报保存失败。
        # 不在快照返回后按路径重开头像：提交后旧图会被立即删除（竞态），
        # 必须用租约内读出的字节。
        profile = document["profile"]
        general = document["general"]
        warnings = [warning] if warning else []
        avatar = None
        if image is not None:
            avatar, snapshot_warning = self._snapshot_avatar(image)
            if snapshot_warning:
                warnings.append(snapshot_warning)
        out = {
            "settings_directory": str(self.store.directory),
            "schema_version": document["schema_version"],
            "revision": document["revision"],
            "profile": {
                "name": profile["name"],
                "bio": profile["bio"],
                "avatar": avatar,
                "links": {key: profile["links"].get(key, "") for key in LINK_KEYS},
            },
            "general": {
                "project_parent": general["project_parent"],
                "project_parent_effective": str(
                    self.store.default_project_parent({"general": general})),
                "fmod_executable": general["fmod_executable"],
                "fmod_project": general["fmod_project"],
            },
            "ui_language": document["ui_language"],
            "training_presets": {version: training_preset(version, document) for version in PRESET_VERSIONS},
            "training_weight_policy": document.get("training_weight_policy"),
            "preset_versions": list(PRESET_VERSIONS),
            "preset_definitions": {version: preset_parameter_definitions(version) for version in PRESET_VERSIONS},
        }
        if warnings:
            out["warning"] = "；".join(warnings)
        return out

    def _snapshot_avatar(self, image):
        """把受管理 PNG 写成内容寻址快照；返回 ({path,sha256}|None, warning)。

        缓存只增不删（内容寻址天然去重）；这是登记过的已知债务，B1 不清理。
        快照写失败降级为 avatar=null + 诊断 warning，不让整个 settings.get 失败。
        """
        digest = hashlib.sha256(image).hexdigest()
        folder = self.store.directory / "cache" / "avatars"
        target = folder / (digest + ".png")
        if target.is_file():
            return {"path": str(target), "sha256": digest}, ""
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self._atomic_write(target, image)
        except OSError as exc:
            return None, "头像快照缓存不可写，本次响应不含头像：%s" % exc
        return {"path": str(target), "sha256": digest}, ""

    @staticmethod
    def _atomic_write(target, data):
        """与 app_settings._write_avatar 同款的原子写字节，不引入存储层新依赖。"""
        temporary = None
        try:
            with tempfile.NamedTemporaryFile(mode="wb", dir=str(target.parent),
                                             prefix=".avatar-", suffix=".tmp",
                                             delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(data)
                handle.flush()
                os.fsync(handle.fileno())
            os.replace(str(temporary), str(target))
            temporary = None
        finally:
            if temporary is not None:
                try:
                    temporary.unlink(missing_ok=True)
                except OSError:
                    pass

    # ------------------------------------------------------------------ 保存

    def save_profile(self, payload):
        expected_revision = payload.get("expected_revision")
        if type(expected_revision) is not int or expected_revision < 0:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        profile = payload.get("profile")
        if not isinstance(profile, dict) or set(profile) - set(_PROFILE_KEYS):
            raise ProjectOpsError("bad_params", {"field": "profile"})
        links = profile.get("links", {})
        if not isinstance(links, dict) or set(links) - set(LINK_KEYS):
            raise ProjectOpsError("bad_params", {"field": "profile"})

        avatar = payload.get("avatar")
        if avatar is None:
            avatar = {"mode": "keep"}
        avatar_png = self._normalize_avatar_payload(avatar)

        cleaned = {"name": profile.get("name", ""), "bio": profile.get("bio", ""),
                   "links": links}
        try:
            return self._project(*self.store.save(cleaned, avatar_png, expected_revision=expected_revision,
                                                  with_snapshot=True))
        except AppSettingsError as exc:
            raise self._map_error("settings.save.profile", exc)

    @staticmethod
    def _normalize_avatar_payload(avatar):
        if not isinstance(avatar, dict) or "mode" not in avatar:
            raise ProjectOpsError("bad_params", {"field": "avatar"})
        mode = avatar.get("mode")
        if mode == "keep":
            return None
        if mode == "clear":
            return b""
        if mode == "replace":
            source_path = avatar.get("source_path")
            if (not isinstance(source_path, str) or not source_path
                    or not os.path.isabs(source_path) or not os.path.exists(source_path)):
                raise ProjectOpsError("bad_params", {"field": "avatar.source_path"})
            try:
                return normalize_avatar_png(source_path)
            except ValueError as exc:
                raise ProjectOpsError("settings_invalid",
                                      {"fields": ["avatar"], "detail": str(exc)})
        raise ProjectOpsError("bad_params", {"field": "avatar"})

    def save_general(self, payload, *, changed_fields=None):
        expected_revision = payload.get("expected_revision")
        if type(expected_revision) is not int or expected_revision < 0:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        general = payload.get("general")
        if general is None:
            general = {}
        if not isinstance(general, dict) or set(general) - set(_GENERAL_KEYS):
            raise ProjectOpsError("bad_params", {"field": "general"})
        ui_language = payload.get("ui_language")
        try:
            return self._project(*self.store.save_general(general, expected_revision=expected_revision,
                                                          ui_language=ui_language, with_snapshot=True,
                                                          changed_fields=changed_fields))
        except AppSettingsError as exc:
            raise self._map_error("settings.save.general", exc)

    def save_training_presets(self, payload):
        expected = payload.get("expected_revision")
        if type(expected) is not int or expected < 0:
            raise ProjectOpsError("bad_params", {"field": "expected_revision"})
        presets = payload.get("training_presets")
        if not isinstance(presets, dict):
            raise ProjectOpsError("bad_params", {"field": "training_presets"})
        try:
            options = ({"weight_policy": payload["training_weight_policy"]}
                       if "training_weight_policy" in payload else {})
            return self._project(*self.store.save_training_presets(
                presets, expected_revision=expected, with_snapshot=True, **options))
        except AppSettingsError as exc:
            raise self._map_error("settings.save.training_presets", exc)

    def regeneration_preferences(self):
        try:
            return self.store.regeneration_preferences()
        except AppSettingsError as exc:
            raise self._map_error("settings.regeneration.get", exc)

    def acknowledge_regeneration_warning(self):
        try:
            return self.store.acknowledge_regeneration_warning()
        except AppSettingsError as exc:
            raise self._map_error("settings.regeneration.acknowledge", exc)

    def production_random_preferences(self):
        try:
            return self.store.production_random_preferences()
        except AppSettingsError as exc:
            raise self._map_error("settings.production_random.get", exc)

    def save_production_random(self, payload):
        if set(payload) != {"keep_random"}:
            raise ProjectOpsError("bad_params", {"field": "keep_random"})
        try:
            return self.store.save_production_random(payload["keep_random"])
        except AppSettingsError as exc:
            raise self._map_error("settings.production_random.save", exc)

    # ------------------------------------------------------------------ 映射

    @staticmethod
    def _log_failure(op, exc):
        # 只记阶段与系统错误码，不把可能包含配置值或完整路径的异常文本写入日志。
        cause = exc
        while cause.__cause__ is not None and not isinstance(cause, OSError):
            cause = cause.__cause__
        winerror = getattr(cause, "winerror", None)
        errno = getattr(cause, "errno", None)
        if exc.stage == "LockFileEx":
            winerror, errno = winerror or errno, None
        if isinstance(exc, AppSettingsBusy):
            reason = "contention"
        elif winerror == 5 or (winerror is None and isinstance(cause, PermissionError)):
            reason = "permission_denied"
        elif isinstance(cause, OSError):
            reason = "system_error"
        else:
            reason = type(exc).__name__
        diagnostic.settings_failure(op, exc.stage, reason, winerror, errno)
        if sys.stderr is None:
            return
        try:
            print(f"[service] {op} failed pid={os.getpid()} tid={threading.get_native_id()} "
                  f"stage={exc.stage} reason={reason} winerror={winerror if isinstance(winerror, int) else '-'} "
                  f"errno={errno if isinstance(errno, int) else '-'}",
                  file=sys.stderr, flush=True)
        except (OSError, ValueError):
            pass  # A closed log pipe must not change the IPC error code.

    def _map_error(self, op, exc):
        """AppSettingsError → rep 失败码的唯一入口；按类型映射，不按文案嗅探。"""
        self._log_failure(op, exc)
        if isinstance(exc, AppSettingsBusy):
            return ProjectOpsError("settings_busy", {})
        if isinstance(exc, AppSettingsConflict):
            try:
                current = self.store.load()["revision"]
            except (AppSettingsError, OSError):
                current = 0
            return ProjectOpsError("settings_conflict",
                                   {"current_revision": current})
        if isinstance(exc, AppSettingsFieldError):
            return ProjectOpsError("settings_invalid",
                                   {"fields": sorted(exc.fields), "detail": str(exc)})
        return ProjectOpsError("settings_invalid", {"fields": [], "detail": str(exc)})
