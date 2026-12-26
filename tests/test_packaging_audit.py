"""Isolated product-route/header checks; no models, DSP or real project data."""
import copy
import os
import tempfile
import threading
import unittest
import wave
import stat
from types import SimpleNamespace
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
from voicepack_backend.export_settings import export_defaults, land_export_directories
from voicepack_backend.land_voicepack import ensure_land_store
from voicepack_backend.product_audit import audit_products
from voicepack_backend.product_context import export_paths, load_product_context, wav_header
from voicepack_backend.storage import write_json


def pcm(path, width=2):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), 'wb') as target:
        target.setnchannels(1)
        target.setsampwidth(width)
        target.setframerate(8000)
        target.writeframes((32).to_bytes(width, 'little') * 80)
    return path


class AirPackagingAuditTests(unittest.TestCase):
    def test_official_routes_generated_files_and_optional_wavs(self):
        from voicepack_backend.air_distribution_rules import STANDARD_TRIGGER_IDS, build_distribution_sets
        from voicepack_backend.export_settings import export_directory

        with tempfile.TemporaryDirectory() as directory:
            project = Path(directory) / 'air'
            config = dict(schema_version=2, layout_version=2, storage_profile='compact-v1',
                          project_id='audit-air', category='air', language='jp', speakers=[])
            write_json(project / 'info/project.json', config)
            settings = dict(export_defaults(), export_root='products')
            source = export_directory(project, config, settings, language='jp', air=True)
            rows = [dict(item_id=key, trigger_id=key, filename=key + '.wav') for key in STANDARD_TRIGGER_IDS]
            paths = {row['item_id']: pcm(source / row['filename']) for row in rows}
            backup = pcm(source / '.backups' / 'old' / 'missile_launch.wav')
            manifest = source / ('manifest_' + 'a' * 32 + '.json')
            write_json(manifest, {'schema_version': 2, 'project_id': 'audit-air', 'export_id': 'a' * 32})
            pcm(source / 'destoryBYplane.WAV')
            corrupt = source / 'destoryBYplane_02.wav'
            corrupt.write_bytes(b'not a wav')
            notes = source / 'manifest_notes.json'
            notes.write_text('{}', encoding='utf-8')
            other = source / ('manifest_' + 'b' * 32 + '.json')
            write_json(other, {'schema_version': 2, 'project_id': 'other-project', 'export_id': 'b' * 32})
            unrelated = source / ('manifest_' + 'c' * 32 + '.json')
            unrelated.write_text('{"notes": "keep"}', encoding='utf-8')
            alias = build_distribution_sets(rows)['rita'][-1]['filename']
            pcm(source.parent / 'rita' / alias)

            def audit(previous=None):
                return audit_products(project, settings, rows, config, paths, wav_header,
                                      previous=previous, stable_seconds=0)

            first = audit()
            self.assertTrue(first['alignment_ok'])
            self.assertEqual((first['ready'], first['total'], first['kill_count']), (65, 65, 1))
            self.assertIn(str(corrupt), first['kill_error'])
            self.assertEqual({(row['status'], row['current_path']) for row in first['issues']},
                             {('extra', str(notes)), ('extra', str(other)), ('extra', str(unrelated)),
                              ('invalid', str(corrupt))})
            with patch('voicepack_backend.product_audit.read_json', side_effect=AssertionError('manifest reread')):
                self.assertEqual(audit(previous=first)['issues'], first['issues'])
            wrong = pcm(source / 'wrong' / 'missile_launch.wav')
            self.assertTrue(audit()['alignment_ok'])  # an unrelated copy never displaces the exact file
            paths['missile_launch'].unlink()
            second = audit()
            self.assertEqual(second['ready'], 64)
            self.assertFalse(second['alignment_ok'])
            missing = next(row for row in second['items'] if row['item_id'] == 'missile_launch')
            self.assertEqual((missing['status'], missing['current_path']), ('misplaced', str(wrong)))
            self.assertTrue(backup.is_file())
            self.assertTrue(manifest.is_file())


class PackagingAuditTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='packaging-audit-')
        self.project = Path(self.temp.name) / 'project'
        self.config = {'schema_version': 2, 'layout_version': 2, 'storage_profile': 'compact-v1',
            'project_id': 'packaging-fixture', 'name': 'isolated', 'category': 'land',
            'workflow': 'tools', 'language': 'zh', 'speakers': []}
        write_json(self.project / 'info/project.json', self.config)
        self.store = ensure_land_store(self.project, self.config['project_id'])
        self.rows = [copy.deepcopy(self.store['items'][key]) for key in self.store['order'][:3]]
        self.settings = dict(export_defaults(), export_root='导出成品')
        routes = land_export_directories(self.project, self.settings, self.rows)
        self.paths = {row['item_id']: routes[row['item_id']] / row['filename'] for row in self.rows}

    def tearDown(self):
        self.temp.cleanup()

    def check(self, **kwargs):
        return audit_products(self.project, self.settings, self.rows, self.config,
            self.paths, kwargs.pop('header_reader', wav_header), stable_seconds=0, **kwargs)

    def test_exact_paths_misplacement_empty_and_unsupported_are_distinct(self):
        values = list(self.paths.values())
        wrong = self.project / '导出成品' / 'wrong' / values[0].name
        pcm(wrong)
        values[1].parent.mkdir(parents=True, exist_ok=True)
        values[1].touch()
        pcm(values[2], width=1)
        result = self.check()
        self.assertEqual(result['total'], 3)
        self.assertEqual(result['ready'], 0)
        self.assertEqual([row['status'] for row in result['items']], ['misplaced', 'empty', 'unsupported'])
        self.assertFalse(result['alignment_ok'])
        self.assertTrue(wrong.is_file(), 'wrong route must never auto-move')
        self.assertFalse(result['quality_verified'])

    def test_integer_delivery_widths_are_reported_from_disk(self):
        for path, width in zip(self.paths.values(), (2, 3, 4)):
            pcm(path, width=width)
        result = self.check()
        self.assertEqual(result['ready'], 3)
        self.assertEqual([r['specification']['bits'] for r in result['items']], [16, 24, 32])

    def test_metadata_cache_reuses_unchanged_header_without_hashing(self):
        for path in self.paths.values():
            pcm(path)
        first = self.check()
        self.assertTrue(first['alignment_ok'])
        with patch('voicepack_backend.product_audit.object_hash', wraps=__import__(
                'voicepack_backend.storage', fromlist=['object_hash']).object_hash):
            second = self.check(previous=first, header_reader=lambda *_a, **_k: self.fail('header re-read'))
        self.assertEqual(second['signature'], first['signature'])
        self.assertEqual(second['ready'], 3)

    def test_read_error_is_explicit_and_never_missing(self):
        from voicepack_backend.product_audit import _fingerprint
        denied = next(iter(self.paths.values()))
        pcm(denied)
        def observe(path):
            if path == denied:
                raise PermissionError('isolated denied')
            return _fingerprint(path)
        with patch('voicepack_backend.product_audit._fingerprint', side_effect=observe):
            result = self.check()
        item = result['items'][0]
        self.assertEqual(item['status'], 'unreadable')
        self.assertIn('denied', item['message'])

    def test_extra_file_warns_without_deleting_or_blocking_aligned_scope(self):
        for path in self.paths.values():
            pcm(path)
        extra = self.project / '导出成品' / 'notes.txt'
        extra.write_text('retain', encoding='utf-8')
        result = self.check()
        self.assertTrue(result['alignment_ok'])
        self.assertEqual([item['status'] for item in result['issues']], ['extra'])
        self.assertEqual(extra.read_text(encoding='utf-8'), 'retain')

    def test_authority_scope_and_land_counts_come_from_saved_template(self):
        settings, rows, config = load_product_context(self.project, self.config, threading.Event())
        paths = export_paths(self.project, settings, rows, config)
        result = audit_products(self.project, settings, rows, config, paths, wav_header, stable_seconds=0)
        sections = {}
        for group in result['groups']:
            sections[group['section']] = sections.get(group['section'], 0) + group['total']
        self.assertEqual(len(rows), len(self.store['order']))
        self.assertEqual(result['total'], 1103)
        self.assertEqual(sections, {'crew': 628, 'radio': 475})
        self.assertEqual({group['category'] for group in result['groups'] if group['section'] == 'radio'},
                         {'information', 'situation', 'additional_01'})

    def test_target_directory_conflict_and_case_spelling_do_not_count(self):
        first = next(iter(self.paths.values()))
        first.mkdir(parents=True)
        result = self.check()
        self.assertEqual(result['ready'], 0)
        self.assertEqual(result['items'][0]['status'], 'invalid')

    @unittest.skipUnless(os.name == 'nt', 'Windows path comparison')
    def test_land_uppercase_suffix_is_aligned_and_retained_in_fmod_sources(self):
        from voicepack_backend.packaging_jobs import _asset_products

        row = next(row for row in self.store['items'].values()
                   if row['filename'] == 'voice_message_commander_art_request_v2_3.wav')
        self.rows = [row]
        route = land_export_directories(self.project, self.settings, self.rows)[row['item_id']]
        expected = route / row['filename']
        self.paths = {row['item_id']: expected}
        actual = pcm(expected.with_suffix('.WAV'))

        result = self.check()
        self.assertTrue(result['alignment_ok'], result['issues'])
        self.assertEqual(result['items'][0]['expected_path'], str(expected))
        self.assertEqual(result['items'][0]['current_path'], str(actual))
        result['_context'] = {'config': self.config, 'settings': self.settings, 'rows': self.rows}
        _, products = _asset_products(self.project, result)
        self.assertEqual([product['expected_path'] for product in products], [str(actual)] * 2)
        self.assertEqual([product['asset_relative_path'].split('/')[-1] for product in products],
                         [row['filename']] * 2)

    @unittest.skipUnless(os.name == 'nt', 'Windows path comparison')
    def test_normalized_collision_is_rejected_before_selecting_a_source(self):
        from voicepack_backend.packaging_jobs import _asset_products

        expected = next(iter(self.paths.values()))
        actual = pcm(expected.with_suffix('.WAV'))
        # Ordinary Windows directories cannot store two case-only variations.
        with patch('voicepack_backend.product_audit._inventory', return_value=([expected, actual], [], [])):
            result = self.check(header_reader=lambda *_args, **_kwargs: self.fail('ambiguous source read'))
        self.assertFalse(result['alignment_ok'])
        item = result['items'][0]
        self.assertEqual(item['status'], 'conflict')
        self.assertCountEqual(item['current_path'].splitlines(), [str(expected), str(actual)])
        result['_context'] = {'config': self.config, 'settings': self.settings, 'rows': self.rows}
        with self.assertRaisesRegex(ValueError, '大小写'):
            _asset_products(self.project, result)

    def test_unknown_dot_file_is_a_warning_and_wrong_case_route_is_diagnostic(self):
        for path in self.paths.values():
            pcm(path)
        hidden = self.project / '导出成品' / '.user-note'
        hidden.write_text('retain', encoding='utf-8')
        first = next(iter(self.paths.values()))
        wrong = self.project / '导出成品' / 'wrong' / first.name.upper()
        pcm(wrong)
        result = self.check()
        self.assertIn(str(hidden), {item['current_path'] for item in result['issues']})
        self.assertTrue(any(item['status'] == 'misplaced' and item['current_path'] == str(wrong)
                            for item in result['issues']))
        self.assertFalse(result['alignment_ok'])

    def test_drive_root_is_refused_without_directory_scan(self):
        with patch('voicepack_backend.product_audit._inventory', side_effect=AssertionError('must not scan drive')), \
                patch('voicepack_backend.product_audit.resolve_export_root', return_value=Path(self.project.anchor)):
            with self.assertRaisesRegex(ValueError, '盘符根目录'):
                audit_products(self.project, self.settings, self.rows, self.config, self.paths, wav_header)

    def test_scope_limit_aborts_all_pending_directories(self):
        from voicepack_backend import product_audit
        root = self.project / '导出成品'
        def entry(name, directory=False):
            return SimpleNamespace(name=name, path=str(root / name),
                stat=lambda **_: SimpleNamespace(st_mode=stat.S_IFDIR if directory else stat.S_IFREG))
        class Listing:
            def __enter__(self):
                return iter([entry('queued', True), entry('one.wav'), entry('two.wav'), entry('overflow.wav')])
            def __exit__(self, *_): pass
        with patch.object(product_audit, 'AUDIT_ENTRY_LIMIT', 3), \
                patch.object(product_audit, '_check_ancestors'), \
                patch.object(product_audit.os, 'scandir', return_value=Listing()) as scan:
            with self.assertRaises(product_audit.AuditScopeError):
                product_audit._inventory(root, lambda: False)
        self.assertEqual(scan.call_count, 1, 'queued directories must not be scanned after the hard limit')


if __name__ == '__main__':
    unittest.main()
