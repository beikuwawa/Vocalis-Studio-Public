"""Install/import acceptance regression: isolated files and real small Python imports only."""
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from tests import test_setup_install as fixture_module
from voicepack_backend import setup_install as install
from voicepack_backend.storage import file_hash, read_json


class InstallerImportAcceptanceTests(unittest.TestCase):
    def setUp(self):
        # Reuse the existing 187-file audited installation fixture, not real GSV.
        self.fixture = fixture_module.SetupInstallerTests('test_original_machine_paths_are_provenance_not_runtime_dependencies')
        self.fixture.setUp()
        self.addCleanup(self.fixture.doCleanups)
        self.installer = self.fixture.installer
        self.installer.components = ('legacy',)
        self.entries = [{'path': 'bundle/runtime/Lib/site-packages/fixture_pkg/vcomp140.dll',
                         'reason': 'system_redundant', 'system': 'fixture-system/vcomp140.dll'}]
        self.probe_ok = {'results': {'fixture_pkg': 'ok'}, 'degraded': {}}

    def write_record(self):
        self.installer.stage.mkdir(parents=True, exist_ok=True)
        install.write_skip_record(self.installer.stage / 'legacy-extracted', self.fixture.root / 'fixture.7z',
                                  self.entries, required=True)

    def probe_generic(self, interpreter, version, torch_version):
        return {'python': version, 'torch': torch_version, 'torchaudio': torch_version,
                'transformers': 'fixture', 'cuda_available': False}

    def test_fatal_import_retry_unchanged_files_stays_failed_then_can_recover(self):
        def published():
            self.fixture.legacy_fixture()
            self.write_record()
            return None
        original_error = install.InstallError('fixture import still broken')
        with patch.object(self.installer, '_owned_source', side_effect=published), \
                patch.object(install, 'verify_runtime_imports', side_effect=original_error) as check:
            with self.assertRaisesRegex(install.InstallError, 'still broken'):
                self.installer.run()
            self.assertEqual(check.call_count, 1)
        record = self.installer.stage / install.SKIP_RECORD_NAME
        self.assertEqual(read_json(record)['import_acceptance']['status'], 'failed')
        component_before = file_hash(self.installer.tool / 'component_manifest.json')
        retry = install.Installer(self.fixture.app, components=('legacy',))
        # This fixture exercises only the legacy import-acceptance boundary;
        # all-four installer closure is covered by test_gsv_core_installer.
        retry.components = ('legacy',)
        with patch.object(retry, '_probe', side_effect=self.probe_generic), \
                patch.object(install, 'verify_runtime_imports', side_effect=original_error) as check:
            with self.assertRaisesRegex(install.InstallError, 'still broken'):
                retry.run()
            self.assertEqual(check.call_count, 1)
        self.assertEqual(retry.report['status'], 'failed')
        fixed = install.Installer(self.fixture.app, components=('legacy',))
        fixed.components = ('legacy',)
        with patch.object(fixed, '_probe', side_effect=self.probe_generic), \
                patch.object(install, 'verify_runtime_imports', return_value=self.probe_ok) as check:
            result = fixed.run()
        self.assertEqual(result['status'], 'ready_for_app_validation')
        self.assertEqual(check.call_count, 1, 'post-install --check must reuse successful same-run import')
        self.assertEqual(read_json(record)['import_acceptance']['status'], 'verified')
        self.assertEqual(file_hash(self.installer.tool / 'component_manifest.json'), component_before)

    def test_new_invocation_rechecks_even_after_previous_success(self):
        self.fixture.legacy_fixture()
        self.write_record()
        with patch.object(install, 'verify_runtime_imports', return_value=self.probe_ok) as probe:
            self.installer._ensure_legacy()
            self.installer._ensure_legacy()
            self.assertEqual(probe.call_count, 1)
            other = install.Installer(self.fixture.app, components=('legacy',))
            other._ensure_legacy()
            self.assertEqual(probe.call_count, 2)

    def test_read_only_check_reverifies_failed_record_without_modifying_bytes(self):
        self.fixture.legacy_fixture()
        self.write_record()
        record = self.installer.stage / install.SKIP_RECORD_NAME
        before = record.read_bytes()
        with patch.object(self.installer, '_probe', side_effect=self.probe_generic), \
                patch.object(install, 'verify_runtime_imports', return_value=self.probe_ok) as probe:
            self.installer.run(check=True)
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(record.read_bytes(), before)

    def test_old_unmarked_skip_record_is_accepted_only_after_real_probe(self):
        self.fixture.legacy_fixture()
        self.write_record()
        record = self.installer.stage / install.SKIP_RECORD_NAME
        self.assertNotIn('import_acceptance', read_json(record))
        with patch.object(install, 'verify_runtime_imports', return_value=self.probe_ok) as probe:
            self.installer._ensure_legacy()
        self.assertEqual(probe.call_count, 1)
        self.assertEqual(read_json(record)['import_acceptance']['status'], 'verified')

    def test_skip_record_damage_and_component_identity_changes_fail_closed(self):
        self.fixture.legacy_fixture()
        self.write_record()
        record = self.installer.stage / install.SKIP_RECORD_NAME
        with patch.object(install, 'verify_runtime_imports', return_value=self.probe_ok):
            self.installer._ensure_legacy()
        original = record.read_bytes()
        record.write_text('{broken', encoding='utf-8')
        with self.assertRaisesRegex(install.InstallError, '记录无法读取'):
            self.installer._ensure_legacy()
        record.write_bytes(original)
        malformed = read_json(record)
        malformed['import_acceptance'] = []
        record.write_text(json.dumps(malformed), encoding='utf-8')
        with self.assertRaisesRegex(install.InstallError, '状态格式无效'):
            self.installer._ensure_legacy()
        record.write_bytes(original)
        manifest = self.installer.tool / 'component_manifest.json'
        payload = read_json(manifest)
        payload['review_fixture_new_component'] = True
        manifest.write_text(json.dumps(payload), encoding='utf-8')
        with self.assertRaisesRegex(install.InstallError, '不属于当前组件'):
            self.installer._ensure_legacy()

    def test_pending_and_failed_state_are_not_marked_verified_when_import_raises(self):
        self.fixture.legacy_fixture()
        self.write_record()
        record = self.installer.stage / install.SKIP_RECORD_NAME
        with patch.object(install, 'verify_runtime_imports', side_effect=install.InstallError('fixture fail')):
            for _attempt in range(2):
                with self.assertRaises(install.InstallError):
                    self.installer._ensure_legacy()
                self.assertEqual(read_json(record)['import_acceptance']['status'], 'failed')

    def test_acceptance_intent_write_failure_does_not_launch_probe(self):
        self.fixture.legacy_fixture()
        self.write_record()
        with patch.object(install, 'write_json', side_effect=PermissionError('fixture no write')), \
                patch.object(install, 'verify_runtime_imports') as probe:
            with self.assertRaises(PermissionError):
                self.installer._ensure_legacy()
        probe.assert_not_called()


class NestedDependencyProbeTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix='nested_import_')
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.interpreter = Path(sys.executable)
        self.names = ['fixture_import_healthy', 'fixture_import_missing', 'fixture_import_nested']
        (self.root / (self.names[0] + '.py')).write_text('value = 1\n', encoding='utf-8')
        package = self.root / self.names[2]
        package.mkdir()
        (package / '__init__.py').write_text('import fixture_required_dependency_absent\n', encoding='utf-8')

    def entry(self, name, reason='system_redundant'):
        return {'path': 'bundle/runtime/Lib/site-packages/%s/x.dll' % name, 'reason': reason}

    def test_existing_package_nested_missing_is_fatal_and_not_absent(self):
        with patch.dict(os.environ, {'PYTHONPATH': str(self.root)}):
            with self.assertRaisesRegex(install.InstallError, 'fixture_required_dependency_absent'):
                install.verify_runtime_imports(self.interpreter, [self.entry(self.names[2])])

    def test_absent_top_level_and_healthy_packages_still_pass(self):
        with patch.dict(os.environ, {'PYTHONPATH': str(self.root)}):
            result = install.verify_runtime_imports(self.interpreter, [self.entry(n) for n in self.names[:2]])
        self.assertEqual(result['results'][self.names[0]], 'ok')
        self.assertEqual(result['results'][self.names[1]], 'absent')

    def test_externally_blocked_nested_dependency_records_degradation(self):
        with patch.dict(os.environ, {'PYTHONPATH': str(self.root)}):
            result = install.verify_runtime_imports(self.interpreter, [self.entry(self.names[2], 'security_denied')])
        self.assertIn('DependencyImportError:', result['results'][self.names[2]])
        self.assertIn(self.names[2], result['degraded'])

    def test_probe_error_never_deletes_original_text_or_files(self):
        original = (self.root / self.names[2] / '__init__.py').read_bytes()
        with patch.dict(os.environ, {'PYTHONPATH': str(self.root)}):
            with self.assertRaises(install.InstallError):
                install.verify_runtime_imports(self.interpreter, [self.entry(self.names[2])])
        self.assertEqual((self.root / self.names[2] / '__init__.py').read_bytes(), original)


if __name__ == '__main__':
    unittest.main()
