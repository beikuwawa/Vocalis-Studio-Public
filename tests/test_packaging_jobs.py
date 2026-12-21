"""Direct operation/guard checks using inert subprocess and I/O substitutes."""
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.air_distribution_rules import STANDARD_TRIGGER_IDS
from voicepack_ui.audio_processing_coordinator import _ExportWorker
from voicepack_ui.packaging_jobs import run_packaging_job


# Synthetic absolute identity only; no real FMOD project is read or built.
SELECTED_FSPRO = str(Path(__file__).resolve().parent / 'fixture-only' / 'selected.fspro')


class Emit:
    def __init__(self): self.values = []
    def emit(self, *args): self.values.append(args)


class Signals:
    def __init__(self):
        self.finished, self.message, self.progress = Emit(), Emit(), Emit()


class PackagingJobTests(unittest.TestCase):
    def test_exact_fmod_asset_projection_preserves_roles_and_radio_inventories(self):
        from voicepack_ui.packaging_jobs import _asset_products
        from voicepack_backend.land_display_groups import ADDITIONAL_FILENAMES
        root = Path('D:/isolated/output')
        extra = sorted(ADDITIONAL_FILENAMES)[0]
        rows = [dict(item_id='crew', section='crew', group_id='crew:chief_m', filename='crew_voice.wav'),
                dict(item_id='situation', section='situation', group_id='situation', filename='situation.wav'),
                dict(item_id='info', section='information', group_id='information', filename='info.wav'),
                dict(item_id='additional', section='information', group_id='information', filename=extra)]
        audit = {'_context': {'config': {'category': 'land'}, 'settings': {}, 'rows': rows},
                 'items': [dict(item_id=row['item_id'], expected_path=str(root / 'actual_route' / row['filename'])) for row in rows]}
        with patch('voicepack_backend.export_settings.resolve_export_root', return_value=root):
            actual_root, products = _asset_products(Path('D:/isolated/project'), audit)
        self.assertEqual(actual_root, root)
        targets = [item['asset_relative_path'] for item in products]
        self.assertEqual(len(targets), 11)  # 2 crew + 1 situation + 4 info + 4 additional
        self.assertEqual(len(set(targets)), 11)
        self.assertIn('dialogs_wt_tanks_2023/english_us/med/chief_m/crew_voice.wav', targets)
        self.assertIn('dialogs_wt_tanks_2023/english_us/high/chief_m/crew_voice.wav', targets)
        self.assertIn('dialogs_wopl/english/situation.wav', targets)
        for voice in range(1, 5):
            self.assertIn(f'dialogs_wopl/english/voice_messages/voice{voice}/info.wav', targets)
            self.assertIn(f'dialogs_wopl/english/voice_messages/voice{voice}/additional_01/{extra}', targets)
        self.assertTrue(all('actual_route' in item['expected_path'] for item in products))

    def test_air_projection_uses_only_reviewed_role_wavs(self):
        from voicepack_backend.packaging_jobs import _asset_products
        rows = [dict(trigger_id=key, filename=key + '.wav') for key in STANDARD_TRIGGER_IDS]
        air = {'_context': {'config': {'category': 'air', 'language': 'jp'}, 'settings': {}, 'rows': rows}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            expected = ['betty/vws_chaff_flare_low.wav', 'rita/extra.WAV', 'xiao906/vws_low_consumables.wav']
            for relative in expected:
                source = root / relative
                source.parent.mkdir()
                source.write_bytes(b'fixture audio')
            (root / 'rita/notes.txt').touch()
            (root / 'all').mkdir()
            (root / 'all/keep.wav').touch()
            with patch('voicepack_backend.export_settings.resolve_export_root', return_value=root), \
                    patch('voicepack_backend.export_settings.export_directory', return_value=root / 'all'):
                _root, products = _asset_products(root, air)
            self.assertEqual(len(products), 164)
            paths = {item['asset_relative_path']: Path(item['expected_path']) for item in products}
            for relative in [expected[0], expected[2], 'rita/vws_jammer_v2.wav']:
                self.assertEqual(paths['vws/' + relative], root / relative)
            self.assertNotIn('vws/rita/extra.WAV', paths)

    def test_invalid_rwr_mode_cannot_start_fmod_or_sync(self):
        for mode, reason in [('voice_only', '模式无效'), ('bad', '模式无效'),
                             (None, '模式无效'), (True, '模式无效')]:
            with self.subTest(mode=mode), patch(
                    'voicepack_backend.fmod.load_fmod_association',
                    side_effect=AssertionError('must reject before association/audit')):
                with self.assertRaisesRegex(ValueError, reason):
                    run_packaging_job('fmod_build', {'project_path': 'isolated', 'rwr_beep_mode': mode},
                                      threading.Event(), lambda *_: None)

    def test_build_uses_one_audit_then_sync_and_build_without_separate_confirmation(self):
        association = {'project_path': SELECTED_FSPRO, 'platform': 'Desktop', 'revision': 1}
        audit = {'alignment_ok': True, 'signature': 'frozen', '_context': {'config': {'category': 'land'}}}
        arguments = {'project_path': 'isolated', 'config': {'category': 'land'},
            'fmod_project': SELECTED_FSPRO, 'platform': 'Desktop', 'expected_association_revision': 1,
            'expected_signature': 'frozen'}
        mapping = {'verified': False, 'can_synchronize': True}
        with patch('voicepack_ui.packaging_jobs._settings', return_value={'fmod_executable': 'configured.exe'}), \
                patch('voicepack_ui.packaging_jobs._audit', return_value=audit) as check, \
                patch('voicepack_backend.fmod.load_fmod_association', return_value=association), \
                patch('voicepack_backend.fmod.prepare_build', return_value={'argv': ['configured.exe', '-build'], 'cwd': 'engine'}) as prepare, \
                patch('voicepack_ui.packaging_jobs._product_assets', return_value=mapping) as assets, \
                patch('voicepack_backend.project_paths.processing_path', return_value=Path('isolated/logs')), \
                patch('voicepack_backend.fmod.execute_synchronized_build', return_value={'status': 'succeeded'}) as build:
            result = run_packaging_job('fmod_build', arguments, threading.Event(), lambda *_: None)
        self.assertEqual(result['status'], 'succeeded')
        check.assert_called_once()
        prepare.assert_called_once()
        assets.assert_called_once()
        self.assertIs(assets.call_args.args[3], audit)
        self.assertIs(build.call_args.args[1], mapping)
        self.assertTrue(callable(build.call_args.kwargs['cancelled']))

    def test_fmod_inspection_consumes_completed_audit_without_rescanning_products(self):
        association = {'project_path': SELECTED_FSPRO, 'platform': '', 'revision': 1}
        audit = {'alignment_ok': True, 'signature': 'frozen', '_context': {'config': {'category': 'land'}}}
        with patch('voicepack_ui.packaging_jobs._settings', return_value={'fmod_executable': 'configured.exe'}), \
                patch('voicepack_backend.fmod.load_fmod_association', return_value=association), \
                patch('voicepack_backend.fmod.inspect_fmod', return_value={'can_build': True}), \
                patch('voicepack_ui.packaging_jobs._audit', side_effect=AssertionError('duplicate audit')), \
                patch('voicepack_ui.packaging_jobs._product_assets', return_value={'verified': False}) as assets:
            result = run_packaging_job('inspect_fmod', {'project_path': 'isolated', 'audit': audit},
                                       threading.Event(), lambda *_: None)
        self.assertEqual(result['association'], association)
        self.assertIs(assets.call_args.args[3], audit)
    def test_readonly_audit_uses_existing_worker_without_project_write_lease(self):
        signals = Signals()
        worker = _ExportWorker('fixture', {'operation': 'check_products', 'project_path': 'fixture'},
                               signals, threading.Event())
        with patch('voicepack_backend.project_access.project_write_scope', side_effect=AssertionError('write lease')), \
                patch('voicepack_ui.packaging_jobs.run_packaging_job', return_value={'alignment_ok': False}) as operation:
            worker.run()
        self.assertEqual(operation.call_args.args[0], 'check_products')
        self.assertEqual(signals.finished.values[-1][2], '')
        self.assertFalse(signals.finished.values[-1][1]['alignment_ok'])

    def test_association_changed_during_audit_blocks_before_build_prepare(self):
        before = {'project_path': SELECTED_FSPRO, 'platform': 'Desktop', 'revision': 1}
        changed = dict(before, revision=2)
        arguments = {'project_path': 'isolated', 'config': {'category': 'land'},
            'fmod_project': SELECTED_FSPRO, 'platform': 'Desktop', 'expected_association_revision': 1,
            'expected_signature': 'frozen'}
        audit = {'alignment_ok': True, 'signature': 'frozen', '_context': {'config': {'category': 'land'}}}
        with patch('voicepack_ui.packaging_jobs._settings', return_value={'fmod_executable': 'configured.exe'}), \
                patch('voicepack_ui.packaging_jobs._audit', return_value=audit), \
                patch('voicepack_backend.fmod.load_fmod_association', side_effect=[before, changed]), \
                patch('voicepack_backend.fmod.prepare_build', side_effect=AssertionError('must not prepare')):
            with self.assertRaisesRegex(ValueError, '已改变'):
                run_packaging_job('fmod_build', arguments, threading.Event(), lambda *_: None)

    def test_unknown_asset_mapping_blocks_before_process_execution(self):
        association = {'project_path': SELECTED_FSPRO, 'platform': 'Desktop', 'revision': 1}
        arguments = {'project_path': 'isolated', 'config': {'category': 'land'},
            'fmod_project': SELECTED_FSPRO, 'platform': 'Desktop', 'expected_association_revision': 1,
            'expected_signature': 'frozen'}
        audit = {'alignment_ok': True, 'signature': 'frozen', '_context': {'config': {'category': 'land'}}}
        with patch('voicepack_ui.packaging_jobs._settings', return_value={'fmod_executable': 'configured.exe'}), \
                patch('voicepack_ui.packaging_jobs._audit', return_value=audit), \
                patch('voicepack_backend.fmod.load_fmod_association', return_value=association), \
                patch('voicepack_backend.fmod.prepare_build', return_value={}), \
                patch('voicepack_ui.packaging_jobs._product_assets', return_value={'verified': False}), \
                patch('voicepack_backend.fmod.execute_build', side_effect=AssertionError('must not launch')):
            with self.assertRaisesRegex(ValueError, '尚未核实'):
                run_packaging_job('fmod_build', arguments, threading.Event(), lambda *_: None)

    def test_uninitialized_production_preserves_loaded_association_revision(self):
        association = {'project_path': SELECTED_FSPRO, 'platform': '', 'revision': 0}
        with patch('voicepack_ui.packaging_jobs._settings', return_value={'fmod_executable': 'configured.exe'}), \
                patch('voicepack_backend.fmod.load_fmod_association', return_value=association), \
                patch('voicepack_backend.fmod.inspect_fmod', return_value={'can_build': True, 'can_debug': True}), \
                patch('voicepack_ui.packaging_jobs._product_assets', side_effect=ValueError('uninitialized')):
            result = run_packaging_job('inspect_fmod', {'project_path': 'isolated'}, threading.Event(), lambda *_: None)
        self.assertEqual(result['association']['revision'], 0)
        self.assertFalse(result['asset_mapping']['verified'])

    def test_missing_role_folder_has_a_clear_error(self):
        from voicepack_ui.packaging_jobs import _asset_products
        rows = [dict(trigger_id=key, filename=key + '.wav') for key in STANDARD_TRIGGER_IDS]
        audit = {'_context': {'config': {'category': 'air', 'language': 'zh'}, 'rows': rows, 'settings': {}}}
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            (root / 'betty').mkdir()
            (root / 'rita').mkdir()
            with patch('voicepack_backend.export_settings.resolve_export_root', return_value=root), \
                    patch('voicepack_backend.export_settings.export_directory', return_value=root / 'all'):
                with self.assertRaisesRegex(FileNotFoundError, 'xiao906'):
                    _asset_products(root, audit)
