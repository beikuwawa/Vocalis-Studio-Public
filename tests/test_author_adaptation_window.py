"""Small native-form tests; browser/player and filesystem backend are substitutes."""
import copy
import os
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtCore import QObject, Signal, QCoreApplication, QEvent
from PySide6.QtWidgets import QApplication, QFileDialog, QLabel, QMessageBox, QWidget
from shiboken6 import isValid
from voicepack_ui.author_adaptation_window import (AuthorAdaptationWindow, _PreviewBridge,
    _BrowserLifetime, _PreviewStatus)


class Signals(QObject):
    finished = Signal(str,object,str)
    message = Signal(str,str)
    progress = Signal(str,int,int)


class Exporter:
    def __init__(self):
        self.signals = Signals()
        self.pending, self.arguments = {}, {}

    def start(self, arguments):
        key = str(len(self.arguments)+1)
        self.arguments[key] = copy.deepcopy(arguments)
        self.pending[key] = threading.Event()
        return key

    def finish(self,key,result=None,error=''):
        self.pending.pop(key,None)
        self.signals.finished.emit(key,result,error)


class Preview(QWidget):
    def __init__(self):
        super().__init__()
        self.snapshot, self.stopped = {}, False

    def set_snapshot(self,value):
        self.snapshot = copy.deepcopy(value)

    def shutdown(self):
        self.stopped = True


class Player(QWidget):
    def __init__(self):
        super().__init__()
        self.path, self.stopped = None, False

    def set_audio(self,path):
        self.path = path

    def stop(self):
        pass

    def shutdown(self):
        self.stopped = True


class FakePage(QObject):
    renderProcessTerminated = Signal(object,int)

    def setWebChannel(self,value):
        self.channel = value


class FakeWeb(QObject):
    loadFinished = Signal(bool)


def document(title='测试作品'):
    return {'revision':1,'project_id':'p','work_id':'w','info':{
        'title':title,'author':'虚构作者','language':['中'],'tags':['陆战'],
        'preview_audio_files':[],'related_voicepacks':[]},
        'preview':{'cover_data_url':'','audio_paths':{}}}


class AuthorWindowTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.exporter = Exporter()
        self.ui = AuthorAdaptationWindow(Path('isolated-author-A'),{'category':'land'},
            exporter=self.exporter,preview_factory=Preview,player_factory=Player)
        self.addCleanup(self.cleanup)

    def cleanup(self):
        self.ui._jobs.clear()
        self.ui._document['draft'] = None  # no backend job survives fake teardown
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Discard):
            self.ui.close()
        self.ui.deleteLater()
        self.app.processEvents()

    def load(self):
        self.exporter.finish('1',document())
        self.exporter.finish('2',{'profile':{'name':'个人默认','links':{'bilibili':'https://example.test'}}})

    def test_profile_only_applied_explicitly_and_live_card_updates(self):
        self.load()
        self.assertEqual(self.ui.fields['author'].text(),'虚构作者')
        self.assertFalse(self.ui.dirty())
        self.ui._apply_profile()
        self.assertEqual(self.ui.fields['author'].text(),'个人默认')
        self.assertEqual(self.ui.preview.snapshot['info']['author'],'个人默认')
        self.assertTrue(self.ui.dirty())

    def test_success_advances_but_failure_retains_page_and_draft(self):
        self.load()
        self.ui.fields['title'].setText('新标题')
        self.ui.save(next_page=1)
        self.assertEqual(self.ui.pages.currentIndex(),0)
        self.exporter.finish('3',None,'injected save failure')
        self.assertTrue(self.ui.dirty())
        self.assertEqual(self.ui.fields['title'].text(),'新标题')
        self.assertEqual(self.ui.pages.currentIndex(),0)
        self.ui.save(next_page=1)
        saved={'revision':2,'info':copy.deepcopy(self.exporter.arguments['4']['info']),
               'preview':{'cover_data_url':'','audio_paths':{}}}
        self.exporter.finish('4',saved)
        self.assertEqual(self.ui.pages.currentIndex(),1)
        self.assertFalse(self.ui.dirty())

    def test_old_load_cannot_change_new_context(self):
        self.assertTrue(self.ui.set_context(Path('isolated-author-B'),{'category':'air'}))
        self.exporter.finish('1',document('过时'))
        self.assertEqual(self.ui._document,{})
        self.exporter.finish('2',document('新项目'))
        self.assertEqual(self.ui.fields['title'].text(),'新项目')

    def test_media_preview_late_result_and_error_are_ignored(self):
        self.load()
        self.ui._refresh_media_preview()
        self.ui.fields['title'].setText('较新输入')
        self.ui._clear_cover()  # selection, not unrelated text, invalidates cover I/O
        self.exporter.finish('3',{'preview':{'cover_data_url':'old-cover'}},'old error')
        self.assertEqual(self.ui.preview.snapshot['info']['title'],'较新输入')
        self.assertEqual(self.ui.preview.snapshot['cover_data_url'],'')
        self.assertNotIn('old error',self.ui.status.text())

    def test_three_languages_are_bounded_without_changing_random_preview(self):
        self.load()
        self.ui.random_preview.setChecked(True)
        self.ui.languages['英'].setChecked(True)
        self.ui.languages['日'].setChecked(True)
        self.assertFalse(self.ui.languages['德'].isEnabled())
        self.assertTrue(self.ui.random_preview.isChecked())
        self.assertEqual(len(self.ui._info()['language']),3)

    def test_close_cancel_preserves_controls_and_success_tears_down_once(self):
        self.load()
        self.ui.fields['title'].setText('未保存')
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Cancel):
            self.assertFalse(self.ui.request_close())
        self.assertFalse(self.ui.preview.stopped)
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Discard):
            self.assertTrue(self.ui.request_close())
        self.assertTrue(self.ui.preview.stopped)
        self.assertTrue(self.ui.player.stopped)

    def test_plan_is_invalidated_and_replacement_requires_confirmation(self):
        self.load()
        self.ui.set_package_context([{'path':'D:/test.bank','relative_path':'test.bank'}])
        self.ui._plan={'plan_id':'test','target':{'exists':True}}
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.No):
            self.ui.export_package()
        self.assertEqual(len(self.exporter.arguments),2)
        self.ui.output.setText('D:/new(AimerWT).bank')
        self.assertIsNone(self.ui._plan)

    def test_bridge_exposes_only_json_snapshot_and_signal(self):
        bridge = _PreviewBridge()
        bridge.publish({'title':'<script>blocked</script>'})
        self.assertIn('<script>',bridge.snapshot())
        assets = Path(__file__).parents[1]/'voicepack_ui/assets/author_adaptation/card.js'
        text = assets.read_text(encoding='utf-8')
        self.assertNotIn('innerHTML',text)
        self.assertNotIn('window.open',text)
        self.assertIn('textContent',text)

    def test_close_save_waits_for_success_and_error_does_not_close(self):
        self.load()
        self.ui.fields['title'].setText('保留输入')
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Save):
            self.assertFalse(self.ui.request_close())
        self.exporter.finish('3',None,'write denied')
        self.assertFalse(self.ui._closed)
        self.assertEqual(self.ui.fields['title'].text(),'保留输入')
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Save):
            self.assertFalse(self.ui.request_close())
        saved={'revision':2,'info':copy.deepcopy(self.exporter.arguments['4']['info'])}
        self.exporter.finish('4',saved)
        self.assertTrue(self.ui._closed)

    def test_bank_context_rejected_during_check_and_writing(self):
        self.load()
        rows=[{'path':'D:/test.bank','relative_path':'test.bank'}]
        self.assertTrue(self.ui.set_package_context(rows))
        self.ui.check_compatibility()
        self.assertFalse(self.ui.set_package_context([]))
        self.assertEqual(self.ui._bank_files,rows)
        self.exporter.finish('3',None,'cancelled')
        self.assertTrue(self.ui.set_package_context([]))

    def test_cancel_is_once_requested_and_does_not_fake_success(self):
        self.load()
        self.ui.fields['title'].setText('pending')
        self.ui.save(next_page=1)
        self.ui._cancel_jobs()
        self.assertTrue(self.exporter.pending['3'].is_set())
        self.assertEqual(self.ui.pages.currentIndex(),0)
        self.assertTrue(self.ui.dirty())
        self.exporter.finish('3',None,'cancelled')
        self.assertEqual(self.ui.pages.currentIndex(),0)

    def test_clear_cover_keeps_record_draft_and_does_not_delete_assets(self):
        self.load()
        self.ui._preview_data={'cover_data_url':'saved-thumb'}
        self.ui._media_inputs={'cover':'D:/selected-original.png'}
        self.ui._clear_cover()
        self.assertEqual(self.ui._media_inputs,{'clear_cover':True})
        self.assertEqual(self.ui.preview.snapshot['cover_data_url'],'')
        self.assertTrue(self.ui.dirty())

    def test_committed_cover_not_replaced_by_older_preview(self):
        self.load()
        self.ui._refresh_media_preview()
        self.ui.save(next_page=1)
        self.exporter.finish('4',{'revision':2,'info':self.ui._info(),
            'preview':{'cover_data_url':'committed-cover'}})
        self.exporter.finish('3',{'preview':{'cover_data_url':'old-original-cover'}})
        self.assertEqual(self.ui.preview.snapshot['cover_data_url'],'committed-cover')

    def test_unknown_public_tags_and_languages_are_preserved(self):
        original=document()
        original['info']['tags'].append('自定义标签')
        original['info']['language']=['美']
        self.exporter.finish('1',original)
        self.exporter.finish('2',{'profile':{}})
        self.assertIn('自定义标签',self.ui._info()['tags'])
        self.assertEqual(self.ui._info()['language'],['美'])
        self.assertFalse(self.ui.dirty())

    def test_version_notes_use_contract_and_preserve_other_versions(self):
        original=document()
        original['info'].update(version='2',version_note=[{'version':'1','note':'旧版'},
                                                       {'version':'2','note':'当前'}])
        self.exporter.finish('1',original)
        self.exporter.finish('2',{'profile':{}})
        self.ui.fields['version_note'].setPlainText('编辑当前')
        from voicepack_backend.author_adaptation import validate_info
        normalized=validate_info(self.ui._info())
        self.assertEqual(normalized['version_note'],[{'version':'1','note':'旧版'},
                                                  {'version':'2','note':'编辑当前'}])

    def test_draft_updates_revision_without_committing_or_overwriting_form(self):
        self.load()
        self.ui.fields['title'].setText('草稿标题')
        self.ui._save_draft()
        snapshot=copy.deepcopy(self.exporter.arguments['3']['info'])
        self.exporter.finish('3',{'revision':2,'draft':{'info':snapshot,'media_inputs':{}}})
        self.assertEqual(self.ui._document['info']['title'],'测试作品')
        self.assertEqual(self.ui.fields['title'].text(),'草稿标题')
        self.assertTrue(self.ui.dirty())
        self.ui.save()
        self.assertEqual(self.exporter.arguments['4']['expected_revision'],2)

    def test_reopen_restores_draft_but_discard_clears_before_closing(self):
        original=document()
        original['draft']={'info':{**original['info'],'title':'持久草稿'},
                           'media_inputs':{'cover':'D:/explicit-cover.png'}}
        self.exporter.finish('1',original)
        self.exporter.finish('2',{'profile':{}})
        self.assertEqual(self.ui.fields['title'].text(),'持久草稿')
        self.assertTrue(self.ui.dirty())
        self.assertEqual(self.ui._media_inputs,original['draft']['media_inputs'])
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Discard):
            self.assertFalse(self.ui.request_close())
        self.assertFalse(self.ui._closed)
        self.assertEqual(self.exporter.arguments['3']['operation'],'author_adaptation_discard_draft')
        self.exporter.finish('3',{'revision':2,'draft':None})
        self.assertTrue(self.ui._closed)

    def test_cancel_after_commit_never_navigates_or_closes_on_success(self):
        self.load()
        self.ui.fields['title'].setText('实际已保存')
        with patch.object(QMessageBox,'question',return_value=QMessageBox.StandardButton.Save):
            self.ui.request_close()
        self.ui._cancel_jobs()
        saved={'revision':2,'info':copy.deepcopy(self.exporter.arguments['3']['info']),
               'author_committed':True}
        self.exporter.finish('3',saved)
        self.assertFalse(self.ui._closed)
        self.assertFalse(self.ui.dirty())
        self.ui.save(next_page=1)
        self.ui._cancel_jobs()
        self.exporter.finish('4',{'revision':3,'info':self.ui._info(),'author_committed':True})
        self.assertEqual(self.ui.pages.currentIndex(),0)

    def test_progress_is_bound_to_current_context(self):
        self.load()
        self.ui.save()
        self.exporter.signals.progress.emit('3',2,5)
        self.assertIn('2/5',self.ui.status.text())
        self.exporter.signals.progress.emit('not-ours',4,9)
        self.assertNotIn('4/9',self.ui.status.text())

    def test_explicit_bank_selection_and_remove_never_scans_or_changes_sources(self):
        self.load()
        with patch.object(QFileDialog,'getOpenFileNames',return_value=(['D:/chosen/tank.bank','D:/chosen/voice.bank'],'')):
            self.ui._choose_banks()
        self.assertEqual([row['relative_path'] for row in self.ui._bank_files],['tank.bank','voice.bank'])
        self.ui._plan={'plan_id':'old'}
        self.ui.file_list.setCurrentRow(0)
        self.ui._remove_bank()
        self.assertEqual(self.ui._bank_files,[{'path':'D:/chosen/voice.bank','relative_path':'voice.bank'}])
        self.assertIsNone(self.ui._plan)
        self.assertEqual(len(self.exporter.arguments),2)

    def test_duplicate_selected_bank_names_are_rejected_and_list_preserved(self):
        self.load()
        rows=[{'path':'D:/old.bank','relative_path':'old.bank'}]
        self.ui.set_package_context(rows)
        with patch.object(QFileDialog,'getOpenFileNames',return_value=(['D:/a/voice.bank','D:/b/VOICE.bank'],'')):
            self.ui._choose_banks()
        self.assertEqual(self.ui._bank_files,rows)
        self.assertIn('重复',self.ui.status.text())

    def test_close_confirmation_cannot_race_debounced_draft(self):
        self.load()
        self.ui.fields['title'].setText('待确认')
        self.assertTrue(self.ui._draft_timer.isActive())
        def cancel(*args,**kwargs):
            self.assertFalse(self.ui._draft_timer.isActive())
            self.assertFalse(self.ui._preview_timer.isActive())
            self.app.processEvents()
            self.assertEqual(len(self.exporter.arguments),2)
            return QMessageBox.StandardButton.Cancel
        with patch.object(QMessageBox,'question',side_effect=cancel):
            self.assertFalse(self.ui.request_close())
        self.assertTrue(self.ui._draft_timer.isActive())

    def test_build_revision_is_used_by_next_save_without_refilling_form(self):
        self.load()
        self.ui._plan={'plan_id':'ready','target':{'exists':False}}
        self.ui.export_package()
        self.exporter.finish('3',{'revision':2,'package_size_bytes':1048576,'author_committed':True})
        self.assertEqual(self.ui.preview.snapshot['size_str'],'1.00 MiB')
        self.ui.fields['title'].setText('导出后继续编辑')
        self.ui.save()
        self.assertEqual(self.exporter.arguments['4']['expected_revision'],2)
        self.assertEqual(self.exporter.arguments['4']['info']['title'],'导出后继续编辑')

    def test_page_is_destroyed_before_profile_and_owner_retired(self):
        events=[]
        profile,page,view=QObject(),FakePage(),FakeWeb()
        lifetime=_BrowserLifetime(profile,page,view)
        self.assertIs(page.parent(),lifetime)
        self.assertIs(profile.parent(),lifetime)
        page.destroyed.connect(lambda:events.append('page'))
        profile.destroyed.connect(lambda:events.append('profile'))
        view.deleteLater()
        for _ in range(6):
            QCoreApplication.sendPostedEvents(None,QEvent.Type.DeferredDelete)
        self.assertEqual(events,['page','profile'])
        self.assertFalse(isValid(lifetime))

    def test_native_card_failure_keeps_form_enabled_and_terminal_code(self):
        self.load()
        page,view,label=FakePage(),FakeWeb(),QLabel()
        monitor=_PreviewStatus(label,view,page)
        page.renderProcessTerminated.emit('abnormal',49)
        view.loadFinished.emit(False)
        self.assertIn('49',label.text())
        self.assertIn('仍可编辑',label.text())
        self.assertTrue(self.ui.pages.isEnabled())
        monitor.deleteLater();page.deleteLater();view.deleteLater();label.deleteLater()

    def test_initial_splitter_balances_card_then_preserves_user_adjustment(self):
        self.load()
        self.ui.resize(1400,850)
        self.ui.show()
        self.app.processEvents()
        first=self.ui.splitter.sizes()
        self.assertTrue(self.ui._splitter_initialized)
        self.assertAlmostEqual(first[0]/sum(first),2/3,delta=.035)
        self.ui.splitter.setSizes([720,580])
        chosen=self.ui.splitter.sizes()
        chosen_ratio=chosen[0]/sum(chosen)
        self.ui.resize(1600,900)
        self.app.processEvents()
        resized=self.ui.splitter.sizes()
        self.assertAlmostEqual(resized[0]/sum(resized),chosen_ratio,delta=.035)
