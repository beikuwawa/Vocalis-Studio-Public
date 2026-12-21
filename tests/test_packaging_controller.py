"""Qt controller events with an inert existing-coordinator substitute."""
import os
import threading
import copy
import unittest
from pathlib import Path
from unittest.mock import Mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from PySide6.QtCore import QObject, Signal
from PySide6.QtWidgets import QApplication, QWidget

from voicepack_ui.packaging_controller import PackagingController


class View(QWidget):
    check_requested = Signal()
    distribution_requested = Signal()
    build_requested = Signal()
    debug_requested = Signal()
    asset_sync_requested = Signal()
    external_sources_requested = Signal()
    project_file_selected = Signal(str)
    platform_selected = Signal(str)
    open_path_requested = Signal(str)

    def __init__(self):
        super().__init__()
        self.busy, self.audit, self.fmod, self.status, self.confirmed = {}, {}, {}, '', None

    def set_audit(self, value): self.audit = value
    def set_distribution(self, value): self.distribution = value
    def set_fmod(self, value): self.fmod = value
    def set_busy(self, operation, value): self.busy[operation] = value
    def show_status(self, value): self.status = value
    def append_log(self, value): pass
    def confirm_distribution(self, value): self.confirmed = value; return True
    def confirm_asset_sync(self, value): self.confirmed = value; return True
    def confirm_external_sources(self, value): self.confirmed = value; return True


class Signals(QObject):
    finished = Signal(str, object, str)
    message = Signal(str, str)


class Exporter:
    def __init__(self):
        self.signals, self.pending, self.calls = Signals(), {}, []

    def start(self, arguments):
        identifier = str(len(self.calls))
        self.calls.append(arguments)
        self.pending[identifier] = threading.Event()
        return identifier


class PackagingControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        self.view, self.exporter = View(), Exporter()
        self.controller = PackagingController(self.view, exporter=self.exporter)
        self.controller.set_context(Path.cwd() / 'nonexistent-isolated-project',
            {'project_id': 'fixture', 'category': 'air', 'language': 'zh'})

    def tearDown(self):
        self.controller.deactivate()
        self.view.deleteLater()
        self.app.processEvents()

    def test_switch_clears_busy_and_rejects_old_result(self):
        self.controller._active = True
        self.controller.refresh()
        self.assertTrue(self.view.busy['check_products'])
        self.controller.set_context(Path.cwd() / 'different-isolated-project',
            {'project_id': 'second', 'category': 'land', 'language': 'zh'})
        self.assertFalse(self.view.busy['check_products'])
        self.assertTrue(self.exporter.pending['0'].is_set())
        self.exporter.signals.finished.emit('0', {'alignment_ok': True}, '')
        self.assertFalse(self.view.audit.get('alignment_ok'))

    def test_incomplete_scope_blocks_build_but_keeps_debug_independent(self):
        self.controller.audit = {'alignment_ok': False}
        self.controller.fmod = {'executable': 'configured.exe', 'project_path': 'selected.fspro',
            'can_debug': True, 'can_build': True}
        self.controller._update_fmod()
        self.assertFalse(self.view.fmod['can_build'])
        self.assertTrue(self.view.fmod['can_debug'])
        self.controller.build()
        self.assertFalse(self.exporter.calls)
        self.controller.open_debug()
        self.assertEqual(self.exporter.calls[-1]['operation'], 'open_fmod_debug')

    def test_confirm_uses_exact_preview_signature_and_external_adapter(self):
        plan = {'source_root': 'all', 'targets': [], 'already_satisfied': False}
        self.controller._start('preview_air_distribution', intent='confirm', language='zh')
        self.exporter.signals.finished.emit('0', {'ok': True, 'already_satisfied': False,
            'input_signature': 'frozen-plan', 'plan': plan}, '')
        self.assertEqual(self.view.confirmed, plan)
        call = self.exporter.calls[-1]
        self.assertEqual(call['operation'], 'distribute_air_exports')
        self.assertTrue(call['allow_external'])
        self.assertEqual(call['expected_input_signature'], 'frozen-plan')

    def test_failed_recheck_revokes_old_ready_build_state(self):
        self.controller.audit = {'alignment_ok': True}
        self.controller.distribution = {'already_satisfied': True}
        self.controller.fmod = {'can_build': True, 'can_debug': True}
        self.controller._start('check_products', config=self.controller.config)
        self.exporter.signals.finished.emit('0', None, 'isolated unreadable mapping')
        self.assertFalse(self.view.audit['alignment_ok'])
        self.assertFalse(self.view.fmod['can_build'])
        self.assertIn('unreadable', self.view.status)

    def test_exact_mapping_allows_single_build_and_cancel_without_separate_sync(self):
        self.controller.audit = {'alignment_ok': True, 'signature': 'saved-products'}
        self.controller.distribution = {'already_satisfied': True}
        self.controller.fmod = {'can_build': True, 'can_debug': True,
            'project_path': 'selected.fspro', 'platform': 'Desktop',
            'association': {'revision': 3}, 'asset_mapping': {'verified': False, 'can_synchronize': True}}
        self.controller._update_fmod()
        self.assertTrue(self.view.fmod['can_build'])
        self.assertTrue(self.view.fmod['can_sync'])
        self.controller.build()
        call = self.exporter.calls[-1]
        self.assertEqual(call['operation'], 'fmod_build')
        self.assertEqual(call['expected_association_revision'], 3)
        self.assertEqual(call['expected_signature'], 'saved-products')
        self.assertIsNone(self.view.confirmed)
        self.controller.cancel_build()
        self.assertTrue(self.exporter.pending['0'].is_set())
        self.assertEqual(len(self.exporter.calls), 1)

    def test_activation_checks_once_then_inspects_with_the_completed_audit(self):
        self.controller.monitor = Mock()
        self.controller.activate()
        self.assertEqual([call['operation'] for call in self.exporter.calls], ['check_products'])
        context = {'config': {'category': 'land', 'language': 'zh', 'project_id': 'fixture'},
                   'rows': [], 'settings': {}}
        audit = {'alignment_ok': True, 'language': 'zh', 'root': 'isolated-output',
                 'signature': 'saved-products', 'watch_paths': [], '_context': context}
        self.exporter.signals.finished.emit('0', audit, '')
        self.assertEqual([call['operation'] for call in self.exporter.calls], ['check_products', 'inspect_fmod'])
        self.assertEqual(self.exporter.calls[-1]['audit'], audit)

    def test_failed_sync_and_failed_inspection_never_preserve_success_state(self):
        self.controller._start('synchronize_fmod_assets')
        self.exporter.signals.finished.emit('0', {'status': 'failed', 'message': 'isolated restore complete'}, '')
        self.assertIn('未完成', self.view.status)
        self.controller.fmod = {'can_build': True, 'can_debug': True, '_backend_can_build': True,
                                'asset_mapping': {'verified': True}}
        self.controller._start('inspect_fmod')
        self.exporter.signals.finished.emit('1', None, 'isolated invalid association')
        self.assertFalse(self.view.fmod['can_build'])
        self.assertFalse(self.view.fmod['can_debug'])

    def test_external_conflict_receipt_is_saved_only_after_explicit_confirmation(self):
        self.controller.prepare_external_sources()
        result = {'ok': True, 'receipts': [{'trigger_id': 'exact', 'path': 'all/exact.wav'}],
                  'input_signature': 'external-source-proof'}
        self.exporter.signals.finished.emit('0', result, '')
        self.assertEqual(self.exporter.calls[-1]['operation'], 'accept_external_products')
        self.assertEqual(self.exporter.calls[-1]['expected_signature'], 'external-source-proof')

    def test_association_save_requires_a_loaded_revision(self):
        self.controller.associate_project('selected.fspro')
        self.assertFalse(self.exporter.calls)
        self.assertIn('先完成', self.view.status)
        self.controller.fmod = {'association': {'revision': 0}}
        self.controller.associate_project('selected.fspro')
        self.assertEqual(self.exporter.calls[-1]['expected_revision'], 0)

    def test_monitor_resets_for_authority_changes_but_not_file_fingerprints(self):
        class Monitor:
            def __init__(self): self.calls = []
            def set_context(self, *args): self.calls.append(copy.deepcopy(args))
            def stop(self): pass
        monitor = Monitor()
        self.controller.monitor = monitor
        self.controller._active = True
        context = {'settings': {}, 'rows': [{'item_id': 'same', 'filename': 'first.wav'}],
                   'config': {'category': 'land', 'language': 'zh', 'project_id': 'fixture'}}
        result = {'alignment_ok': False, 'language': 'zh', 'root': 'same-output',
                  'signature': 'file-fingerprint-one', '_context': context}
        for index in range(3):
            if index == 1:
                result['_context']['rows'][0]['filename'] = 'new-authoritative-name.wav'
            result['signature'] = 'file-fingerprint-' + str(index)
            identifier = self.controller._start('check_products', config=self.controller.config)
            self.exporter.signals.finished.emit(identifier, copy.deepcopy(result), '')
        self.assertEqual(len(monitor.calls), 2)


if __name__ == '__main__':
    unittest.main()
