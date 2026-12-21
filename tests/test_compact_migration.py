"""Real small filesystem migration fixtures; no user files, models, or DSP."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend.compact_migration import plan_compact, execute_compact_migration, MARKER
from voicepack_backend.project_migration import MigrationError, MigrationCancelled
from voicepack_backend.project_paths import RECORDS, project_descriptor_path, speaker_path, project_record
from voicepack_backend.project_relocation import resolve_project_path, relocation_proof
from voicepack_backend.storage import write_json, read_json, file_hash
from voicepack_backend.project_access import project_write_scope, ProjectBusyError, assert_project_writable


class CompactMigrationTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix='compact migration 中文 ')
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name) / '原项目'
        self.root.mkdir()
        self.config = {'schema_version': 2, 'layout_version': 2, 'project_id': 'p1', 'name': '项目',
            'category': 'air', 'language': 'zh', 'speakers': [{'id': 's1', 'name': '银狼'}],
            'resources': {name: '项目内部/%s/%s' % (part, name) for name, part in RECORDS.items()}}
        write_json(self.root / 'project.json', self.config)
        self.reference = speaker_path(self.root, 's1', 'reference') / 'audio' / '原参考.wav'
        self.reference.parent.mkdir(parents=True)
        self.reference.write_bytes(b'original source bytes')
        self.model = speaker_path(self.root, 's1', 'models') / 'GPT/v4/task12345678/vp_UUID-e20.ckpt'
        self.model.parent.mkdir(parents=True)
        self.model.write_bytes(b'small model identity fixture, not actual model')
        write_json(speaker_path(self.root, 's1', 'models') / 'index.json', {'records': [{
            'project_id': 'p1', 'speaker_id': 's1', 'task_id': 'task12345678', 'kind': 'gpt_train',
            'gsv_version': 'v4', 'verified_loadable': True, 'path': str(self.model),
            'sha256': file_hash(self.model), 'final': True, 'epoch': 20}]})
        self.request = self.root / '项目内部/任务与处理记录/s1/tasks/task1/request.json'
        write_json(self.request, {'project_id': 'p1', 'speaker_id': 's1', 'project_path': str(self.root),
            'task_id': 'task1', 'inputs': {'ref_audio_path': str(self.reference)}})
        self.original = {path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob('*') if path.is_file()}

    def test_inplace_unique_descriptor_readable_model_and_exact_backup(self):
        plan = plan_compact(self.root)
        self.assertEqual([], [row for row in plan['diagnostics'] if row['blocking']])
        model = next(row for row in plan['files'] if row['role'] == 'trained_export')
        self.assertTrue(model['destination'].endswith('GPT/v4/rtask1234/银狼.ckpt'))
        old_request = self.request.read_bytes()
        with patch('voicepack_backend.audio_processing.process_audio', side_effect=AssertionError('DSP')):
            result = execute_compact_migration(plan)
        self.assertEqual(result['destination'], str(self.root))
        self.assertEqual(project_descriptor_path(self.root), self.root / 'info/project.json')
        self.assertFalse((self.root / 'project.json').exists())
        self.assertEqual({path.name for path in (self.root / '导出成品').iterdir()},
                         {'all', 'betty', 'rita', 'xiao906'})
        backup = Path(result['backup'])
        self.assertEqual(self.original, {name: (backup / name).read_bytes() for name in self.original})
        self.assertEqual(self.request.read_bytes(), old_request)
        self.assertEqual(resolve_project_path(self.root, self.model), self.root / model['destination'])
        self.assertEqual(resolve_project_path(self.root, self.reference), self.root / '模型/银狼/参考音频/audio/原参考.wav')
        self.assertEqual(read_json(self.root / 'info/project.json')['project_id'], 'p1')
        self.assertEqual(read_json(self.root / 'info/project.json')['speakers'][0]['id'], 's1')
        assert_project_writable(self.root)

    def test_cancel_preserves_source_and_resume_recopies_residual(self):
        plan = plan_compact(self.root)
        stop = []
        with self.assertRaises(MigrationCancelled):
            execute_compact_migration(plan, cancelled=lambda: bool(stop), progress=lambda event: stop.append(event))
        self.assertEqual(self.original, {name: (self.root / name).read_bytes() for name in self.original})
        assert_project_writable(self.root)
        result = execute_compact_migration(plan, resume=True)
        self.assertEqual(result['status'], 'published_index_pending')
        self.assertTrue(Path(result['backup']).is_dir())

    def test_active_task_and_plan_tamper_refuse_before_copy(self):
        state = self.request.with_name('state.json')
        write_json(state, {'status': 'running', 'request': {'project_id': 'p1'}})
        plan = plan_compact(self.root)
        with self.assertRaisesRegex(MigrationError, '活动任务'):
            execute_compact_migration(plan)
        self.assertFalse(Path(plan['stage_path']).exists())
        state.unlink()
        plan = plan_compact(self.root)
        plan['files'][0]['destination'] = '../unsafe'
        with self.assertRaisesRegex(MigrationError, '清单已改变'):
            execute_compact_migration(plan)

    def test_source_change_or_lease_blocks_and_does_not_create_backup(self):
        plan = plan_compact(self.root)
        self.reference.write_bytes(b'changed')
        with self.assertRaisesRegex(MigrationError, '修订'):
            execute_compact_migration(plan)
        self.assertFalse(Path(plan['backup']).exists())
        plan = plan_compact(self.root)
        with project_write_scope(self.root):
            with self.assertRaises(ProjectBusyError):
                execute_compact_migration(plan)

    def test_target_hash_once_and_no_source_large_hash_reread(self):
        from voicepack_backend import compact_migration as module
        counts = []
        real = module.file_hash
        def counted(path):
            counts.append(Path(path))
            return real(path)
        with patch.object(module, 'file_hash', side_effect=counted):
            result = execute_compact_migration(plan_compact(self.root))
        self.assertNotIn(self.model, counts)
        model_parts = [path for path in counts if path.name.endswith('.ckpt.compact-part')]
        self.assertEqual(1, len(model_parts))
        self.assertTrue(Path(result['backup']).exists())

    def test_publish_rename_failure_restores_original_root(self):
        from voicepack_backend import compact_migration as module
        plan = plan_compact(self.root)
        real = module.os.rename
        def rename(source, target):
            if Path(source) == Path(plan['stage_path']) / 'files':
                raise PermissionError('injected occupied target')
            return real(source, target)
        with patch.object(module.os, 'rename', side_effect=rename):
            with self.assertRaises(PermissionError):
                execute_compact_migration(plan)
        self.assertEqual(self.original, {name: (self.root / name).read_bytes() for name in self.original})
        assert_project_writable(self.root)
        self.assertFalse(Path(plan['backup']).exists())

    def test_changed_verified_target_or_unplanned_stage_file_refuses_publication(self):
        for contaminate in ('changed', 'extra'):
            plan = plan_compact(self.root)
            touched = []
            def progress(event):
                if touched or event.get('stage') != 'copying':
                    return
                touched.append(True)
                stage = Path(plan['stage_path']) / 'files'
                if contaminate == 'changed':
                    first = plan['files'][0]
                    (stage / first['destination']).write_bytes(b'changed after independent validation')
                else:
                    (stage / 'not-in-plan.bin').write_bytes(b'unknown')
            with self.assertRaisesRegex(MigrationError, '暂存'):
                execute_compact_migration(plan, progress=progress)
            self.assertFalse(Path(plan['backup']).exists())
            self.assertEqual(self.original, {name: (self.root / name).read_bytes() for name in self.original})

    def test_published_receipt_failure_reports_published_and_recovers(self):
        from voicepack_backend import compact_migration as module
        from voicepack_backend.project_migration import recover_published_migration
        real = module._save_journal
        def save(path, value):
            if value.get('status') == 'published_index_pending':
                raise PermissionError('injected receipt write failure')
            return real(path, value)
        with patch.object(module, '_save_journal', side_effect=save):
            result = execute_compact_migration(plan_compact(self.root))
        self.assertEqual(result['status'], 'published_index_pending')
        self.assertIn('warning', result)
        self.assertTrue((self.root / 'info/project.json').is_file())
        self.assertEqual(recover_published_migration(result['journal'])['project_id'], 'p1')

    def test_interruption_between_directory_renames_can_restore_original(self):
        from voicepack_backend.compact_migration import recover_compact_migration
        plan = plan_compact(self.root)
        result = execute_compact_migration(plan)
        # Recreate the on-disk state of power loss after old-root rename but
        # before new-root publication, preserving both complete trees.
        stage = Path(plan['stage_path'])
        self.root.rename(stage / 'files')
        journal = read_json(result['journal'])
        journal['status'] = 'ready_to_publish'
        write_json(result['journal'], journal)
        recovered = recover_compact_migration(result['journal'])
        self.assertTrue(recovered['recovered_original'])
        self.assertTrue((stage / 'files/info/project.json').is_file())
        self.assertEqual(self.original, {name: (self.root / name).read_bytes() for name in self.original})
        assert_project_writable(self.root)

    def test_rollback_requires_ack_and_preserves_entire_newer_project(self):
        from voicepack_backend.project_migration import restore_original, rollback_difference
        result = execute_compact_migration(plan_compact(self.root))
        (self.root / '新增成果.txt').write_text('保留', encoding='utf-8')
        self.assertIn('新增成果.txt', rollback_difference(result['journal'])['added'])
        with self.assertRaisesRegex(MigrationError, '新增'):
            restore_original(result['journal'])
        restored = restore_original(result['journal'], acknowledged_new_data=True)
        self.assertEqual((Path(restored['retained']) / '新增成果.txt').read_text('utf-8'), '保留')
        self.assertEqual(self.original, {name: (self.root / name).read_bytes() for name in self.original})
        assert_project_writable(self.root)

    def test_previous_origin_targets_are_composed_into_current_targets(self):
        older = self.root.parent / '先前原项目'
        relative = self.reference.relative_to(self.root).as_posix()
        proof_path = self.root / '项目内部/迁移记录/old/relocation.json'
        proof = {'schema_version': 1, 'project_id': 'p1', 'source_root': str(older),
            'destination_root': str(self.root), 'files': {'speakers/s1/reference_cards/a.wav': {
                'destination': relative, 'sha256': file_hash(self.reference), 'size': self.reference.stat().st_size}},
            'directories': {'.': '.'}}
        write_json(proof_path, proof)
        config = read_json(project_descriptor_path(self.root))
        config.update(relocation_proof=proof_path.relative_to(self.root).as_posix(),
            relocation_proof_sha256=file_hash(proof_path))
        write_json(project_descriptor_path(self.root), config)
        execute_compact_migration(plan_compact(self.root))
        new = relocation_proof(self.root)
        entry = new['origins'][0]['files']['speakers/s1/reference_cards/a.wav']
        self.assertEqual(entry['destination'], '模型/银狼/参考音频/audio/原参考.wav')
        self.assertEqual(resolve_project_path(self.root, older / 'speakers/s1/reference_cards/a.wav'),
            self.root / entry['destination'])

    def test_real_pcm_land_track_migration_clip_and_publish_without_new_dsp(self):
        from voicepack_backend.tool_paths import get_tool_paths
        ffmpeg = get_tool_paths().export_ffmpeg
        if not ffmpeg.is_file():
            self.skipTest('No deployed export FFmpeg; no substitute acoustic pass')
        from voicepack_backend import land_voicepack as land
        from voicepack_backend.audio_preparation import prepare_audio_items
        from voicepack_backend.audio_tracks import get_track, commit_track_edit, publish_track_items
        from voicepack_backend.export_settings import export_defaults, land_export_directory
        from tests.test_land_audio import wav
        self.config['category'] = 'land'
        write_json(self.root / 'project.json', self.config)
        store = land.ensure_land_store(self.root, 'p1')
        slot = store['order'][0]
        source = wav(self.root.parent / '外部PCM.wav', seconds=.5, value=1000)
        store = land.register_land_source(self.root, slot, source, 'external', 's1', store['revision'])
        item = land.land_audio_item(store['items'][slot])
        settings = dict(export_defaults(), loudness_enabled=False, export_root='导出成品')
        prepared = prepare_audio_items([item], project_path=self.root, project_id='p1', speaker_id='s1',
            task_id=item['task_id'], settings=settings, ffmpeg_path=ffmpeg)
        self.assertEqual(prepared['stats']['ready'], 1, prepared)
        original = get_track(self.root, item, verify_file=True)
        source_sha = file_hash(source)
        with patch('voicepack_backend.audio_processing.process_audio', side_effect=AssertionError('DSP')) as dsp, \
                patch('voicepack_backend.manual_audio_processing.process_manual_audio', side_effect=AssertionError('manual')) as manual:
            execute_compact_migration(plan_compact(self.root))
            store = land.load_land_store(self.root)
            item = land.land_audio_item(store['items'][slot])
            track = get_track(self.root, item, verify_file=True)
            self.assertIsNotNone(track)
            self.assertEqual(track['base_sha256'], original['base_sha256'])
            self.assertIn('音频资产', track['base_audio_path'])
            cropped = commit_track_edit(self.root, item, track, 'keep', (0, 1600))
            destination = land_export_directory(self.root, settings, store['items'][slot])
            exported = publish_track_items([item], destination, project_path=self.root, project_id='p1', speaker_id='s1',
                task_id=item['task_id'], settings=settings, ffmpeg_path=ffmpeg, track_records=[cropped])
            self.assertEqual(exported['stats']['exported'], 1, exported)
            self.assertEqual(destination, self.root / '导出成品/crew/artillery')
            self.assertEqual(dsp.call_count, 0)
            self.assertEqual(manual.call_count, 0)
        self.assertEqual(file_hash(source), source_sha)


if __name__ == '__main__':
    unittest.main()
