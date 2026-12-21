"""No-model policy adapter for the existing per-slot audio controller.

There is no worker, synthesis queue or DSP implementation in this module.
"""
from __future__ import annotations
from voicepack_backend.ui_i18n import tr, localize_message

import copy
import uuid
import wave
from pathlib import Path

from PySide6.QtWidgets import QFileDialog

from voicepack_ui.land_controller import LandWorkspaceController
from voicepack_ui.audio_processing_coordinator import air_audio_item
from voicepack_backend.air_voicepack import (ensure_air_language, load_air_store,
    update_air_text, get_air_lyrics_path, write_air_lyrics, read_air_mapping,
    adopt_air_mapping)
from voicepack_backend.land_voicepack import ensure_land_store, load_land_store
from voicepack_backend.export_settings import export_directory
from voicepack_backend.project_access import project_write_scope
from voicepack_backend.project_paths import processing_path
from voicepack_backend.storage import file_hash, object_hash


class _ToolInputs:
    """Only language/protected-path inputs used by the shared file controller."""
    def __init__(self, controller):
        self.controller = controller

    def settings(self):
        return {"text_lang": {"zh": "all_zh", "jp": "all_ja", "en": "en"}.get(
            self.controller.language, self.controller.language)}


class ToolsWorkspaceController(LandWorkspaceController):
    def __init__(self, view, manager, *, exporter=None):
        self.language = "zh"
        self.native_store = {}
        super().__init__(view, manager, exporter=exporter)
        view.settings_panel = _ToolInputs(self)
        view.language_changed.connect(self.change_language)
        view.air_distribution_requested.connect(self.distribute_air)

    @property
    def air(self):
        return self.config.get("category") == "air"

    def set_context(self, project, config, project_id, speaker_id, preferred_version=""):
        if config.get("workflow") != "tools":
            raise ValueError(tr('该入口只打开工具项目；普通GSV项目请从制作项目打开。'))
        self.language = config.get("language", "zh")
        super().set_context(project, config, project_id, speaker_id, preferred_version)

    def generate(self, identity):
        if self._closing:
            return
        # Defense in depth: no hidden/shortcut action can enter model submission.
        self.view.set_error(tr('工具工作台不生成语音；请向当前触发拖入一条音频。'))

    def _schedule(self, name, function, callback=None, *, writing=False, on_error=None):
        if name == "载入台词":
            # Keep the shared loader and expose its retry beside the failure,
            # rather than retaining a permanent single-item More menu.
            show_error = getattr(self.view, "set_load_error", self.view.set_error)
            on_error = lambda error: show_error(tr('触发加载失败，可重试：{value_1}', value_1=localize_message(error)))
        return super()._schedule(name, function, callback, writing=writing, on_error=on_error)

    def apply_processing_settings(self, identity=""):
        """Explicit new source revision, never feed a processed preview to DSP."""
        if self._closing:
            return
        identity = identity or self.view._active_slot
        item = self._item(identity)
        row = self._row(identity) or {}
        if (row.get('current_audio') or {}).get('metadata', {}).get('completed_export'):
            self.view.set_error(tr('已有目录成品已确认，不重新执行声音处理；请使用裁剪与导出。'))
            return
        if not item or item.get("source_kind") != "external":
            self.view.set_error(tr('仅可重新处理当前外部导入来源；复制或静音槽位保持已确认声音。'))
            return
        source = Path(item.get("audio_path") or item.get("path") or "")
        if not source.is_file():
            self.view.set_error(tr('原导入副本不可用，请重新选择原音频；未对处理后的音轨累计加工。'))
            return
        if not self._confirm(tr('应用当前处理设置'), tr('将从未处理的导入副本建立新版本并处理一次，重新开始剪辑。旧音轨与历史保留；导出和重开不会重复处理。继续？')):
            return
        if not self.flush_pending():
            return
        try:
            settings = self._settings(frozen=True)
        except (OSError, ValueError) as exc:
            self.view.set_error(str(exc))
            return
        project, speaker, language, air = self.project, self.speaker_id, self.language, self.air
        row, revision = copy.deepcopy(self._row(identity)), self.store.get("revision")
        metadata = {"text": row["text"], "postprocess_settings": settings,
                    "reprocess_source_sha256": item["sha256"],
                    "target_language": self.view.settings_panel.settings()["text_lang"]}
        def register(cancelled):
            if air:
                from voicepack_backend.air_voicepack import register_air_external_source
                return register_air_external_source(project, identity, source, speaker,
                    language=language, expected_text_revision=row["text_revision"],
                    expected_audio_id=row["current_audio"]["audio_id"], metadata=metadata, cancelled=cancelled)
            from voicepack_backend.land_voicepack import register_land_source
            return register_land_source(project, identity, source, "external", speaker,
                revision, metadata=metadata, cancelled=cancelled)
        self._schedule("应用处理设置", register,
            lambda store: self._registered(store, [identity], settings), writing=True)
        self._refresh_busy()

    def reload_table(self):
        if self._closing:
            return
        if not self.air:
            return super().reload_table()
        if self._closed or not self.project or any(job["name"] == "载入台词" and job["scope"] == self._scope()
                                                 for job in self._jobs.values()):
            return
        project, identity, language = self.project, self.project_id, self.language
        self.view.task_status.setText(tr('正在读取触发映射…'))
        self._schedule("载入台词", lambda _: ensure_air_language(project, language, identity),
            self._set_store, on_error=lambda error: self.view.set_error(tr('台词加载失败，可重试：{value_1}', value_1=localize_message(error))))

    def _set_store(self, store):
        first_load = not self.store
        if not self.air:
            result = super()._set_store(store)
            if first_load:
                self.view.task_status.setText(tr('槽位已载入；选择触发并逐条拖入音频。台词可留空。'))
            return result
        if store.get("project_id") != self.project_id:
            raise ValueError(tr('触发记录不属于当前项目'))
        language = store.get("languages", {}).get(self.language)
        if not language:
            raise ValueError(tr('当前语言尚未初始化；未显示其他语言内容'))
        self.native_store = copy.deepcopy(store)
        shown = {"project_id": self.project_id, "revision": store.get("revision", 0),
            "items": {}, "order": list(language["order"]), "families": [],
            "groups": [{"group_id": "air:triggers", "section": "air", "label": tr('空战触发')}]}
        for identity in shown["order"]:
            row = copy.deepcopy(language["items"][identity])
            row.update(item_id=identity, section="air", group_id="air:triggers",
                family_id="", stem=identity)
            if self._audio_identity(self._item(identity)) != self._audio_identity(self._audio_item(row)):
                self._wave_jobs.pop(identity, None)
                self._wave_signatures.pop(identity, None)
                self._play_intent.pop(identity, None)
            shown["items"][identity] = row
        self.store = shown
        self.view.set_store(shown)
        self._queue_visible_tracks()
        self._refresh_busy()
        if first_load:
            self.view.task_status.setText(tr('触发已载入；选择一项并拖入音频。台词可留空。'))

    def _audio_item(self, row):
        if self.air:
            if not row.get("current_audio"):
                return {}
            item = air_audio_item(row, self.language)
            if item.get("source_kind") in ("external", "silence"):
                # Editable dialogue is a note here, not a synthesis input.
                # Keep the originally registered source identity for validation.
                item["text"] = row["current_audio"].get("text", "")
                item["display_text"] = row.get("text", "")
            return item
        return super()._audio_item(row)

    def _row(self, identity):
        row = super()._row(identity)
        if row and row.get("status") == "stale" and (row.get("current_audio") or {}).get("source_kind") in ("external", "copy", "silence"):
            # Earlier tool snapshots used synthesis's text-stale flag. Notes do
            # not change externally supplied audio; retain its frozen identity.
            return dict(row, status="completed")
        return row

    def _manual_scope(self):
        return "air" if self.air else "land"

    def _export_routes(self, project, settings, rows):
        if self.air:
            destination = export_directory(project, self.config, settings, language=self.language, air=True)
            return {row["item_id"]: destination for row in rows}
        return super()._export_routes(project, settings, rows)

    def edit_text(self, identity, text):
        if self._closing and not self._callback_depth:
            return
        if not self.air:
            return super().edit_text(identity, text)
        if identity not in self.store.get("items", {}):
            return
        project, language = self.project, self.language
        row = self._row(identity)
        previous = self._text_chain.get(identity, (row["text_revision"], row["text"]))
        self._text_chain[identity] = (previous[0] + (text != previous[1]), str(text))
        def write(_):
            from voicepack_backend.annotations import _lock
            from voicepack_backend.project_paths import project_record
            from voicepack_backend.air_voicepack import STORE_NAME
            with project_write_scope(project), _lock(project_record(project, STORE_NAME)):
                current = load_air_store(project)["languages"][language]["items"][identity]
                if (current["text_revision"], current["text"]) != previous:
                    raise ValueError(tr('正文已被另一窗口修改；未覆盖较新记录'))
                return update_air_text(project, identity, str(text), language)
        def done(store):
            self._failed_texts.pop(identity, None)
            self._set_store(store)
        self._schedule("保存台词:" + identity, write, done, writing=True,
            on_error=lambda error: self._failed_texts.update({identity: str(text)}))

    def retry_texts(self):
        if self._closing:
            return
        if not self.air:
            return super().retry_texts()
        if not self._failed_texts:
            self.view.set_error(tr('暂无未保存的台词。'))
            return
        project, language, pending = self.project, self.language, copy.deepcopy(self._failed_texts)
        def reviewed(current):
            if not self._confirm(tr('重试保存台词'), tr('将采用本窗口保留的草稿；其他窗口较新正文需逐项核对，音频历史保留。继续？')):
                return
            for identity, text in pending.items():
                row = current["languages"][language]["items"][identity]
                self._text_chain[identity] = (row["text_revision"], row["text"])
                self.edit_text(identity, text)
        self._schedule("读取台词冲突", lambda _: load_air_store(project), reviewed)

    def change_language(self, language):
        if self._closing:
            return
        if not self.air or language == self.language:
            return
        if not self.flush_pending():
            return
        self.view.stop_playback()
        self._generation += 1
        self._reset_completed_sources()
        self.language = language
        self.store = {}
        self._wave_jobs.clear()
        self._wave_signatures.clear()
        self._play_intent.clear()
        self._text_chain.clear()
        self.view.set_store({})
        self.reload_table()

    def distribute_air(self):
        if self._closing:
            return
        if not self.air or self.language != "zh":
            self.view.set_error(tr('现有成品分配规则仅核准中文制作语言；未猜测其他语言分配。'))
            return
        if not self.flush_pending():
            return
        self._distribution_job("audit_air_distribution")

    def _distribution_job(self, operation, signature=None):
        arguments = {"operation": operation, "project_path": self.project, "language": "zh"}
        if signature:
            arguments["expected_input_signature"] = signature
        identifier = self.exporter.start(arguments)
        self._export_jobs[identifier] = {"scope": self._scope(), "operation": operation}
        self._refresh_busy()
        self.view.task_status.setText(tr('正在核对已有65项正式成品…') if not signature else tr('正在复制已核验成品，all保留…'))

    def _export_finished(self, identifier, result, error):
        job = self._export_jobs.get(identifier)
        if not job or job.get("operation") not in ("audit_air_distribution", "distribute_air_exports"):
            return super()._export_finished(identifier, result, error)
        self._export_jobs.pop(identifier, None)
        self._refresh_busy()
        if job["scope"] != self._scope() or self._closed:
            return
        if error or (result or {}).get("issues") or (result or {}).get("cancelled"):
            issues = (result or {}).get("issues", [])
            self.view.set_error(error or (tr('分配已取消，原目录保留。') if (result or {}).get("cancelled") else
                tr('65项当前正式成品尚不完整，未复制：{value_1}', value_1='；'.join((str(row.get('filename', '')) + ' ' + str(row.get('reason', '')) for row in issues[:3])))))
            return
        if job["operation"] == "audit_air_distribution":
            if not (result or {}).get("ok"):
                self.view.set_error(tr('当前正式成品核对未通过；未执行分配。'))
                return
            if self._confirm(tr('分配已有成品'), tr('复制已核验的中文all成品到betty／rita／xiao906，all完整保留；已有目标按原规则备份。继续？')):
                self._distribution_job("distribute_air_exports", result["input_signature"])
        else:
            self.view.task_status.setText(tr('正式成品分配完成；all和原有备份保留。'))

    def import_audio(self, identity, path):
        if self._closing:
            return
        if not self.air:
            return super().import_audio(identity, path)
        if not self.flush_pending() or not self._row(identity):
            return
        if not path:
            path, _ = QFileDialog.getOpenFileName(self.view, tr('选择一条音频'), "", "PCM WAV (*.wav)")
        if not path:
            return
        row = copy.deepcopy(self._row(identity))
        if row.get("current_audio") and not self._confirm(tr('替换当前音轨'), tr('采用新来源后处理一次；旧音轨保留历史。继续？')):
            return
        try:
            settings = self._settings(frozen=True)
        except (OSError, ValueError) as exc:
            self.view.set_error(str(exc))
            return
        project, speaker, language = self.project, self.speaker_id, self.language
        metadata = {"text": row["text"], "postprocess_settings": settings}
        observed = self._observed_completion(identity)
        if observed:
            metadata['completion_observed'] = observed
        def register(cancelled):
            from voicepack_backend.air_voicepack import register_air_external_source
            return register_air_external_source(project, identity, path, speaker,
                language=language, expected_text_revision=row["text_revision"],
                expected_audio_id=(row.get("current_audio") or {}).get("audio_id", ""),
                metadata=metadata, cancelled=cancelled)
        self._schedule("导入音频", register, lambda store: self._registered(store, [identity], settings), writing=True)
        self._refresh_busy()

    def insert_silence(self, identity):
        if self._closing:
            return
        if not self.air:
            return super().insert_silence(identity)
        if not self.flush_pending() or not self._row(identity):
            return
        if not self._confirm(tr('插入静音'), tr('明确插入0.1秒静音；不填入正文、不执行响度统一。继续？')):
            return
        row, project, speaker, language = copy.deepcopy(self._row(identity)), self.project, self.speaker_id, self.language
        settings = self._settings(frozen=True)
        def create(cancelled):
            from voicepack_backend.air_voicepack import register_air_external_source
            with project_write_scope(project):
                directory = processing_path(project, "cache") / "tool_silence"
                directory.mkdir(parents=True, exist_ok=True)
                path = directory / (uuid.uuid4().hex + ".wav")
                with wave.open(str(path), "wb") as audio:
                    audio.setparams((1, 2, 48000, 0, "NONE", "not compressed"))
                    audio.writeframes(b"\0\0" * 4800)
                return register_air_external_source(project, identity, path, speaker,
                    language=language, expected_text_revision=row["text_revision"],
                    expected_audio_id=(row.get("current_audio") or {}).get("audio_id", ""),
                    source_kind="silence", cancelled=cancelled)
        self._schedule("插入静音", create, lambda store: self._registered(store, [identity], settings), writing=True)

    def save_table(self, *, choose=False):
        if self._closing:
            return
        if not self.air:
            return super().save_table(choose=choose)
        if not self.flush_pending():
            return
        project, language = self.project, self.language
        path = get_air_lyrics_path(project, language, self.config["name"])
        if choose:
            value, _ = QFileDialog.getSaveFileName(self.view, tr('保存台词表'), str(path), "Excel (*.xlsx)")
            if not value:
                return
            path = Path(value)
        def inspect(_):
            return file_hash(path) if path.exists() else None
        def checked(expected):
            if expected and not self._confirm(tr('替换台词表'), tr('同名文件已存在，替换并保留备份？')):
                return
            self._schedule("保存台词表", lambda _: write_air_lyrics(project, language, path,
                self.config["name"], replace=bool(expected), expected_target_sha=expected),
                lambda result: self.view.task_status.setText(tr('台词表已保存 · {value_1}', value_1=result['path'])), writing=True)
        self._schedule("核对保存位置", inspect, checked)

    def open_table(self):
        if self._closing:
            return
        if not self.air:
            return super().open_table()
        if not self.flush_pending():
            return
        path, _ = QFileDialog.getOpenFileName(self.view, tr('打开台词表'), "", "Excel (*.xlsx)")
        if not path:
            return
        project, language, identity = self.project, self.language, self.project_id
        def inspect(_):
            mapping = read_air_mapping(path, language=language)
            return mapping, object_hash(load_air_store(project)["languages"][language])
        def reviewed(result):
            mapping, expected = result
            if mapping.get("structural_errors"):
                self.view.set_error(tr('台词表结构错误：{value_1}', value_1=str(mapping['structural_errors'][:4])))
                return
            if not self._confirm(tr('采用表中正文'), tr('按稳定触发键采用本语言正文；保留音频和历史。继续？')):
                return
            self._schedule("采用台词表", lambda _: adopt_air_mapping(project, mapping, language,
                expected_language_sha=expected, expected_project_id=identity), self._set_store, writing=True)
        self._schedule("读取台词表", inspect, reviewed)
