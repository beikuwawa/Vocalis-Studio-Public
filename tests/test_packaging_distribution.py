"""Isolated packaging allocation checks with tiny PCM16 WAV fixtures only.

No model, DSP, FMOD project, user audio or native application is executed.
"""
import copy
import struct
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import air_distribution as distribution
from voicepack_backend.air_distribution_rules import STANDARD_TRIGGER_IDS, build_distribution_sets
from voicepack_backend.export_settings import ExportSettingsStore, export_directory
from voicepack_backend.project_paths import project_record, read_project_descriptor
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_ui.project_store import ProjectStore, ToolProjectDraft


class PackagingDistributionTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='packaging_distribution_')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.project = ProjectStore(self.root / 'recent.json').create_tool_project(
            ToolProjectDraft(category='air', name='External products', parent_dir=self.root, language='zh'))
        self.config = read_project_descriptor(self.project)
        self.settings, _ = ExportSettingsStore(self.project).load()
        self.all_root = export_directory(self.project, self.config, self.settings, language='zh', air=True)
        self.output = self.all_root.parent
        self.entries = [dict(trigger_id=key, filename=key + '.wav', text='', text_revision=1)
                        for key in STANDARD_TRIGGER_IDS]
        self.air = dict(schema_version=1, project_id=self.config['project_id'], languages={
            'zh': dict(order=list(STANDARD_TRIGGER_IDS), items={row['trigger_id']: row for row in self.entries})})
        write_json(project_record(self.project, 'air_voicepack.json'), self.air)
        for number, row in enumerate(self.entries, 1):
            self._wav(self.all_root / row['filename'], amplitude=number * 31)
        self.source_hashes = self._tree(self.all_root)
        self.cache = {}

    @staticmethod
    def _wav(path, amplitude=1000, width=2):
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), 'wb') as audio:
            audio.setnchannels(1)
            audio.setsampwidth(width)
            audio.setframerate(16000)
            audio.writeframes((struct.pack('<hh', amplitude, -amplitude) * 32)
                              if width == 2 else b'\x80\x81' * 32)

    @staticmethod
    def _tree(root):
        return {path.relative_to(root).as_posix(): file_hash(path)
                for path in root.rglob('*') if path.is_file()
                and '.export-locks' not in path.relative_to(root).parts}

    def _old_targets(self):
        result = {}
        for name in ('betty', 'rita', 'xiao906'):
            directory = self.output / name
            self._wav(directory / 'vws_high.wav', amplitude=52)
            unrelated = directory / 'user notes' / 'keep.txt'
            unrelated.parent.mkdir(parents=True, exist_ok=True)
            unrelated.write_text('User file: ' + name, encoding='utf-8')
            result[name] = self._tree(directory)
        return result

    def test_external_adapter_is_explicit_and_never_writes_generated_history(self):
        self.assertFalse(distribution.audit_air_distribution(self.project, cache=self.cache)['ok'])
        before = file_hash(project_record(self.project, 'air_voicepack.json'))
        audit = distribution.audit_air_distribution(self.project, allow_external=True, cache=self.cache)
        self.assertTrue(audit['ok'])
        self.assertEqual(audit['counts']['ready'], len(self.entries))
        self.assertEqual({row['source_kind'] for row in audit['items']}, {'external_completed_product'})
        self.assertTrue(all(row['fingerprint'] and row['sha256'] for row in audit['items']))
        self.assertEqual(file_hash(project_record(self.project, 'air_voicepack.json')), before)
        self.assertFalse(project_record(self.project, 'audio_exports.json').exists())
        self.assertTrue(all('current_audio' not in row for row in read_json(
            project_record(self.project, 'air_voicepack.json'))['languages']['zh']['items'].values()))

    def test_exact_allocation_preserves_extras_and_skips_satisfied_copy(self):
        old = self._old_targets()
        preview = distribution.preview_air_distribution(self.project, cache=self.cache)
        self.assertTrue(preview['ok'])
        self.assertFalse(preview['already_satisfied'])
        self.assertEqual([row['expected'] for row in preview['targets']], [62, 59, 43])
        self.assertTrue(any(row['overwrites'] for row in preview['targets']))
        result = distribution.distribute_air_exports(self.project, allow_external=True, cache=self.cache,
            expected_input_signature=preview['input_signature'])
        self.assertEqual(result['status'], 'completed')
        sets = build_distribution_sets(self.entries)
        for name in ('betty', 'rita', 'xiao906'):
            actual = self._tree(self.output / name)
            for row in sets[name]:
                self.assertEqual(actual[row['filename']], self.source_hashes[row['source_filename']])
            self.assertEqual(actual['user notes/keep.txt'], old[name]['user notes/keep.txt'])
            self.assertEqual(self._tree(Path(result['targets'][name]['backup_path'])), old[name])
        self.assertEqual(self._tree(self.all_root), self.source_hashes)
        satisfied = distribution.preview_air_distribution(self.project, cache=self.cache)
        self.assertTrue(satisfied['already_satisfied'])
        before = copy.deepcopy(read_json(project_record(self.project, 'audio_distributions.json')))
        with patch.object(distribution.shutil, 'copyfile', side_effect=AssertionError('redundant copy')):
            second = distribution.distribute_air_exports(self.project, allow_external=True, cache=self.cache,
                expected_input_signature=satisfied['input_signature'])
        self.assertTrue(second['already_satisfied'])
        self.assertTrue(second['skipped'])
        self.assertEqual(read_json(project_record(self.project, 'audio_distributions.json')), before)

    def test_registered_conflict_does_not_silently_become_external(self):
        key = STANDARD_TRIGGER_IDS[0]
        write_json(project_record(self.project, 'audio_exports.json'), dict(schema_version=1, records={
            'air:zh:' + key: dict(status='succeeded', project_id=self.config['project_id'], language='zh',
                                 trigger_id='wrong-trigger', filename=key + '.wav', export_key='air:zh:' + key)}))
        audit = distribution.audit_air_distribution(self.project, allow_external=True, cache=self.cache)
        self.assertFalse(audit['ok'])
        self.assertEqual(len(audit['issues']), 1)
        self.assertEqual(audit['issues'][0]['code'], 'stale_or_invalid_export')
        self.assertNotEqual(audit['issues'][0].get('source_kind'), 'external_completed_product')

    def test_directory_authority_prefers_current_pcm_without_old_manifests_or_receipts(self):
        key = STANDARD_TRIGGER_IDS[0]
        export_record = project_record(self.project, 'audio_exports.json')
        write_json(export_record, dict(schema_version=1, records={
            'air:zh:' + key: dict(status='failed', project_id=self.config['project_id'])}))
        packing = project_record(self.project, 'packaging.json')
        write_json(packing, dict(schema_version=1, revision=1,
            external_products={'records': {'air:zh:' + key: {'expired': True}}}))
        before = {path: file_hash(path) for path in (export_record, packing)}
        preview = distribution.preview_air_distribution(self.project, cache=self.cache, directory_authority=True)
        self.assertTrue(preview['ok'])
        first = preview['items'][0]
        source = self.all_root / (key + '.wav')
        self.assertEqual(first['sha256'], file_hash(source))
        self.assertNotIn(str(export_record), preview['snapshots'])
        self.assertNotIn(str(packing), preview['snapshots'])
        self.assertEqual({path: file_hash(path) for path in before}, before)
        self._wav(source, amplitude=666)
        with self.assertRaises(distribution.AirDistributionError):
            distribution.verify_distribution_plan(preview, self.project)
        fresh = distribution.preview_air_distribution(self.project, cache=self.cache, directory_authority=True)
        self.assertTrue(fresh['ok'])
        self.assertEqual(fresh['items'][0]['sha256'], file_hash(source))
        with patch.object(distribution.time, 'sleep', side_effect=lambda _: self._wav(source, amplitude=888)):
            moving = distribution.audit_air_distribution(self.project, allow_external=True,
                cache=self.cache, directory_authority=True)
        self.assertFalse(moving['ok'])
        self.assertEqual(moving['issues'][0]['code'], 'unstable_product')
        source.rename(self.all_root.parent / source.name)
        missing = distribution.audit_air_distribution(self.project, allow_external=True,
            cache=self.cache, directory_authority=True)
        self.assertEqual(missing['issues'][0]['code'], 'missing_product')

    def test_explicit_receipt_adopts_conflict_and_preserves_fmod_and_history(self):
        key = STANDARD_TRIGGER_IDS[0]
        export_path = project_record(self.project, 'audio_exports.json')
        write_json(export_path, dict(schema_version=1, records={
            'air:zh:' + key: dict(status='succeeded', project_id=self.config['project_id'], language='zh',
                                 trigger_id='wrong-trigger', filename=key + '.wav', export_key='air:zh:' + key)}))
        package_path = project_record(self.project, 'packaging.json')
        fmod = {'project_path': str(self.root / 'manual fixture.fspro'), 'platform': 'Desktop'}
        write_json(package_path, dict(schema_version=1, revision=3, fmod=fmod, custom={'keep': True}))
        histories = {path: file_hash(path) for path in
                     (export_path, project_record(self.project, 'air_voicepack.json'))}
        preview = distribution.preview_external_products(self.project, cache=self.cache)
        self.assertTrue(preview['ok'])
        self.assertEqual([row['trigger_id'] for row in preview['receipts']], [key])
        accepted = distribution.accept_external_products(self.project, preview, cache=self.cache)
        self.assertEqual(accepted['accepted'], 1)
        package = read_json(package_path)
        self.assertEqual(package['revision'], 4)
        self.assertEqual(package['fmod'], fmod)
        self.assertEqual(package['custom'], {'keep': True})
        stored = package['external_products']['records']['air:zh:' + key]
        self.assertFalse(Path(stored['path']).is_absolute())
        for path, digest in histories.items():
            self.assertEqual(file_hash(path), digest)
        audit = distribution.audit_air_distribution(self.project, allow_external=True, cache=self.cache)
        self.assertTrue(audit['ok'])
        self.assertEqual(audit['items'][0]['source_proof'], 'explicit_packaging_acceptance')
        self.assertFalse(distribution.audit_air_distribution(self.project, cache=self.cache)['ok'])

    def test_external_receipt_confirmation_cas_and_expiry_require_new_consent(self):
        key = STANDARD_TRIGGER_IDS[0]
        write_json(project_record(self.project, 'audio_exports.json'), dict(schema_version=1, records={
            'air:zh:' + key: dict(status='failed', project_id=self.config['project_id'])}))
        preview = distribution.preview_external_products(self.project, cache=self.cache)
        self._wav(self.all_root / (key + '.wav'), amplitude=909)
        with self.assertRaises(distribution.AirDistributionError):
            distribution.accept_external_products(self.project, preview, cache=self.cache)
        preview = distribution.preview_external_products(self.project, cache=self.cache)
        package_path = project_record(self.project, 'packaging.json')
        write_json(package_path, dict(schema_version=1, revision=1,
                                     fmod={'project_path': str(self.root / 'changed.fspro'), 'platform': ''}))
        with self.assertRaises(distribution.AirDistributionError):
            distribution.accept_external_products(self.project, preview, cache=self.cache)
        current = distribution.preview_external_products(self.project, cache=self.cache)
        distribution.accept_external_products(self.project, current, cache=self.cache)
        before = file_hash(package_path)
        self._wav(self.all_root / (key + '.wav'), amplitude=910)
        audit = distribution.audit_air_distribution(self.project, allow_external=True, cache=self.cache)
        self.assertFalse(audit['ok'])
        self.assertEqual(audit['issues'][0]['code'], 'external_receipt_expired')
        self.assertEqual(file_hash(package_path), before)
        renewal = distribution.preview_external_products(self.project, cache=self.cache)
        self.assertTrue(renewal['ok'])
        self.assertEqual(renewal['receipts'][0]['previous_code'], 'external_receipt_expired')
        self.assertEqual(file_hash(package_path), before)

    def test_confirmation_expires_when_source_or_target_changes(self):
        self._old_targets()
        preview = distribution.preview_air_distribution(self.project, cache=self.cache)
        self._wav(self.output / 'betty' / 'vws_high.wav', amplitude=77)
        with self.assertRaises(distribution.AirDistributionError):
            distribution.distribute_air_exports(self.project, allow_external=True, cache=self.cache,
                expected_input_signature=preview['input_signature'])
        current = distribution.preview_air_distribution(self.project, cache=self.cache)
        self._wav(self.all_root / self.entries[0]['filename'], amplitude=78)
        with self.assertRaises(distribution.AirDistributionError):
            distribution.distribute_air_exports(self.project, allow_external=True, cache=self.cache,
                expected_input_signature=current['input_signature'])
        self.assertFalse(project_record(self.project, 'audio_distributions.json').exists())

    def test_unchanged_preview_reuses_hash_and_pcm_observations(self):
        with patch.object(distribution, '_audio_info', wraps=distribution._audio_info) as pcm, \
                patch.object(distribution, 'file_hash', wraps=distribution.file_hash) as digest:
            distribution.preview_air_distribution(self.project, cache=self.cache)
            first_pcm = pcm.call_count
            first_audio_hashes = sum(Path(call.args[0]).suffix == '.wav' for call in digest.call_args_list)
            distribution.preview_air_distribution(self.project, cache=self.cache)
            self.assertEqual(pcm.call_count, first_pcm)
            self.assertEqual(sum(Path(call.args[0]).suffix == '.wav' for call in digest.call_args_list),
                             first_audio_hashes)
            self.assertEqual(first_pcm, len(self.entries))
        self.assertLessEqual(len(self.cache), distribution._CACHE_LIMIT)

    def test_missing_unsupported_and_target_conflict_are_explicit(self):
        (self.all_root / self.entries[0]['filename']).unlink()
        self._wav(self.all_root / self.entries[1]['filename'], width=1)
        (self.output / 'betty' / 'vws_high.wav').mkdir(parents=True)
        preview = distribution.preview_air_distribution(self.project, cache=self.cache)
        self.assertFalse(preview['ok'])
        codes = {row['code'] for row in preview['issues']}
        self.assertIn('missing_product', codes)
        self.assertIn('invalid_external_product', codes)
        self.assertIn('target_conflict', codes)

    def test_publication_fault_restores_original_targets_and_unrelated_files(self):
        old = self._old_targets()
        original_publish = distribution.publish_new_directory

        def fail_second_publish(source, destination):
            if Path(source).parent.name == 'payload' and Path(destination).name == 'rita':
                raise OSError('isolated publication fault')
            return original_publish(source, destination)

        with patch.object(distribution, 'publish_new_directory', side_effect=fail_second_publish):
            with self.assertRaises(OSError):
                distribution.distribute_air_exports(self.project, allow_external=True, cache=self.cache)
        for name in old:
            self.assertEqual(self._tree(self.output / name), old[name])
        self.assertEqual(self._tree(self.all_root), self.source_hashes)
        self.assertFalse(project_record(self.project, 'audio_distributions.json').exists())


if __name__ == '__main__':
    unittest.main()
