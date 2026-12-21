import os
import tempfile
import time
import unittest
from unittest.mock import patch
from pathlib import Path

os.environ.setdefault('QT_QPA_PLATFORM','offscreen')
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication,QMessageBox
from voicepack_ui.project_store import ProjectStore,ProjectDraft
from voicepack_ui.project_migration_dialog import ProjectMigrationDialog


class MigrationDialogTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        root=Path(self.temp.name)
        self.source=ProjectStore(root/'recent.json').create_project(ProjectDraft(
            category='air',name='隔离测试',parent_dir=root,language='zh',speakers=['甲']), layout_version=1)

    def wait_done(self,dialog):
        until=time.monotonic()+10
        while dialog._checking and time.monotonic()<until:
            self.app.processEvents();time.sleep(.01)
        self.assertFalse(dialog._checking)

    def test_async_check_and_close_no_source_writes(self):
        before={p.relative_to(self.source):p.read_bytes() for p in self.source.rglob('*') if p.is_file()}
        ui=ProjectMigrationDialog(self.source);ui.show()
        ui._start();self.wait_done(ui)
        self.assertIsNotNone(ui.plan)
        self.assertIn('确认',ui.status.text())
        self.assertTrue(ui.execute.isEnabled())
        self.assertFalse(Path(ui.target.text()).exists())
        for width,height in ((640,480),(960,640)):
            ui.resize(width,height);self.app.processEvents()
            self.assertLessEqual(ui.check.geometry().right(),ui.width())
            self.assertLessEqual(ui.check.geometry().bottom(),ui.height())
        ui.close();self.app.processEvents()
        self.assertEqual(before,{p.relative_to(self.source):p.read_bytes() for p in self.source.rglob('*') if p.is_file()})

    def test_cancelled_check_does_not_show_late_result(self):
        ui=ProjectMigrationDialog(self.source);ui.show();ui._start();ui.reject()
        self.wait_done(ui)
        self.assertIsNone(ui.plan)

    def test_invalid_target_reports_failure_and_can_retry(self):
        ui=ProjectMigrationDialog(self.source)
        ui.target.setText(str(self.source));ui._start();self.wait_done(ui)
        self.assertIn('检查失败',ui.status.text())
        ui.target.setText(str(self.source.with_name('新位置')));ui._start();self.wait_done(ui)
        self.assertIsNotNone(ui.plan)
        ui.close()

    def test_confirmed_copy_and_rollback_use_async_existing_dialog(self):
        from voicepack_backend.project_access import assert_project_writable,ProjectBusyError
        ui=ProjectMigrationDialog(self.source);published=[]
        ui.migrated.connect(published.append)
        ui._start();self.wait_done(ui)
        with patch('voicepack_ui.project_migration_dialog.QMessageBox.question',return_value=QMessageBox.StandardButton.No):
            ui._execute()
        self.assertFalse(published)
        with patch('voicepack_ui.project_migration_dialog.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):
            ui._execute();self.wait_done(ui)
        self.assertEqual(len(published),1)
        result=published[0];target=Path(result['destination'])
        self.assertTrue((target/'project.json').is_file())
        with self.assertRaises(ProjectBusyError):assert_project_writable(self.source)
        ui.close()
        (target/'新成果.txt').write_text('保留',encoding='utf8')
        back=ProjectMigrationDialog(target);restored=[];back.migrated.connect(restored.append)
        with patch('voicepack_ui.project_migration_dialog.QFileDialog.getOpenFileName',return_value=(result['journal'],'')), \
             patch('voicepack_ui.project_migration_dialog.QMessageBox.question',return_value=QMessageBox.StandardButton.Yes):
            back._rollback();self.wait_done(back)
        self.assertEqual(len(restored),1)
        self.assertTrue(restored[0]['rollback'])
        self.assertEqual(restored[0]['destination'],str(self.source))
        assert_project_writable(self.source)
        self.assertEqual((target/'新成果.txt').read_text('utf8'),'保留')
        back.close()
