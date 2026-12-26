"""Air UI flow checks; fixture WAVs test editing, never model quality."""
from __future__ import annotations

import array
import copy
import os
import sys
import tempfile
import time
import unittest
import wave
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QPoint, QPointF, Qt
from PySide6.QtGui import QAction, QShortcut, QWheelEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QMessageBox, QPushButton, QWidget

from voicepack_backend.air_voicepack import (apply_air_task_result, freeze_air_items, import_air_mapping,
    load_air_store, read_air_mapping, get_air_lyrics_path, write_air_lyrics)
from voicepack_backend.storage import file_hash, write_json
from voicepack_backend.audio_export import item_export_key
from voicepack_backend.tool_paths import override_tool_paths
from voicepack_ui.air_workspace import AirVoicepackWorkspace, AudioPageRouter
from voicepack_ui.audio_workspace import AudioWorkspace
from voicepack_ui.controls import ScrollSafeComboBox
from voicepack_ui.gsv_task_manager import TaskManager
from voicepack_ui.gsv_task_contract import TaskKind, TaskRequest, TaskStatus
from voicepack_ui.project_store import ProjectDraft, ProjectStore
from voicepack_ui.project_workspace import ProjectWorkspaceWindow
from voicepack_ui.training_drafts import TrainingDraftStore


class SilentPlayer(QWidget):
    def __init__(self, parent=None, **kwargs):
        super().__init__(parent)
        self.audio_path = None
        self.closed = False
        self.replays = 0

    def set_audio(self, path, *, expected_sha256="", private_copy=False):
        self._private_copy = private_copy
        self.audio_path = Path(path) if path else None
        self._expected_sha256 = expected_sha256

    def set_time_precision_ms(self, enabled):
        self._time_precision_ms = bool(enabled)

    def replay(self):
        self.replays += 1

    def stop(self):
        pass

    def shutdown(self):
        self.closed = True


class AirWorkspaceTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        from tests.device_fixtures import install_fake_device_inventory
        install_fake_device_inventory(self)
        self.xlsx = Path(os.environ.get("VOCALIS_TEST_AIR_XLSX") or
                         Path(__file__).with_name("fixtures") / "air-65.xlsx")
        if not self.xlsx.is_file():
            self.skipTest("请用 VOCALIS_TEST_AIR_XLSX 提供 65 项测试工作簿")
        temporary = tempfile.TemporaryDirectory(prefix="air ui 中文 space ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.slot_errors = []
        exception_hook = patch.object(sys, "excepthook", side_effect=lambda kind, value, traceback: self.slot_errors.append(str(value)))
        exception_hook.start()
        self.addCleanup(exception_hook.stop)
        self.addCleanup(self.check_slots)
        tools = override_tool_paths(self.root / "应用 中文")
        tools.__enter__()
        self.addCleanup(tools.__exit__, None, None, None)
        self.projects = ProjectStore(self.root / "recent.json")
        self.project = self.projects.create_project(ProjectDraft(category="air", name="空战界面验收",
            parent_dir=self.root / "projects", language="zh", speakers=["甲", "乙"]), layout_version=1)
        self.config = self.projects.load_project(self.project)
        drafts = TrainingDraftStore(self.project, self.config)
        self.document = drafts.load()
        drafts.save(self.document)
        self.project_id = self.document["project_id"]
        self.speakers = [row["id"] for row in self.config["speakers"]]
        for target, replacement in (("voicepack_ui.gsv_task_manager.TaskManager._pump", None),
                                    ("voicepack_ui.air_workspace.AudioPlayer", SilentPlayer),
                                    ("voicepack_ui.audio_workspace.AudioPlayer", SilentPlayer)):
            item = patch(target, new=replacement) if replacement is not None else patch(target)
            item.start()
            self.addCleanup(item.stop)
        self.manager = TaskManager(catalog_dir=self.root / "catalog")
        for method in ('ensure_prepared', 'load_track', 'attach_manager'):
            stub = patch('voicepack_ui.audio_processing_coordinator.AudioExportCoordinator.' + method)
            stub.start()
            self.addCleanup(stub.stop)
        self.widgets = []
        self.windows = []
        self.addCleanup(self.finish)

    def wait(self, predicate, timeout=5000):
        deadline = time.monotonic() + timeout / 1000
        while not predicate() and time.monotonic() < deadline:
            self.app.processEvents()
            # Python QRunnable file writers need the GIL. qWait holds it while
            # entering a nested Qt loop, so use an actual releasing sleep and
            # keep the same deadline/event pumping as the production callback.
            time.sleep(.01)
        self.assertTrue(predicate(), "异步操作未完成")

    def check_slots(self):
        self.assertEqual(self.slot_errors, [], "Qt槽异常不能因unittest正常退出而视为通过")

    def finish(self):
        for window in self.windows:
            window.close()
        for widget in self.widgets:
            widget.shutdown()
            widget.io_pool.waitForDone(5000) if isinstance(widget, AirVoicepackWorkspace) else None
            widget.close()
            if isinstance(widget, AirVoicepackWorkspace):
                # shutdown cancels these reads, but they run outside io_pool.
                # Release the project's files before TemporaryDirectory cleanup.
                binding = widget.completion_binding
                self.wait(lambda: not binding._jobs and not binding.monitor._jobs)
        self.manager.shutdown()
        self.app.processEvents()

    def workspace(self, size=(960, 640)):
        ui = AirVoicepackWorkspace(manager=self.manager)
        self.widgets.append(ui)
        ui.set_context(self.project, self.config, self.project_id, self.speakers[0], "v5turbo")
        ui.resize(*size)
        ui.show()
        self.wait(lambda: bool(ui.store))
        return ui

    def imported(self, ui):
        # Chinese now shares the reviewed first-open initialization.  The fixture
        # needs those rows, not a second explicit import/merge confirmation.
        # Tests of duplicate imports and conflicts still invoke import_lyrics
        # themselves and exercise the real confirmation path.
        self.wait(lambda: not ui._language_initializations)
        if ui._active_language == 'zh':
            expected = read_air_mapping(self.xlsx, language='zh')['rows']
            fields = ('trigger_id', 'filename', 'text')
            if ([tuple(row.get(field) for field in fields) for row in ui._rows()] ==
                    [tuple(row.get(field) for field in fields) for row in expected]):
                return ui
        ui.import_lyrics(self.xlsx)
        self.wait(lambda: ui.model.rowCount() == 65 and ui._writes == 0)
        return ui

    def audio_fixture(self, ui, trigger="vws_ahead"):
        snapshot = freeze_air_items(ui.store, [trigger])
        speaker, task = self.speakers[0], "fixture1"
        path = self.project / "speakers" / speaker / "audio/generated" / task / "fixture.wav"
        path.parent.mkdir(parents=True)
        with wave.open(str(path), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(48000)
            samples = array.array("h", [2000 if i % 40 < 20 else -2000 for i in range(4800)])
            wav.writeframes(samples.tobytes())
        request = {"project_id": self.project_id, "project_path": str(self.project), "speaker_id": speaker,
                   "task_id": task, "gsv_version": "v5turbo", "parameters": {"air_voicepack": {"items": snapshot}}}
        result = {key: request[key] for key in ("project_id", "speaker_id", "task_id", "gsv_version")}
        result["items"] = [{"item_id": trigger, "status": "succeeded", "audio_path": str(path), "sha256": file_hash(path)}]
        adopted = apply_air_task_result(self.project, request, result)
        # Geometry fixtures explicitly supply a confirmed PCM base. This tests
        # timeline editing only, never loudness treatment or model quality.
        current = adopted['languages']['zh']['items'][trigger]
        item = ui._audio_item(current)
        from tests.audio_track_fixtures import track_record_fixture
        from voicepack_backend.audio_tracks import _write_index, get_track
        base = self.project / 'speakers' / speaker / 'audio/tracks/geometry-track/base.wav'
        base.parent.mkdir(parents=True, exist_ok=True)
        base.write_bytes(path.read_bytes())
        ready = track_record_fixture(item, base, file_hash(base), track_id='geometry-track',
            preparation_id='geometry-' + item['audio_id'])
        ready.update(project_id=self.project_id, project_path=str(self.project),
            settings=ui.export_settings_panel.values())
        key = item_export_key(item)
        _write_index(self.project, dict(schema_version=1, revision=1,
            records={key: ready}, bases={'geometry-track': copy.deepcopy(ready)}),
            changed={'records': [key], 'bases': ['geometry-track']})
        self.assertEqual(get_track(self.project, item)['base_id'], ready['base_id'])
        state = self.project / 'speakers' / speaker / 'tasks' / task / 'state.json'
        write_json(state, dict(task_id=task, request=request, result_data=result))
        ui._prepared_record = lambda entry: get_track(self.project, entry)
        ui._playback_modes[key] = 'prepared'
        ui._set_store(adopted)
        self.wait(lambda: trigger in ui.model.waves)
        return path

    def test_real_excel_async_import_count_and_exact_choices(self):
        ui = self.workspace()
        before = file_hash(self.xlsx)
        ui.import_lyrics(self.xlsx)
        self.assertTrue(ui._jobs, "读取与解析必须使用后台工作任务")
        self.wait(lambda: ui.model.rowCount() == 65 and ui._writes == 0)
        self.assertIn("文本可生成 65", ui.summary.text())
        self.assertIn("文本待确认 0", ui.summary.text())
        rows = {row["row"]: row for row in ui._rows()}
        self.assertEqual([rows[n]["text"] for n in (54, 55, 56)], ["最大过载", "近地警告", "三点方向"])
        self.assertEqual(rows[49]["text"], "低")
        self.assertEqual(rows[65]["filename"], "radar_lock.wav")
        self.assertTrue((self.project / "air_voicepack/mapping/air_mapping.json").is_file())
        self.assertEqual(before, file_hash(self.xlsx))

    def test_only_row_generation_remains_and_export_selection_is_kept(self):
        ui = self.imported(self.workspace())
        for name in ('batch_button', 'generate_batch', 'generate_selected'):
            self.assertFalse(hasattr(ui, name), name)
        forbidden = ('批量生成', '一键生成', '一键制作', '生成勾选', '重新生成勾选')
        labels = [button.text() for button in ui.findChildren(QPushButton)]
        labels += [action.text() for action in ui.findChildren(QAction)]
        self.assertFalse(any(word in label for word in forbidden for label in labels))
        self.assertFalse(ui.findChildren(QShortcut), '不能留下多条合成快捷入口')
        exports = [action.text() for action in ui.export_button.menu().actions()]
        self.assertIn('导出选中项…', exports)
        self.assertIn('导出全部已完成项…', exports)
        ui.model.checked.update(('vws_ahead', 'radar_lock'))
        request = TaskRequest(TaskKind.INFERENCE, self.project_id, self.project,
            self.speakers[0], 'v5turbo', {}, {})
        with patch.object(ui.settings_panel, 'gate_reason', return_value=''), \
                patch.object(ui.settings_panel, 'request_for_items', return_value=request), \
                patch.object(ui.manager, 'submit', return_value='single_new') as submit:
            ui._gate()
            ui.row_action('vws_ahead', 'generate')
        submit.assert_called_once()
        frozen = submit.call_args.args[0]
        self.assertEqual([item['item_id'] for item in frozen.parameters['items']], ['vws_ahead'])
        self.assertEqual(frozen.parameters['air_voicepack']['items'], frozen.parameters['items'])
        self.assertEqual(frozen.postprocess_settings, ui.export_settings_panel.snapshot())
        self.assertEqual(ui.model.checked, {'vws_ahead', 'radar_lock'}, '勾选项仍用于导出')

    def test_single_generation_rejects_collection_and_regenerate_keeps_old_audio(self):
        ui = self.imported(self.workspace())
        self.audio_fixture(ui)
        old = copy.deepcopy(ui._rows()[0]['current_audio'])
        request = TaskRequest(TaskKind.INFERENCE, self.project_id, self.project,
            self.speakers[0], 'v5turbo', {}, {})
        with patch.object(ui.settings_panel, 'gate_reason', return_value=''), \
                patch.object(ui.settings_panel, 'request_for_items', return_value=request), \
                patch.object(ui.manager, 'submit', return_value='single_regen') as submit, \
                patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            ui.generate_one(['vws_ahead', 'radar_lock'], overwrite=True)
            submit.assert_not_called()
            self.assertIn('逐条', ui.summary.text())
            ui._gate()
            ui.row_action('vws_ahead', 'generate')
        submit.assert_called_once()
        frozen = submit.call_args.args[0].parameters['items']
        self.assertEqual(len(frozen), 1)
        self.assertEqual(frozen[0]['prior_audio_id'], old['audio_id'])
        self.assertEqual(ui._rows()[0]['current_audio'], old)

    def test_historical_multi_retry_is_disabled_and_cannot_bypass_signal(self):
        ui = self.imported(self.workspace())
        items = freeze_air_items(ui.store, ids=['vws_ahead', 'radar_lock'])
        request = TaskRequest(TaskKind.INFERENCE, self.project_id, self.project,
            self.speakers[0], 'v5turbo', {}, {'items': items, 'air_voicepack': {'items': items}})
        record = SimpleNamespace(request=request, status=TaskStatus.FAILED, task_id='history_multi',
            result_data={}, progress=None, error='', message='', stage='')
        ui._task_id = record.task_id
        with patch.object(ui.manager, 'get', return_value=record), \
                patch.object(ui.manager, 'retry_failed_inference') as retry:
            ui._refresh_task()
            self.assertFalse(ui.retry.isEnabled())
            ui.retry_failed()
            retry.assert_not_called()
            self.assertIn('逐条', ui.summary.text())
            record.request = TaskRequest(TaskKind.INFERENCE, self.project_id, self.project,
                self.speakers[0], 'v5turbo', {}, {'items': items[:1]})
            ui._refresh_task()
            self.assertTrue(ui.retry.isEnabled())
            retry.return_value = 'single_retry'
            ui.retry_failed()
            retry.assert_called_once_with('history_multi')

    def test_text_edit_reopen_and_reimport_keeps_scroll_and_user_edits(self):
        ui = self.imported(self.workspace())
        bar = ui.table.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(min(1300, bar.maximum()))
        position = bar.value()
        row = next(i for i, item in enumerate(ui.model.rows) if item["row"] == 54)
        self.assertTrue(ui.model.setData(ui.model.index(row, 1), "编辑后的最大过载", Qt.ItemDataRole.EditRole))
        self.wait(lambda: ui._writes == 0 and ui.model.rows[row]["text"] == "编辑后的最大过载")
        self.assertEqual(bar.value(), position)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.StandardButton.Yes), \
                patch.object(QMessageBox, "exec", return_value=QMessageBox.StandardButton.Ok):
            ui.import_lyrics(self.xlsx)
            self.wait(lambda: not ui._jobs and ui._writes == 0)
        self.assertEqual(bar.value(), position)
        again = self.workspace()
        self.wait(lambda: again.model.rowCount() == 65)
        current = next(r for r in again._rows() if r["row"] == 54)
        self.assertEqual(current["text"], "编辑后的最大过载")
        self.assertEqual(current["candidate_source"]["text"], "最大过载")

    def test_lyrics_save_toolbar_and_language_target_preserves_reference_language(self):
        ui = self.imported(self.workspace())
        self.assertEqual(ui.import_button.text(), '保存台词表')
        menus = [action.text() for action in ui.more_button.menu().actions()]
        self.assertIn('打开台词表…', menus)
        self.assertIn('台词表另存为…', menus)
        self.assertTrue(ui.language.model().item(ui.language.findData('en')).isEnabled())
        original = read_air_mapping(self.xlsx, language='jp')
        store, _ = import_air_mapping(self.project, original, language='jp')
        ui._set_store(store)
        ui.settings_panel.prompt_language.setCurrentIndex(ui.settings_panel.prompt_language.findData('all_zh'))
        ui.language.setCurrentIndex(ui.language.findData('jp'))
        self.assertEqual(ui._active_language, 'jp')
        self.assertEqual(len(ui._rows()), 65)
        self.assertEqual(ui.settings_panel.text_language.currentData(), 'all_ja')
        self.assertEqual(ui.settings_panel.prompt_language.currentData(), 'all_zh')
        self.assertEqual(ui._rows()[0]['text'], '12時方向')

    def test_chinese_only_project_first_japanese_switch_initializes_without_generation(self):
        ui = self.imported(self.workspace())
        before = copy.deepcopy(load_air_store(self.project)['languages']['zh'])
        self.assertEqual(load_air_store(self.project)['languages']['jp']['items'], {})
        with patch.object(ui.manager, 'submit') as submit, \
                patch.object(ui.exporter, 'start') as process:
            ui.language.setCurrentIndex(ui.language.findData('jp'))
            self.assertIn('正在加载', ui.summary.text())
            self.assertNotIn('共 0 项', ui.summary.text())
            self.wait(lambda: ui.model.rowCount() == 65 and not ui._language_initializations)
            submit.assert_not_called()
            process.assert_not_called()
        jp = load_air_store(self.project)['languages']['jp']
        self.assertEqual(jp['items']['vws_ahead']['text'], '12時方向')
        self.assertEqual(jp['items']['vws_critical_engine_vibration']['text'], 'エンジン振動異常')
        self.assertEqual(jp['items']['vws_missile_launch']['text'], 'ミサイル発射')
        self.assertEqual(jp['items']['missile_launch']['text'], 'ミサイル接近！')
        self.assertEqual(jp['items']['radar_lock']['text'], '敵機ロックオン')
        self.assertEqual(jp['items']['vws_low_consumables']['text'], '低高度警報')
        self.assertEqual(load_air_store(self.project)['languages']['zh'], before)
        self.assertIn('共 65 项', ui.summary.text())
        ui.search.setText('不存在的搜索文本')
        self.assertEqual(ui.model.rowCount(), 0)
        self.assertIn('共 65 项', ui.summary.text())
        self.assertIn('当前显示 0 项', ui.summary.text())

    def test_new_japanese_project_uses_the_same_initialization_entry(self):
        ui = AirVoicepackWorkspace(manager=self.manager)
        self.widgets.append(ui)
        with patch.object(ui.manager, 'submit') as submit:
            ui.set_context(self.project, dict(self.config, language='jp'), self.project_id,
                self.speakers[0], 'v5turbo')
            ui.show()
            self.wait(lambda: ui.model.rowCount() == 65 and not ui._language_initializations)
            submit.assert_not_called()
        self.assertEqual(ui._active_language, 'jp')
        self.assertEqual(ui.settings_panel.text_language.currentData(), 'all_ja')
        self.assertEqual(load_air_store(self.project)['languages']['zh']['items'], {})

    def test_initialized_japanese_edits_and_intentionally_empty_text_survive_reopen(self):
        ui = self.imported(self.workspace())
        ui.language.setCurrentIndex(ui.language.findData('jp'))
        self.wait(lambda: ui.model.rowCount() == 65 and not ui._jobs)
        ui.edit_text('vws_ahead', '編集を保持')
        ui.edit_text('vws_low', '')
        self.wait(lambda: not ui._writes)
        legacy = load_air_store(self.project)
        legacy['languages']['jp'].pop('initialization', None)
        write_json(self.project / 'air_voicepack.json', legacy)
        ui._set_store(legacy)
        before = file_hash(self.project / 'air_voicepack.json')
        with patch('voicepack_ui.air_workspace.ensure_air_language') as initialize:
            ui.language.setCurrentIndex(ui.language.findData('zh'))
            ui.language.setCurrentIndex(ui.language.findData('jp'))
            self.assertEqual(ui._rows()[0]['text'], '編集を保持')
            self.assertEqual(next(row for row in ui._rows() if row['trigger_id'] == 'vws_low')['text'], '')
            again = self.workspace()
            again.language.setCurrentIndex(again.language.findData('jp'))
            self.wait(lambda: again.model.rowCount() == 65 and not again._jobs)
            initialize.assert_not_called()
        self.assertEqual(file_hash(self.project / 'air_voicepack.json'), before)

    def test_japanese_initialization_failure_requires_one_explicit_retry(self):
        from voicepack_backend.air_voicepack import ensure_air_language
        ui = self.imported(self.workspace())
        before = file_hash(self.project / 'air_voicepack.json')
        with patch('voicepack_ui.air_workspace.ensure_air_language', side_effect=OSError('模板不存在或写入失败')) as initialize:
            ui.language.setCurrentIndex(ui.language.findData('jp'))
            self.wait(lambda: not ui._jobs)
            self.assertIn('日语台词加载失败', ui.summary.text())
            self.assertFalse(ui.retry_language_button.isHidden())
            self.assertEqual(file_hash(self.project / 'air_voicepack.json'), before)
            for _ in range(3):
                ui._filter()
                ui._set_store(load_air_store(self.project))
                ui._ensure_active_language()
            self.assertEqual(initialize.call_count, 1)
            ui.retry_language_button.click()
            self.assertFalse(ui.retry_language_button.isEnabled())
            ui.retry_language_button.click()
            self.wait(lambda: not ui._jobs)
            self.assertEqual(initialize.call_count, 2, '一次点击只重试一次；失败不循环')
        with patch('voicepack_ui.air_workspace.ensure_air_language', wraps=ensure_air_language) as initialize:
            ui.retry_language_button.click()
            self.wait(lambda: ui.model.rowCount() == 65 and not ui._jobs)
            self.assertEqual(initialize.call_count, 1)
        self.assertTrue(ui.retry_language_button.isHidden())

    def test_partial_japanese_partition_is_diagnosed_and_never_replaced(self):
        ui = self.imported(self.workspace())
        store, _ = import_air_mapping(self.project, read_air_mapping(self.xlsx, language='jp'), language='jp')
        del store['languages']['jp']['items']['radar_lock']
        write_json(self.project / 'air_voicepack.json', store)
        before = file_hash(self.project / 'air_voicepack.json')
        ui._set_store(store)
        with patch('voicepack_ui.air_workspace.ensure_air_language') as initialize:
            ui.language.setCurrentIndex(ui.language.findData('jp'))
            self.assertEqual(ui.model.rowCount(), 64)
            self.assertIn('需要检查', ui.summary.text())
            self.assertIn('radar_lock', ui.summary.text())
            ui.search.setText('不存在')
            self.assertIn('需要检查', ui.summary.text())
            initialize.assert_not_called()
        ui.retry_language_button.click()
        self.wait(lambda: not ui._jobs)
        self.assertIn('加载失败', ui.summary.text())
        self.assertEqual(file_hash(self.project / 'air_voicepack.json'), before)

    def test_switch_during_japanese_initialization_keeps_current_language_and_merges_waiters(self):
        import threading
        from voicepack_backend.air_voicepack import ensure_air_language
        ui = self.imported(self.workspace())
        before = copy.deepcopy(ui.store['languages']['zh'])
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def delayed(*args, **kwargs):
            entered.set()
            release.wait(5)
            return ensure_air_language(*args, **kwargs)
        with patch('voicepack_ui.air_workspace.ensure_air_language', side_effect=delayed) as initialize:
            ui.language.setCurrentIndex(ui.language.findData('jp'))
            self.assertTrue(entered.wait(2))
            ui._filter()
            ui._ensure_active_language()
            self.assertEqual(initialize.call_count, 1)
            ui.language.setCurrentIndex(ui.language.findData('zh'))
            self.assertEqual(ui._active_language, 'zh')
            release.set()
            self.wait(lambda: not ui._jobs)
            self.assertEqual(ui._rows(), [before['items'][key] for key in before['order']])
            self.assertEqual(ui.model.rowCount(), 65)
            self.assertIn('中文 zh', ui.summary.text())
        ui.language.setCurrentIndex(ui.language.findData('jp'))
        self.wait(lambda: ui.model.rowCount() == 65 and not ui._jobs)
        self.assertEqual(ui._rows()[0]['text'], '12時方向')

    def test_project_change_during_initialization_cannot_adopt_the_old_store(self):
        import threading
        from voicepack_backend.air_voicepack import ensure_air_language
        ui = self.imported(self.workspace())
        original = self.project
        other = self.projects.create_project(ProjectDraft(category='air', name='切换后的空战 中文',
            parent_dir=self.root / 'projects', language='zh', speakers=['另一个说话人']), layout_version=1)
        config = self.projects.load_project(other)
        drafts = TrainingDraftStore(other, config)
        document = drafts.load()
        drafts.save(document)
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def delayed(*args, **kwargs):
            entered.set()
            release.wait(5)
            return ensure_air_language(*args, **kwargs)
        with patch('voicepack_ui.air_workspace.ensure_air_language', side_effect=delayed):
            ui.language.setCurrentIndex(ui.language.findData('jp'))
            self.assertTrue(entered.wait(2))
            ui.set_context(other, config, document['project_id'], config['speakers'][0]['id'], 'v5turbo')
            release.set()
            self.wait(lambda: not ui._jobs)
        self.assertEqual(ui.project, other.resolve())
        self.assertEqual(ui.store['project_id'], document['project_id'])
        self.assertEqual(ui._active_language, 'zh')
        self.assertEqual(ui.model.rowCount(), 0)
        self.assertIn('中文台词尚未加载', ui.summary.text())
        self.assertEqual(len(load_air_store(original)['languages']['jp']['items']), 65)
        self.assertEqual(load_air_store(other)['languages']['jp']['items'], {})

    def test_close_during_initialization_finishes_the_original_safe_write_without_ui_adoption(self):
        import threading
        from PySide6.QtCore import QTimer
        from voicepack_backend.air_voicepack import ensure_air_language
        ui = self.imported(self.workspace())
        entered, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)
        def delayed(*args, **kwargs):
            entered.set()
            release.wait(5)
            return ensure_air_language(*args, **kwargs)
        with patch('voicepack_ui.air_workspace.ensure_air_language', side_effect=delayed):
            ui.language.setCurrentIndex(ui.language.findData('jp'))
            self.assertTrue(entered.wait(2))
            QTimer.singleShot(20, release.set)
            self.assertTrue(ui.shutdown())
        self.assertTrue(ui._closed)
        self.assertEqual(ui.model.rowCount(), 0, '关闭后的迟到结果不能操作已停用页面')
        self.assertEqual(len(load_air_store(self.project)['languages']['jp']['items']), 65)
        self.assertEqual(ui._language_initializations, {})

    def test_save_lyrics_commits_the_live_editor_and_roundtrips_latest_text(self):
        ui = self.imported(self.workspace())
        index = ui.model.index(0, 1)
        ui.table.setCurrentIndex(index)
        ui.table.edit(index)
        self.app.processEvents()
        editor = ui.delegate._active_editor
        self.assertIsNotNone(editor)
        editor.setText('尚未离开单元格的最新文字')
        self.assertNotEqual(load_air_store(self.project)['languages']['zh']['items']['vws_ahead']['text'], editor.text())
        ui.save_lyrics()
        self.wait(lambda: not ui._writes and not ui._lyrics_saving)
        path = get_air_lyrics_path(self.project, 'zh', self.config['name'])
        self.assertTrue(path.is_file())
        mapping = read_air_mapping(path)
        self.assertEqual(mapping['rows'][0]['text'], '尚未离开单元格的最新文字')
        self.assertEqual(mapping['rows'][0]['trigger_id'], 'vws_ahead')
        self.assertEqual(mapping['rows'][0]['filename'], 'vws_ahead.wav')
        self.assertFalse(ui._text_pending)

    def test_failed_text_write_preserves_input_and_explicit_save_retries_once(self):
        ui = self.imported(self.workspace())
        wanted = '磁盘失败后仍保留的文本'
        with patch('voicepack_ui.air_workspace.update_air_text', side_effect=OSError('模拟写入失败')) as update:
            ui.model.setData(ui.model.index(0, 1), wanted, Qt.ItemDataRole.EditRole)
            self.wait(lambda: not ui._writes)
            self.assertEqual(ui.model.rows[0]['text'], wanted)
            self.assertTrue(ui._text_errors)
            self.assertFalse(ui._flush_text_writes())
            ui.save_lyrics()
            self.assertEqual(update.call_count, 2, '一次明确保存只重试一次文本写入')
            self.assertFalse(get_air_lyrics_path(self.project, 'zh', self.config['name']).is_file())
        ui.save_lyrics()
        self.wait(lambda: not ui._writes and not ui._lyrics_saving)
        self.assertEqual(read_air_mapping(get_air_lyrics_path(self.project, 'zh', self.config['name']))['rows'][0]['text'], wanted)
        self.assertFalse(ui._text_errors)

    def test_lyrics_file_failure_preserves_draft_and_existing_file(self):
        ui = self.imported(self.workspace())
        target = self.root / '台词 中文 space.xlsx'
        target.write_bytes(b'existing')
        before = file_hash(target)
        ui.edit_text('vws_ahead', '文件保存失败不丢文本')
        self.wait(lambda: not ui._writes)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes), \
                patch('voicepack_ui.air_workspace.write_air_lyrics', side_effect=OSError('模拟文件保存失败')):
            ui.save_lyrics(destination=target)
            self.wait(lambda: not ui._writes and not ui._lyrics_saving)
        self.assertEqual(file_hash(target), before)
        self.assertEqual(ui._rows()[0]['text'], '文件保存失败不丢文本')
        self.assertIn('失败', ui.summary.text())

    def test_standard_japanese_table_opens_its_language_and_keeps_chinese_edits(self):
        ui = self.imported(self.workspace())
        ui.edit_text('vws_ahead', '中文项目独立编辑')
        self.wait(lambda: not ui._writes)
        store, _ = import_air_mapping(self.project, read_air_mapping(self.xlsx, language='jp'), language='jp')
        ui._set_store(store)
        target = self.root / '可复用 日本語 space.xlsx'
        saved = write_air_lyrics(self.project, 'jp', target, self.config['name'])
        ui._set_store(saved['store'])
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
            ui.import_lyrics(target)
            self.wait(lambda: not ui._jobs and not ui._writes)
        self.assertEqual(ui._active_language, 'jp')
        self.assertEqual(len(ui._rows()), 65)
        ui.edit_text('vws_ahead', '日語だけ編集')
        self.wait(lambda: not ui._writes)
        ui.language.setCurrentIndex(ui.language.findData('zh'))
        self.assertEqual(ui._rows()[0]['text'], '中文项目独立编辑')
        ui.language.setCurrentIndex(ui.language.findData('jp'))
        self.assertEqual(ui._rows()[0]['text'], '日語だけ編集')
        self.assertEqual(file_hash(target), saved['sha256'], '打开和编辑不写导入文件')

    def test_language_switch_keeps_scroll_and_checked_selection_and_rejects_late_wave(self):
        import threading
        ui = self.imported(self.workspace())
        store, _ = import_air_mapping(self.project, read_air_mapping(self.xlsx, language='jp'), language='jp')
        ui._set_store(store)
        bar = ui.table.verticalScrollBar()
        bar.setValue(min(750, bar.maximum()))
        position = bar.value()
        ui.model.checked.add('radar_lock')
        entered, release = threading.Event(), threading.Event()
        callbacks = []
        def read():
            entered.set()
            release.wait(5)
            return 'old zh wave'
        ui._job(read, callbacks.append, wave=True)
        self.assertTrue(entered.wait(2))
        ui.language.setCurrentIndex(ui.language.findData('jp'))
        self.assertEqual(ui.model.checked, set())
        release.set()
        self.wait(lambda: not ui._jobs)
        self.assertEqual(callbacks, [], '旧语种波形回调不能更新新语种页面')
        ui.language.setCurrentIndex(ui.language.findData('zh'))
        self.assertEqual(ui.model.checked, {'radar_lock'})
        self.assertEqual(bar.value(), position)

    def test_japanese_single_request_freezes_target_and_separate_reference(self):
        ui = self.imported(self.workspace())
        store, _ = import_air_mapping(self.project, read_air_mapping(self.xlsx, language='jp'), language='jp')
        ui._set_store(store)
        ui.language.setCurrentIndex(ui.language.findData('jp'))
        request = TaskRequest(TaskKind.INFERENCE, self.project_id, self.project,
            self.speakers[0], 'v5turbo', {}, {'prompt_lang': 'all_zh', 'prompt_text': '中文参考原文'})
        with patch.object(ui.settings_panel, 'gate_reason', return_value=''), \
                patch.object(ui.settings_panel, 'request_for_items', return_value=request), \
                patch.object(ui.manager, 'submit', return_value='jp_single') as submit:
            ui.generate_one('vws_ahead')
        submit.assert_called_once()
        frozen = submit.call_args.args[0]
        self.assertEqual(frozen.parameters['text_lang'], 'all_ja')
        self.assertEqual(frozen.parameters['prompt_lang'], 'all_zh')
        self.assertEqual(frozen.parameters['air_voicepack']['language'], 'jp')
        self.assertEqual(frozen.parameters['items'][0]['text'], '12時方向')
        self.assertEqual(frozen.parameters['items'][0]['language'], 'jp')

    def test_manual_remedies_only_offer_current_language(self):
        ui = self.imported(self.workspace())
        entries = [{'failure_id': '中文', 'item': {'language': 'zh'}},
                   {'failure_id': '日文', 'item': {'language': 'jp'}}]
        with patch('voicepack_ui.manual_export_support.open_manual_remedies') as open_remedy:
            ui.open_manual_export(entries)
        self.assertEqual(open_remedy.call_args.kwargs['failures'], entries[:1])

    def test_router_save_barrier_includes_editor_and_refuses_failed_pending_text(self):
        ui = self.imported(self.workspace())
        ui.table.edit(ui.model.index(0, 1))
        self.app.processEvents()
        ui.delegate._active_editor.setText('切换页面前尚未提交的文字')
        self.assertTrue(AudioPageRouter._save_page(ui))
        self.assertEqual(load_air_store(self.project)['languages']['zh']['items']['vws_ahead']['text'],
                         '切换页面前尚未提交的文字')
        with patch('voicepack_ui.air_workspace.update_air_text', side_effect=OSError('模拟保存失败')):
            ui.edit_text('vws_ahead', '失败待保存文字')
            self.wait(lambda: not ui._writes)
        self.assertFalse(AudioPageRouter._save_page(ui))
        self.assertEqual(ui._text_pending[('zh', 'vws_ahead')], '失败待保存文字')
        ui.retry_text_writes()
        self.wait(lambda: not ui._writes)

    def test_clean_settings_pending_device_probe_do_not_block_lyrics_or_close(self):
        from voicepack_ui.audio_workspace import V5AudioDraftStore
        draft = V5AudioDraftStore(self.project, self.project_id, self.speakers[0])
        settings, revision = draft.load('all_zh')
        settings['profiles']['v5turbo'].update(ref_audio_path=str(self.root / 'reference.wav'),
            prompt_text='仅保存台词，不生成音频', prompt_lang='all_zh', text_lang='all_zh')
        draft.save(settings, revision)
        import_air_mapping(self.project, read_air_mapping(self.xlsx, language='jp'), language='jp')
        # Match a real asynchronous CUDA inventory still pending. This fixture
        # never imports Torch, probes hardware or starts a synthesis process.
        with patch.object(self.device_coordinator, 'request', side_effect=lambda version, manager=None, force=False:
                self.device_coordinator.key_for(version)), patch.object(QMessageBox, 'warning') as warning:
            ui = self.imported(self.workspace())
            controls = ui.settings_panel.parameters_editor.device_controls
            self.assertEqual(controls.selection()['mode'], 'cuda')
            self.assertIsNone(controls.selection()['device_id'])
            self.assertEqual(controls.inventory, {})
            self.assertFalse(ui.settings_panel.dirty)
            ui.table.edit(ui.model.index(0, 1))
            self.app.processEvents()
            ui.delegate._active_editor.setText('设备未就绪仍能提交台词')
            self.assertTrue(AudioPageRouter._save_page(ui))
            ui.language.setCurrentIndex(ui.language.findData('jp'))
            self.assertEqual(ui._active_language, 'jp')
            ui.language.setCurrentIndex(ui.language.findData('zh'))
            self.assertEqual(ui._rows()[0]['text'], '设备未就绪仍能提交台词')
            ui.save_lyrics()
            self.wait(lambda: not ui._writes and not ui._lyrics_saving)
            self.assertTrue(get_air_lyrics_path(self.project, 'zh', self.config['name']).is_file(), ui.summary.text())
            self.assertTrue(ui.shutdown())
            warning.assert_not_called()
        self.assertEqual(draft.load()[1], revision + 1, '文本-only操作不改V5合成草稿修订')

    def test_dirty_synthesis_settings_still_require_a_valid_device_on_save(self):
        from voicepack_ui.audio_workspace import V5AudioDraftStore
        from tests.device_fixtures import FakeInventoryCoordinator
        draft = V5AudioDraftStore(self.project, self.project_id, self.speakers[0])
        settings, revision = draft.load('all_zh')
        settings['profiles']['v5turbo'].update(ref_audio_path=str(self.root / 'reference.wav'),
            prompt_text='原参考文本', prompt_lang='all_zh', text_lang='all_zh')
        draft.save(settings, revision)
        with patch.object(self.device_coordinator, 'request', side_effect=lambda version, manager=None, force=False:
                self.device_coordinator.key_for(version)), patch.object(QMessageBox, 'warning') as warning:
            ui = self.imported(self.workspace())
            ui.settings_panel.prompt_edit.setPlainText('明确修改合成参考文本')
            self.assertTrue(ui.settings_panel.dirty)
            self.assertFalse(ui.save_current())
            self.assertIn('请选择已检测的真实CUDA显卡', warning.call_args.args[2])
            self.assertEqual(draft.load()[1], revision + 1)
            self.assertTrue(ui.settings_panel.dirty, '失败不能丢失未保存的合成设置')
            # Complete the synthetic report only to verify the original safety
            # gate can recover and to release this isolated test page cleanly.
            FakeInventoryCoordinator.request(self.device_coordinator, 'v5turbo', self.manager)
            self.assertTrue(ui.save_current())
            self.assertEqual(draft.load()[0]['profiles']['v5turbo']['prompt_text'], '明确修改合成参考文本')

    def test_model_and_speaker_switch_never_clear_trigger_audio(self):
        ui = self.imported(self.workspace())
        path = self.audio_fixture(ui)
        original = copy.deepcopy(ui._rows()[0]["current_audio"])
        panel = ui.settings_panel
        panel.version_combo.setCurrentIndex(panel.version_combo.findData("v5dev"))
        self.assertEqual(ui._rows()[0]["current_audio"], original)
        ui.set_context(self.project, self.config, self.project_id, self.speakers[1], "v5turbo")
        self.wait(lambda: not ui._jobs)
        self.assertEqual(ui._rows()[0]["current_audio"]["audio_path"], str(path))
        self.assertEqual(ui._rows()[0]["current_audio"]["speaker_id"], self.speakers[0])

    def test_project_switch_clears_old_playback_before_settings_emit_and_empty_row_bind(self):
        ui = self.imported(self.workspace())
        self.audio_fixture(ui)
        trigger = 'vws_ahead'
        old_row = next(row for row in ui._rows() if row['trigger_id'] == trigger)
        ui._playback_trigger = trigger
        ui._expanded = ui.delegate.expanded = trigger
        ui._bind_playback(old_row)
        self.assertIsNotNone(ui.player.audio_path)
        self.assertIn(trigger, ui.model.waves)

        other = self.projects.create_project(ProjectDraft(category='air', name='新项目 未生成',
            parent_dir=self.root / 'projects', language='zh', speakers=['新说话人']), layout_version=1)
        config = self.projects.load_project(other)
        drafts = TrainingDraftStore(other, config)
        document = drafts.load()
        drafts.save(document)
        import_air_mapping(other, read_air_mapping(self.xlsx))
        new_store = load_air_store(other)

        with patch.object(ui, '_job', return_value='delayed-store'), \
                patch.object(ui.exporter, 'load_track') as restore, \
                patch.object(ui.exporter, 'ensure_prepared') as prepare:
            ui.set_context(other, config, document['project_id'], config['speakers'][0]['id'], 'v5turbo')
            self.assertEqual(ui.store, {}, '旧 store 必须在新上下文的设置信号前撤下')
            self.assertEqual(ui.model.rowCount(), 0)
            self.assertEqual(ui.model.waves, {})
            self.assertEqual(ui._expanded, '')
            self.assertEqual(ui._playback_trigger, '')
            ui.export_settings_panel.settings_changed.emit(ui.export_settings_panel.values())
            self.app.processEvents()
            self.assertIsNone(ui.player.audio_path)
            self.assertEqual(ui.player._expected_sha256, '')
            self.assertTrue(ui.playback_controls.isHidden())
            self.assertEqual(ui.wave.frames, 0)
            restore.assert_not_called()
            prepare.assert_not_called()

            ui._set_store(new_store)
            ui._playback_trigger = trigger
            empty_row = ui._current_playback_row()
            self.assertIsNotNone(empty_row)
            self.assertIsNone(empty_row['current_audio'])
            ui.export_settings_panel.settings_changed.emit(ui.export_settings_panel.values())
            ui._bind_playback(empty_row)
            ui._bind_playback(None)
            self.app.processEvents()
            self.assertIsNone(ui.player.audio_path)
            self.assertTrue(ui.playback_controls.isHidden())
            self.assertEqual(ui.wave.frames, 0)
            restore.assert_not_called()
            prepare.assert_not_called()
        self.assertEqual(self.slot_errors, [])

    def test_air_default_more_free_and_land_independent_slots_page(self):
        router = AudioPageRouter(manager=self.manager)
        self.widgets.append(router)
        router.set_context(self.project, self.config, self.project_id, self.speakers[0])
        router.resize(960, 640)
        router.show()
        self.assertIsInstance(router.pages.currentWidget(), AirVoicepackWorkspace)
        router.air.free_requested.emit()
        self.assertIsInstance(router.pages.currentWidget(), AudioWorkspace)
        self.assertTrue(router.back.isVisible())
        router.show_air()
        self.assertIs(router.pages.currentWidget(), router.air)
        land_project = self.projects.create_project(ProjectDraft(category="land", name="陆战路由验收",
            parent_dir=self.root / "projects", language="zh", speakers=["陆战声音"], lyrics_mode="later"))
        land = self.projects.load_project(land_project)
        router.set_context(land_project, land, land["project_id"], land["speakers"][0]["id"])
        from voicepack_ui.land_workspace import LandVoicepackWorkspace
        self.assertIsInstance(router.pages.currentWidget(), LandVoicepackWorkspace)
        deadline = time.monotonic() + 5
        while not router.land.controller.store and time.monotonic() < deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertEqual(len(router.land.controller.store["items"]), 1103)
        self.assertNotIn("languages", router.land.controller.store)
        self.assertFalse(router.back.isVisible())
        router.land.free_requested.emit()
        self.assertIsInstance(router.pages.currentWidget(), AudioWorkspace)
        self.assertTrue(router.back.isVisible())
        router.show_production()
        self.assertIs(router.pages.currentWidget(), router.land)

    def test_free_settings_reload_into_air_without_stale_draft_overwrite(self):
        router = AudioPageRouter(manager=self.manager)
        self.widgets.append(router)
        router.set_context(self.project, self.config, self.project_id, self.speakers[0])
        router.show_free()
        router.free.prompt_edit.setPlainText("自由页面已保存的参考文字。")
        self.assertTrue(router.free.save_current())
        router.show_air()
        self.assertEqual(router.air.settings_panel.prompt_edit.toPlainText(), "自由页面已保存的参考文字。")
        self.assertFalse(router.air.settings_panel.dirty)
        with patch.object(QMessageBox, "warning") as warning:
            router.shutdown()
            self.assertFalse(warning.called, "未编辑的旧页面不能在关闭时触发草稿冲突")

    def test_fixture_wave_selection_trim_undo_and_reset_selection(self):
        ui = self.imported(self.workspace())
        path = self.audio_fixture(ui)
        original_sha = file_hash(path)
        with patch("voicepack_ui.air_workspace.animations_enabled", return_value=False):
            ui.expand_row("vws_ahead")
        self.assertEqual(ui.wave.frames, 4800)
        self.assertFalse(ui.keep.isEnabled())
        QTest.mousePress(ui.wave, Qt.MouseButton.LeftButton, pos=QPoint(20, 24))
        QTest.mouseMove(ui.wave, QPoint(ui.wave.width() // 2, 24))
        QTest.mouseRelease(ui.wave, Qt.MouseButton.LeftButton, pos=QPoint(ui.wave.width() // 2, 24))
        self.assertIsNotNone(ui.wave.selection)
        self.assertTrue(ui.keep.isEnabled())
        ui.trim("keep")
        self.wait(lambda: not ui._edit_busy and ui._writes == 0, timeout=15000)
        edited = copy.deepcopy(ui._prepared_record(ui._audio_item(ui._rows()[0])))
        self.assertNotEqual(edited["export_sha256"], original_sha)
        self.assertEqual(ui._rows()[0]["current_audio"]["sha256"], original_sha)
        self.assertIsNone(ui.wave.selection)
        ui.wave.selection = (1, 3)
        ui.reselect.click()
        self.assertIsNone(ui.wave.selection)
        self.assertEqual(ui._prepared_record(ui._audio_item(ui._rows()[0])), edited)
        ui.trim("undo")
        self.wait(lambda: not ui._edit_busy and ui._writes == 0, timeout=15000)
        self.assertEqual(ui._rows()[0]["current_audio"]["sha256"], original_sha)
        self.assertEqual(ui._prepared_record(ui._audio_item(ui._rows()[0]))['export_sha256'], original_sha)
        self.assertEqual(file_hash(path), original_sha)

    def test_saved_future_loudness_keeps_ready_track_selection_wave_and_player(self):
        from PySide6.QtTest import QSignalSpy
        from voicepack_backend.export_settings import ExportSettingsStore
        ui = self.imported(self.workspace())
        self.audio_fixture(ui)
        self.assertTrue(ui.export_settings_panel.flush())
        trigger = 'vws_ahead'
        row = next(entry for entry in ui._rows() if entry['trigger_id'] == trigger)
        item = ui._audio_item(row)
        # Register the ready fixture through the real coordinator so saving
        # preferences exercises its shared settings bus and page signal path.
        track = ui._prepared_record(item)
        ui.exporter.refresh_track(self.project, item, track)
        self.wait(lambda: trigger in ui.model.waves and not ui._wave_pending)
        with patch('voicepack_ui.air_workspace.animations_enabled', return_value=False):
            ui.expand_row(trigger)
        QTest.mousePress(ui.wave, Qt.MouseButton.LeftButton, pos=QPoint(20, 24))
        QTest.mouseMove(ui.wave, QPoint(ui.wave.width() // 2, 24))
        QTest.mouseRelease(ui.wave, Qt.MouseButton.LeftButton, pos=QPoint(ui.wave.width() // 2, 24))
        selection = ui.wave.selection
        self.assertIsNotNone(selection)
        self.assertTrue(ui.keep.isEnabled())
        waveform = ui.model.waves[trigger]
        coordinates = (ui.wave.frames, ui.wave.rate, copy.deepcopy(ui.wave.peaks))
        identity = (ui.player.audio_path, ui.player._expected_sha256, ui.player._private_copy)
        changes = QSignalSpy(ui.exporter.signals.preparation_changed)
        with patch.object(ui.exporter, 'ensure_prepared', side_effect=AssertionError('existing sound must stay frozen')) as prepare, \
                patch.object(ui.player, 'set_audio', wraps=ui.player.set_audio) as bind:
            ui.export_settings_panel.target.setValue(-18)
            self.assertTrue(ui.export_settings_panel.flush())
            self.app.processEvents()
            self.assertEqual(ExportSettingsStore(self.project).load()[0]['target_lufs'], -18)
            self.assertEqual(ui.wave.selection, selection)
            self.assertTrue(ui.keep.isEnabled())
            self.assertIs(ui.model.waves[trigger], waveform)
            self.assertEqual((ui.wave.frames, ui.wave.rate, ui.wave.peaks), coordinates)
            self.assertEqual((ui.player.audio_path, ui.player._expected_sha256, ui.player._private_copy), identity)
            self.assertEqual(ui._prepared_record(item)['settings'], track['settings'])
            self.assertEqual(changes.count(), 0)
            prepare.assert_not_called()
            bind.assert_not_called()

    def test_expand_collapse_geometry_is_interruptible_not_immediate_hide(self):
        ui = self.imported(self.workspace())
        self.audio_fixture(ui)
        with patch("voicepack_ui.air_workspace.animations_enabled", return_value=True):
            ui.expand_row("vws_ahead")
            self.wait(lambda: ui.table.rowHeight(0) > 72, timeout=1000)
            middle = ui.table.rowHeight(0)
            self.assertGreater(middle, 72)
            self.assertLessEqual(middle, 222)
            self.assertTrue(ui.wave.isVisible())
            ui.expand_row("")
            self.assertTrue(ui.wave.isVisible(), "收起必须连续回到原波形位置后隐藏")
            self.wait(lambda: ui.table.rowHeight(0) < middle, timeout=1000)
            self.assertLess(ui.table.rowHeight(0), middle)
            # Reverse a live close immediately; old animation callbacks must not
            # hide the newly reopened row.
            ui.expand_row("vws_ahead")
            QTest.qWait(220)
            self.assertEqual(ui.table.rowHeight(0), 222)
            self.assertTrue(ui.wave.isVisible())
            ui.expand_row("")
            QTest.qWait(220)
            self.assertEqual(ui.table.rowHeight(0), 72)
            self.assertFalse(ui.wave.isVisible())

    def test_small_window_columns_and_settings_wheel_do_not_change_values(self):
        ui = self.imported(self.workspace())
        for width, height in ((960, 640), (1280, 800), (1600, 960)):
            ui.resize(width, height)
            self.app.processEvents()
            self.assertLessEqual(sum(ui.table.columnWidth(i) for i in range(4)), ui.table.viewport().width())
            self.assertGreater(ui.table.viewport().height(), 60)
        ui.resize(960, 640)
        self.app.processEvents()
        scroll = ui.settings_scroll.verticalScrollBar()
        combo = ui.settings_panel.version_combo
        self.assertIsInstance(combo, ScrollSafeComboBox)
        for focused in (False, True):
            combo.setFocus() if focused else combo.clearFocus()
            index = combo.currentIndex()
            scroll.setValue(0)
            event = QWheelEvent(QPointF(4, 4), QPointF(combo.mapToGlobal(QPoint(4, 4))), QPoint(), QPoint(0, -120),
                                Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
            QApplication.sendEvent(combo, event)
            self.assertEqual(combo.currentIndex(), index)
            self.assertGreater(scroll.value(), 0)

    def test_filter_wheel_scrolls_table_without_changing_filter(self):
        ui = self.imported(self.workspace())
        combo, bar = ui.filter, ui.table.verticalScrollBar()
        combo.setFocus()
        original = combo.currentIndex()
        event = QWheelEvent(QPointF(4, 4), QPointF(combo.mapToGlobal(QPoint(4, 4))), QPoint(), QPoint(0, -120),
                            Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False)
        QApplication.sendEvent(combo, event)
        self.assertEqual(combo.currentIndex(), original)
        self.assertGreater(bar.value(), 0)

    def test_english_first_switch_and_three_language_isolation(self):
        from voicepack_backend.air_voicepack import ensure_air_language
        ui = self.imported(self.workspace())
        before = copy.deepcopy(ui.store['languages']['zh'])
        ui.settings_panel.prompt_language.setCurrentIndex(ui.settings_panel.prompt_language.findData('all_zh'))
        with patch('voicepack_ui.air_workspace.ensure_air_language', wraps=ensure_air_language) as initialize, \
                patch.object(self.manager, 'submit') as submit:
            ui.language.setCurrentIndex(ui.language.findData('en'))
            self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
            self.assertEqual(initialize.call_count, 1)
            self.assertEqual(ui.settings_panel.text_language.currentData(), 'en')
            self.assertEqual(ui.settings_panel.prompt_language.currentData(), 'all_zh')
            self.assertEqual(ui.store['languages']['zh'], before)
            ui.edit_text('vws_ahead', 'my English')
            ui.edit_text('vws_low', '')
            self.wait(lambda: not ui._writes)
            for lang in ('jp', 'zh', 'en'):
                ui.language.setCurrentIndex(ui.language.findData(lang))
                self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
            self.assertEqual(ui.store['languages']['en']['items']['vws_ahead']['text'], 'my English')
            self.assertEqual(ui.store['languages']['en']['items']['vws_low']['text'], '')
            submit.assert_not_called()
            self.assertIsNone(ui.player.audio_path)

    def test_new_english_project_opens_and_reopens_without_reinitialization(self):
        self.config['language'] = 'en'
        ui = self.workspace()
        self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
        self.assertEqual(ui._active_language, 'en')
        ui.edit_text('vws_ahead', 'saved empty-neighbour')
        self.wait(lambda: not ui._writes)
        with patch('voicepack_ui.air_workspace.ensure_air_language', side_effect=AssertionError('already initialized')):
            again = self.workspace()
            self.assertEqual(again._rows()[0]['text'], 'saved empty-neighbour')

    def test_english_load_failure_explicit_retry_once(self):
        from voicepack_backend.air_voicepack import ensure_air_language
        ui = self.imported(self.workspace())
        with patch('voicepack_ui.air_workspace.ensure_air_language', side_effect=OSError('missing English template')) as initialize:
            ui.language.setCurrentIndex(ui.language.findData('en'))
            self.wait(lambda: not ui._language_initializations)
            self.assertIn('英语台词加载失败', ui.summary.text())
            self.assertTrue(ui.retry_language_button.isVisible())
            for _ in range(3): ui._filter(); ui._set_store(ui.store)
            self.assertEqual(initialize.call_count, 1)
            ui.retry_language_button.click()
            self.wait(lambda: not ui._language_initializations)
            self.assertEqual(initialize.call_count, 2)
        with patch('voicepack_ui.air_workspace.ensure_air_language', wraps=ensure_air_language) as initialize:
            ui.retry_language_button.click()
            self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
            self.assertEqual(initialize.call_count, 1)

    def test_english_late_initialization_does_not_paint_chinese_or_rewrite(self):
        import threading
        from voicepack_backend.air_voicepack import ensure_air_language
        entered, release = threading.Event(), threading.Event()
        ui = self.imported(self.workspace())
        def delayed(*args, **kwargs):
            entered.set()
            if not release.wait(5): raise RuntimeError('verification timeout')
            return ensure_air_language(*args, **kwargs)
        with patch('voicepack_ui.air_workspace.ensure_air_language', side_effect=delayed) as initialize:
            try:
                ui.language.setCurrentIndex(ui.language.findData('en'))
                self.wait(entered.is_set)
                ui.language.setCurrentIndex(ui.language.findData('zh'))
                release.set()
                self.wait(lambda: not ui._language_initializations)
                self.assertEqual(ui._active_language, 'zh')
                self.assertEqual(ui._rows()[0]['text'], '十二点方向')
                before = (self.project / 'air_voicepack.json').read_bytes()
                ui.language.setCurrentIndex(ui.language.findData('en'))
                self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
                # Returning from a discarded view may re-read the persisted
                # partition. It must not reinitialize or rewrite any content.
                self.assertEqual((self.project / 'air_voicepack.json').read_bytes(), before)
                self.assertEqual(len([s for s in ui.store['sources'] if s.get('language') == 'en']), 1)
            finally: release.set()

    def test_english_save_active_editor_and_explicit_table_adoption(self):
        ui = self.imported(self.workspace())
        ui.language.setCurrentIndex(ui.language.findData('en'))
        self.wait(lambda: len(ui._rows()) == 65 and not ui._language_initializations)
        index = ui.model.index(0, 1)
        ui.table.setCurrentIndex(index); ui.table.edit(index)
        self.wait(lambda: ui.delegate._active_editor is not None)
        editor = ui.delegate._active_editor
        editor.setText('active English text') if hasattr(editor, 'setText') else editor.setPlainText('active English text')
        output = self.root / 'saved English.xlsx'
        ui.save_lyrics(destination=output)
        self.wait(lambda: output.exists() and not ui._lyrics_saving and not ui._writes)
        mapping = read_air_mapping(output, language='en')
        self.assertEqual(mapping['rows'][0]['text'], 'active English text')
        ui.edit_text('vws_ahead', 'newer project text'); self.wait(lambda: not ui._writes)
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes), \
                patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Cancel):
            ui.import_lyrics(output)
            self.wait(lambda: not ui._jobs)
        self.assertEqual(ui._rows()[0]['text'], 'newer project text')
        with patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes), \
                patch.object(QMessageBox, 'exec', return_value=QMessageBox.StandardButton.Yes):
            ui.import_lyrics(output)
            self.wait(lambda: not ui._jobs and not ui._writes)
        self.assertEqual(ui._rows()[0]['text'], 'active English text')

    def test_full_project_window_at_960_by_640_keeps_two_complete_rows_visible(self):
        with patch("voicepack_ui.training_workspace.get_task_manager", return_value=self.manager), \
                patch("voicepack_ui.training_workspace.TrainingWorkspace._check_inputs"):
            window = ProjectWorkspaceWindow(self.projects, animate=False)
            self.windows.append(window)
            self.assertTrue(window.open_project(self.project))
            window.resize(960, 640)
            window.show()
            window.training.main_tabs.setCurrentIndex(1)
            ui = window.training.audio_workspace.air
            self.wait(lambda: bool(ui.store))
            self.imported(ui)
            self.app.processEvents()
            self.assertEqual((window.width(), window.height()), (960, 640))
            self.assertGreaterEqual(ui.table.viewport().height(), 144,
                "最小整窗口必须能看到至少两行，不只独立Air widget缩放通过")


if __name__ == "__main__":
    unittest.main()
