"""Migration completion survives an ancillary lost/unreadable source."""
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtWidgets import QApplication, QMessageBox
from voicepack_ui.project_migration_dialog import ProjectMigrationDialog
from voicepack_ui.project_store import ProjectStore, ProjectDraft


class MigrationCompletionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='migration completion ')
        self.addCleanup(self.temp.cleanup)
        root = Path(self.temp.name)
        self.source = ProjectStore(root / 'recent.json').create_project(ProjectDraft(
            category='air', name='原项目', parent_dir=root, language='zh', speakers=['甲']), layout_version=1)
        self.ui = ProjectMigrationDialog(self.source)
        self.addCleanup(self.ui.close)
        self.results = []
        self.ui.migrated.connect(self.results.append)

    def lose_source(self):
        self.source.rename(self.source.with_name('保留的原项目'))

    def assert_source_actions_disabled(self):
        for control in (self.ui.target, self.ui.choose, self.ui.check, self.ui.compact, self.ui.execute):
            self.assertFalse(control.isEnabled())
            self.assertIn('不可读取', control.toolTip())
        self.assertTrue(self.ui.resume.isEnabled())
        self.assertTrue(self.ui.rollback.isEnabled())
        self.assertFalse(self.ui._checking)
        self.assertFalse(self.ui._executing)

    def test_execution_original_error_survives_missing_source(self):
        self.ui._executing = self.ui._checking = True
        self.ui.plan = {'existing': 'retained'}
        self.lose_source()
        self.ui._completed(None, '原始复制失败')
        self.assertIn('原始复制失败', self.ui.status.text())
        self.assertEqual(self.ui.plan, {'existing': 'retained'})
        self.assertEqual(self.results, [])
        self.assert_source_actions_disabled()

    def test_completed_publication_survives_missing_source(self):
        self.ui._executing = self.ui._checking = True
        self.lose_source()
        result = {'destination': str(self.source.parent / '已发布位置'), 'project_id': 'kept'}
        self.ui._completed(result, '')
        self.assertEqual(self.results, [result])
        self.assertIn('校验与发布完成', self.ui.status.text())
        self.assert_source_actions_disabled()

    def test_check_error_survives_malformed_source_descriptor(self):
        (self.source / 'project.json').write_text('{broken', encoding='utf-8')
        self.ui._checking = True
        self.ui._completed(None, '原始预检失败')
        self.assertIn('检查失败', self.ui.status.text())
        self.assertIn('原始预检失败', self.ui.status.text())
        self.assert_source_actions_disabled()

    def test_cancel_preserves_status_when_source_disappears(self):
        self.ui.status.setText('保留原取消提示')
        self.ui.stop.set()
        self.ui._checking = True
        self.lose_source()
        self.ui._completed(None, '')
        self.assertEqual(self.ui.status.text(), '保留原取消提示')
        self.assert_source_actions_disabled()

    def test_rollback_review_is_not_skipped_when_source_disappears(self):
        self.lose_source()
        result = {'rollback_review': True, 'source': str(self.source), 'journal': 'unused',
                  'difference': {'added': ['新成果.wav'], 'changed': [], 'missing': []}}
        with patch('voicepack_ui.project_migration_dialog.QMessageBox.question',
                   return_value=QMessageBox.StandardButton.No) as question:
            self.ui._completed(result, '')
        question.assert_called_once()
        self.assertIn('新成果.wav', self.ui.report.toPlainText())
        self.assertEqual(self.results, [])
        self.assert_source_actions_disabled()

    def test_plan_report_retained_but_cannot_execute_when_source_unreadable(self):
        result = {'diagnostics': [], 'file_count': 0, 'total_bytes': 0, 'project_id': 'kept',
                  'destination': str(self.source.parent / '新位置'), 'files': []}
        with patch('voicepack_ui.project_migration_dialog.read_project_descriptor',
                   side_effect=PermissionError('injected source permission failure')):
            self.ui._completed(result, '')
        self.assertIs(self.ui.plan, result)
        self.assertIn('kept', self.ui.report.toPlainText())
        self.assertIn('不可读取', self.ui.status.text())
        self.assert_source_actions_disabled()
