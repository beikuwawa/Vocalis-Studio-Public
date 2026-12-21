"""Existing worker/coordinator + isolated files. No GSV, DSP or FMOD execution."""
import copy
import ast
import os
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QThreadPool
from PySide6.QtWidgets import QApplication

from voicepack_backend.application_paths import ApplicationPaths
from voicepack_backend.storage import read_json, write_json
from voicepack_ui.audio_processing_coordinator import AudioExportCoordinator
from voicepack_ui.author_adaptation_jobs import run_author_adaptation_job
from voicepack_ui.packaging_page import PackagingPage


class _Controller:
    def __init__(self, view, manager):
        self._closing = False
    def set_context(self, project, config):
        pass
    def prepare_shutdown(self):
        self._closing = True
        return True
    def abort_shutdown(self):
        self._closing = False
    def commit_shutdown(self):
        pass


class AuthorIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix='作者 接线 ')
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root/'项目 空格'
        self.project.mkdir()
        write_json(self.project/'project.json', {'schema_version':2, 'layout_version':2,
            'project_id':'integration-only', 'category':'air', 'name':'夹具', 'speakers':[]})
        self.original_descriptor = (self.project/'project.json').read_bytes()
        self.paths = ApplicationPaths(self.root/'app')
        replacement = patch('voicepack_backend.application_paths.get_app_paths', return_value=self.paths)
        replacement.start()
        self.addCleanup(replacement.stop)
        self.coordinator = AudioExportCoordinator(self.app)
        self.results, self.progress = {}, []
        self.coordinator.signals.finished.connect(self.completed)
        self.coordinator.signals.progress.connect(self.progressed)
        self.addCleanup(self.cleanup_coordinator)

    def completed(self, key, result, error):
        self.results[key] = (result, error)

    def progressed(self, key, done, total):
        self.progress.append((key, done, total))

    def cleanup_coordinator(self):
        self.coordinator.cancel_all()
        QThreadPool.globalInstance().waitForDone(5000)
        self.app.processEvents()
        self.coordinator.signals.finished.disconnect(self.completed)
        self.coordinator.signals.progress.disconnect(self.progressed)
        self.coordinator.deleteLater()
        self.app.processEvents()

    def run_job(self, operation, **arguments):
        key = self.coordinator.start({'project_path':str(self.project), 'operation':operation, **arguments})
        deadline = time.monotonic()+10
        while key not in self.results and time.monotonic()<deadline:
            self.app.processEvents()
            time.sleep(.005)
        self.assertIn(key, self.results, operation)
        result, error = self.results[key]
        self.assertEqual(error, '', operation+': '+error)
        self.assertEqual(result['operation'], operation)
        return result

    def test_real_existing_pool_load_draft_save_check_build_and_progress(self):
        with patch('voicepack_backend.audio_processing.process_audio', side_effect=AssertionError('DSP forbidden')), \
             patch('voicepack_backend.manual_audio_processing.process_manual_audio', side_effect=AssertionError('Manual DSP forbidden')), \
             patch('voicepack_backend.fmod.execute_build', side_effect=AssertionError('FMOD forbidden')):
            doc = self.run_job('author_adaptation_load')
            info = copy.deepcopy(doc['info'])
            info.update(title='隔离 接线作品', author='虚构作者', version='1.0')
            draft = self.run_job('author_adaptation_draft', info=info, media_inputs={}, expected_revision=doc['revision'])
            self.assertTrue(draft['author_committed'])
            self.assertEqual(draft['draft']['info']['title'], info['title'])
            saved = self.run_job('author_adaptation_save', info=info, expected_revision=draft['revision'])
            self.assertIsNone(saved['draft'])
            bank = self.root/'fixture.bank'
            bank.write_bytes(b'RIFF'+(20).to_bytes(4,'little')+b'FEV '+b'fixture-only')
            output = self.root/'发布(AimerWT).bank'
            plan = self.run_job('author_adaptation_check', bank_files=[{'path':str(bank),'relative_path':'voice.bank'}],
                output_path=str(output), info_bank=True, cover_bank=False, mode='full')
            self.assertNotIn('operation',plan['plan'])
            published = self.run_job('author_adaptation_build', plan=plan['plan'])
            self.assertTrue(output.is_file())
            self.assertTrue(published['author_committed'])
            self.assertTrue(self.progress)
            self.assertEqual(self.original_descriptor, (self.project/'project.json').read_bytes())

    def test_committed_result_survives_cancel_arriving_after_store_commit(self):
        event = threading.Event()
        def commit(*args, **kwargs):
            event.set()
            return {'revision':7, 'info':{'title':'already committed'}}
        with patch('voicepack_backend.author_adaptation.AuthorAdaptationStore.save', side_effect=commit):
            result = run_author_adaptation_job('author_adaptation_save', {'project_path':str(self.project),
                'info':{}, 'expected_revision':6}, event)
        self.assertTrue(result['author_committed'])
        self.assertEqual(result['revision'], 7)

    def test_cancel_before_start_writes_nothing(self):
        event = threading.Event()
        event.set()
        with self.assertRaises(InterruptedError):
            run_author_adaptation_job('author_adaptation_load', {'project_path':str(self.project)}, event)
        self.assertEqual(self.original_descriptor, (self.project/'project.json').read_bytes())

    def test_author_messages_have_three_language_templates_without_data_translation(self):
        from voicepack_backend.ui_i18n import load_catalog, set_ui_language, tr
        catalog = load_catalog()
        source_root = Path(__file__).resolve().parents[1]
        for relative in ('voicepack_ui/author_adaptation_window.py', 'voicepack_ui/author_adaptation_host.py'):
            tree = ast.parse((source_root/relative).read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                if (isinstance(node,ast.Call) and getattr(node.func,'id','')=='tr' and node.args
                        and isinstance(node.args[0],ast.Constant) and isinstance(node.args[0].value,str)
                        and any(ord(ch)>127 for ch in node.args[0].value)):
                    self.assertTrue(node.args[0].value in catalog,
                        relative+':'+str(node.lineno)+' missing: '+node.args[0].value)
        info = {'title':'用户 原名称', 'language':['中','英','日'], 'tags':['陆战'], 'link_bilibili':''}
        before = copy.deepcopy(info)
        try:
            for language in ('zh_CN','en','ja'):
                set_ui_language(language)
                translated = tr('输出：{path}',path='D:/中文 路径/source_file.wav')
                self.assertIn('D:/中文 路径/source_file.wav',translated)
                self.assertEqual(info,before)
        finally:
            set_ui_language('zh_CN')

    def test_same_entry_for_air_land_production_tools_and_close_veto(self):
        for category in ('air', 'land'):
            for workflow in ('production', 'tools'):
                with self.subTest(category=category, workflow=workflow):
                    page = PackagingPage(controller_factory=_Controller)
                    try:
                        page.set_context(self.project, {'category':category, 'workflow':workflow})
                        self.assertTrue(page.author_button.isEnabled())
                        with patch('voicepack_ui.author_adaptation_host.open_author_adaptation') as opened:
                            page.author_button.click()
                            opened.assert_called_once_with(page)
                        with patch('voicepack_ui.author_adaptation_host.prepare_author_close', return_value=False):
                            self.assertFalse(page.prepare_shutdown())
                            self.assertFalse(page.controller._closing)
                            self.assertFalse(page._closed)
                    finally:
                        page.deleteLater()
                        self.app.processEvents()


if __name__ == '__main__':
    unittest.main()
