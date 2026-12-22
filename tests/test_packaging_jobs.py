"""Direct operation/guard checks using inert subprocess and I/O substitutes."""
from contextlib import nullcontext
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
STUDIO_EXE = str(Path(SELECTED_FSPRO).with_name('FMOD Studio.exe'))


class Emit:
    def __init__(self): self.values = []
    def emit(self, *args): self.values.append(args)


class Signals:
    def __init__(self):
        self.finished, self.message, self.progress = Emit(), Emit(), Emit()


class PackagingJobTests(unittest.TestCase):
    def test_exact_fmod_asset_projection_preserves_roles_and_radio_inventories(self):
        import wave
        from voicepack_backend import land_fmod_assets as land
        from voicepack_backend.land_display_groups import ADDITIONAL_FILENAMES
        from voicepack_backend.storage import write_json

        extra = sorted(ADDITIONAL_FILENAMES)[0]
        situation = 'pilot_capture_gm_ally_v1.wav'  # Must be a real situation slot.
        rows = [dict(item_id='crew', section='crew', group_id='crew:chief_m', filename='crew_voice.wav'),
                dict(item_id='situation', section='situation', group_id='situation', filename=situation),
                dict(item_id='info', section='information', group_id='information', filename='info.wav'),
                dict(item_id='additional', section='information', group_id='information', filename=extra)]
        items = {row['item_id']: row for row in rows}
        config = dict(schema_version=2, layout_version=2, storage_profile='compact-v1',
                      project_id='land-plan', category='land', workflow='tools', language='zh', speakers=[])
        store = dict(project_id=config['project_id'], initialized=True, items=items, order=list(items))
        with tempfile.TemporaryDirectory() as temp:
            project = Path(temp).resolve() / 'project'
            write_json(project / 'info/project.json', config)
            assets = project.parent / 'engine' / 'Assets'
            assets.mkdir(parents=True)
            info = {'project_path': str(assets.parent / 'sounds.fspro'), 'asset_mapping': {'assets_root': str(assets)}}
            root = project / '导出成品' / 'actual_route'
            root.mkdir(parents=True)
            routes = {key: (root / row['filename'],) for key, row in items.items()}
            for (source,) in routes.values():
                with wave.open(str(source), 'wb') as wav:
                    wav.setparams((1, 2, 48000, 0, 'NONE', 'not compressed'))
                    wav.writeframes(bytes(160))

            expected = {Path(f'dialogs_wt_tanks_2023/english_us/{level}/chief_m/crew_voice.wav'): root / 'crew_voice.wav'
                        for level in ('med', 'high')}
            expected[Path('dialogs_wopl/english') / situation] = root / situation
            for voice in range(1, 5):
                folder = Path(f'dialogs_wopl/english/voice_messages/voice{voice}')
                expected[folder / 'info.wav'] = root / 'info.wav'
                expected[folder / 'additional_01' / extra] = root / extra

            # Exact Audio Table destinations are copied even without a static event key.
            keys = [path for path in expected if path.name != extra]
            with patch.object(land, 'load_land_store', return_value=store), \
                    patch.object(land, 'land_export_path_candidates', return_value=routes):
                plan = land.plan_land_assets(project, config, info, programmer_keys=keys)
            self.assertEqual(plan['assets_root'], assets)
            self.assertEqual(len(plan['copies']), 11)
            self.assertEqual(len(dict(plan['copies'])), 11)
            self.assertEqual(dict(plan['copies']), expected)
            self.assertEqual(plan['matched_count'], 7)
            self.assertCountEqual(plan['unmapped_sources'], [(p, s) for p, s in expected.items() if p.name == extra])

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

    def _air_build(self, mapping, *, change_during_audit=False):
        from voicepack_backend import fmod
        association = {'project_path': SELECTED_FSPRO, 'platform': 'Desktop', 'revision': 1}
        config = {'category': 'air', 'language': 'jp'}
        audit = {'alignment_ok': True, 'signature': 'frozen', '_context': {'config': config}}
        arguments = {'project_path': 'isolated', 'config': config,
                     'fmod_project': SELECTED_FSPRO, 'platform': 'Desktop', 'expected_association_revision': 1,
                     'fmod_executable': STUDIO_EXE,
                     'fmod_selection': fmod.resolve_fmod_selection(association, {}), 'expected_signature': 'frozen'}
        plan = {'project_path': SELECTED_FSPRO, 'can_build': True, 'version': '2.02.26'}
        ready = {'argv': ['studio', '-build'], 'cwd': 'copy'}
        staged = dict(mapping)
        current = association

        def checked(*args):
            nonlocal current
            if change_during_audit:
                current = dict(association, revision=2)
            return audit

        with patch('voicepack_backend.packaging_jobs._settings', return_value={}), \
                patch.object(fmod, 'load_fmod_association', side_effect=lambda _: current), \
                patch('voicepack_backend.packaging_jobs._audit', side_effect=checked) as check, \
                patch('voicepack_backend.packaging_jobs._distribution_for_fmod',
                      return_value={'ok': True, 'already_satisfied': True}), \
                patch.object(fmod, 'prepare_build', return_value=plan) as prepare, \
                patch('voicepack_backend.rwr_eagle.preflight', return_value={}), \
                patch('voicepack_backend.fmod_asset_index.ensure_asset_index', return_value={}), \
                patch('voicepack_backend.packaging_jobs._product_assets', return_value=mapping) as assets, \
                patch('voicepack_backend.project_paths.processing_path', return_value=Path('isolated/logs')), \
                patch('voicepack_backend.fmod_air_copy.working_copy', return_value=nullcontext((ready, staged))) as copy, \
                patch.object(fmod, 'execute_synchronized_build', return_value={'status': 'succeeded'}) as build:
            self.addCleanup(check.assert_called_once)
            if change_during_audit:
                self.addCleanup(prepare.assert_not_called)
                self.addCleanup(assets.assert_not_called)
            else:
                self.addCleanup(prepare.assert_called_once)
                self.addCleanup(assets.assert_called_once)
            if change_during_audit or not (mapping.get('verified') or mapping.get('can_synchronize')):
                self.addCleanup(copy.assert_not_called)
                self.addCleanup(build.assert_not_called)
            result = run_packaging_job('fmod_build', arguments, threading.Event(), lambda *_: None)
        self.assertIs(assets.call_args.args[3], audit)
        copy.assert_called_once()
        self.assertIs(copy.call_args.args[1], mapping)
        build.assert_called_once()
        self.assertIs(build.call_args.args[1], staged)
        self.assertTrue(callable(build.call_args.kwargs['cancelled']))
        return result

    def test_build_uses_one_audit_then_sync_and_build_without_separate_confirmation(self):
        result = self._air_build({'verified': False, 'can_synchronize': True})
        self.assertEqual(result['status'], 'succeeded')

    def test_fmod_inspection_consumes_completed_audit_without_rescanning_products(self):
        association = {'project_path': SELECTED_FSPRO, 'platform': '', 'revision': 1}
        config = {'category': 'air', 'language': 'jp'}
        audit = {'alignment_ok': True, 'signature': 'frozen', '_context': {'config': config}}
        arguments = {'project_path': 'isolated', 'config': config, 'audit': audit}
        inspection = {'project_path': SELECTED_FSPRO, 'project_error': '', 'version': '2.02.26',
                      'can_build': True, 'can_debug': True}
        with patch('voicepack_ui.packaging_jobs._settings', return_value={'fmod_executable': STUDIO_EXE}), \
                patch('voicepack_backend.fmod.load_fmod_association', return_value=association), \
                patch('voicepack_backend.fmod.inspect_fmod', return_value=inspection), \
                patch('voicepack_backend.rwr_eagle.preflight', return_value={}), \
                patch('voicepack_backend.fmod_asset_index.ensure_asset_index', return_value={}), \
                patch('voicepack_ui.packaging_jobs._audit', side_effect=AssertionError('duplicate audit')), \
                patch('voicepack_ui.packaging_jobs._product_assets', return_value={'verified': False}) as assets:
            result = run_packaging_job('inspect_fmod', arguments, threading.Event(), lambda *_: None)
        self.assertEqual(result['association'], association)
        assets.assert_called_once()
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
        with self.assertRaisesRegex(ValueError, '已改变'):
            self._air_build({'verified': True}, change_during_audit=True)

    def test_land_rejects_new_association_before_sync_with_and_without_missing_prompt(self):
        from voicepack_backend import fmod
        from voicepack_backend.storage import write_json

        for prompt in (True, False):
            with self.subTest(prompt=prompt), tempfile.TemporaryDirectory() as temp:
                project = Path(temp).resolve()
                config = {'schema_version': 1, 'project_id': 'land-build', 'category': 'land',
                          'workflow': 'tools', 'language': 'zh', 'speakers': []}
                write_json(project / 'project.json', config)
                original = fmod.save_fmod_association(project, SELECTED_FSPRO, 'Desktop', expected_revision=0)
                args = {'project_path': str(project), 'config': config,
                        'fmod_selection': fmod.resolve_fmod_selection(original, {}),
                        'fmod_executable': str(project / 'FMOD Studio.exe')}
                stages = []

                def change():
                    # Even re-selecting the same path at a new revision invalidates the old plan.
                    fmod.save_fmod_association(project, SELECTED_FSPRO, 'Desktop',
                                               expected_revision=original['revision'])

                def choose(count):
                    self.assertTrue(prompt)
                    self.assertEqual(count, 1)
                    change()
                    return 'empty'

                def plan(*args, **kwargs):
                    if not prompt:
                        change()
                    return dict(assets_root=project / 'Assets', key_count=1, matched_count=int(not prompt),
                                missing=[Path('missing.wav')] if prompt else [], copies=[],
                                unmapped_source_count=0, ambiguous_source_count=0,
                                unmapped_sources=[], ambiguous_sources=[])

                with patch('voicepack_backend.packaging_jobs._settings', return_value={}), \
                        patch.object(fmod, 'inspect_fmod', return_value={'can_build': True, 'output_paths': []}), \
                        patch('voicepack_backend.fmod_asset_index.ensure_asset_index', return_value={}), \
                        patch('voicepack_backend.land_fmod_assets.plan_land_assets', side_effect=plan) as planned, \
                        patch('voicepack_backend.land_fmod_assets.apply_land_assets',
                              side_effect=AssertionError('must not write assets')), \
                        patch.object(fmod, 'execute_build', side_effect=AssertionError('must not launch')):
                    result = run_packaging_job('fmod_build', args, threading.Event(), lambda *_: None,
                                               stage=stages.append, choose_land_missing=choose)
                planned.assert_called_once()
                self.assertEqual(result['status'], 'failed')
                self.assertIn('已改变', result['message'])
                self.assertEqual(stages, ['audit'])

    def test_unknown_asset_mapping_blocks_before_process_execution(self):
        with self.assertRaisesRegex(ValueError, '尚未核实'):
            self._air_build({'verified': False, 'can_synchronize': False})

    def test_uninitialized_production_preserves_loaded_association_revision(self):
        association = {'project_path': '', 'platform': '', 'revision': 0}
        config = {'category': 'air', 'language': 'jp'}
        arguments = {'project_path': 'isolated', 'config': config, 'audit': {'_context': {'config': config}}}
        inspection = {'project_path': SELECTED_FSPRO, 'project_error': '', 'version': '2.02.26',
                      'can_build': True, 'can_debug': True}
        settings = {'fmod_executable': STUDIO_EXE, 'fmod_project': SELECTED_FSPRO}
        with patch('voicepack_ui.packaging_jobs._settings', return_value=settings), \
                patch('voicepack_backend.fmod.load_fmod_association', return_value=association), \
                patch('voicepack_backend.fmod.inspect_fmod', return_value=inspection), \
                patch('voicepack_backend.rwr_eagle.preflight', return_value={}), \
                patch('voicepack_backend.fmod_asset_index.ensure_asset_index', return_value={}), \
                patch('voicepack_ui.packaging_jobs._audit', side_effect=AssertionError('duplicate audit')), \
                patch('voicepack_ui.packaging_jobs._product_assets', side_effect=ValueError('uninitialized')) as assets:
            result = run_packaging_job('inspect_fmod', arguments, threading.Event(), lambda *_: None)
        assets.assert_called_once()
        self.assertEqual(result['association']['revision'], 0)
        self.assertEqual(result['selection']['project_path'], SELECTED_FSPRO)
        self.assertFalse(result['asset_mapping']['verified'])
        self.assertIn('uninitialized', result['asset_mapping']['message'])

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
