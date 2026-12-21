"""Small real staging trees; stat/permission failures are explicit injections."""
import copy
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from voicepack_backend.project_access import ProjectBusyError, project_write_scope
from voicepack_backend.project_paths import ProjectPaths, ProjectPathError, trial_read_scope
from voicepack_backend.storage import write_json
from voicepack_ui.project_store import ProjectDraft, ProjectError, ProjectStore


class ProjectStageBoundaryTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='stage boundary 中文 ')
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ProjectStore(self.root / 'recent.json')
        self.source = self.store.create_project(ProjectDraft(category='air', name='原项目',
            parent_dir=self.root, language='zh', speakers=['甲']), layout_version=1)
        self.config = self.store.load_project(self.source)

    def stage(self, marker_name):
        import shutil
        identity = 'a' * 32
        prefix = '.vocalis-compact-' if marker_name == '.vocalis-compact.json' else '.vocalis-migrating-'
        stage = self.root / (prefix + identity)
        stage.mkdir()
        marker = stage / marker_name
        marker.write_text(json.dumps({'migration_id': identity, 'status': 'validating'}), encoding='utf-8')
        root = stage / 'files'
        shutil.copytree(self.source, root, ignore=shutil.ignore_patterns('.vocalis-write.lock'))
        return root, marker

    def test_both_stage_kinds_reject_normal_open_and_writes(self):
        for name in ('.vocalis-migration.json', '.vocalis-compact.json'):
            with self.subTest(marker=name):
                root, _ = self.stage(name)
                before = (root / 'project.json').read_bytes()
                with self.assertRaisesRegex(ProjectPathError, '暂存'):
                    ProjectPaths(root)
                with self.assertRaisesRegex(ProjectError, '暂存'):
                    self.store.load_project(root)
                with self.assertRaisesRegex(ProjectBusyError, '暂存'):
                    with project_write_scope(root):
                        self.fail('unpublished tree acquired normal writer')
                with self.assertRaisesRegex(ProjectBusyError, '暂存'):
                    write_json(root / 'new.json', {'must': 'not write'})
                self.assertFalse((root / 'new.json').exists())
                self.assertFalse((root / '.vocalis-write.lock').exists())
                self.assertEqual(before, (root / 'project.json').read_bytes())

    def test_marker_directory_is_not_absent_even_in_trial(self):
        for name in ('.vocalis-migration.json', '.vocalis-compact.json'):
            with self.subTest(marker=name):
                marker = self.source.parent / name
                marker.mkdir()
                try:
                    with self.assertRaisesRegex(ProjectPathError, '普通文件'):
                        ProjectPaths(self.source)
                    with self.assertRaisesRegex(ProjectBusyError, '普通文件'):
                        with project_write_scope(self.source):
                            self.fail('bad marker acquired writer')
                    with self.assertRaisesRegex(ProjectPathError, '普通文件'):
                        with trial_read_scope(self.source):
                            self.fail('bad marker acquired trial')
                finally:
                    marker.rmdir()

    def test_marker_stat_error_fails_closed(self):
        root, marker = self.stage('.vocalis-compact.json')
        real_lstat = Path.lstat
        def denied(path):
            if path == marker:
                raise PermissionError('injected marker stat failure')
            return real_lstat(path)
        with patch.object(Path, 'lstat', denied):
            with self.assertRaisesRegex(ProjectPathError, '安全核验'):
                ProjectPaths(root)
            with self.assertRaisesRegex(ProjectBusyError, '安全核验'):
                with project_write_scope(root):
                    self.fail('unreadable marker acquired writer')

    def test_unreliable_and_reparse_marker_stats_fail_closed(self):
        root, marker = self.stage('.vocalis-compact.json')
        actual = marker.lstat()
        real_lstat = Path.lstat
        for ino, attrs in ((0, 0), (actual.st_ino, 0x400)):
            with self.subTest(ino=ino, attrs=attrs):
                def uncertain(path):
                    if path == marker:
                        return SimpleNamespace(st_mode=actual.st_mode, st_dev=actual.st_dev,
                            st_ino=ino, st_file_attributes=attrs)
                    return real_lstat(path)
                with patch.object(Path, 'lstat', uncertain):
                    with self.assertRaisesRegex(ProjectPathError, '普通文件'):
                        ProjectPaths(root)
                    with self.assertRaisesRegex(ProjectBusyError, '普通文件'):
                        with project_write_scope(root):
                            self.fail('unreliable marker acquired writer')

    def test_trial_is_exact_and_read_only_for_both_markers(self):
        for name in ('.vocalis-migration.json', '.vocalis-compact.json'):
            with self.subTest(marker=name):
                root, marker = self.stage(name)
                with trial_read_scope(root):
                    self.assertEqual(ProjectPaths(root).root, root)
                    with self.assertRaisesRegex(ProjectBusyError, '暂存|只读'):
                        write_json(root / 'new.json', {'must': 'not write'})
                    with self.assertRaisesRegex(ProjectPathError, '暂存'):
                        ProjectPaths(root / 'nested', copy.deepcopy(self.config))
                with self.assertRaisesRegex(ProjectPathError, 'files'):
                    with trial_read_scope(marker.parent):
                        self.fail('stage parent acquired trial')
                with self.assertRaisesRegex(ProjectPathError, '暂存'):
                    ProjectPaths(root)

    def test_trial_rejects_mismatched_stage_identity(self):
        root, marker = self.stage('.vocalis-compact.json')
        marker.write_text(json.dumps({'migration_id': 'b' * 32}), encoding='utf-8')
        with self.assertRaisesRegex(ProjectPathError, '身份不一致'):
            with trial_read_scope(root):
                self.fail('foreign marker acquired trial')

    def test_writer_checks_lexical_stage_before_alias_resolution(self):
        # Controlled resolve injection models an alias leaving files/ without
        # requiring Windows symbolic-link privileges in this test process.
        root, _ = self.stage('.vocalis-compact.json')
        alias = root / 'alias'
        alias.mkdir()
        target = alias / 'new.json'
        outside = self.source / 'new.json'
        real_resolve = Path.resolve
        def resolve(path, *args, **kwargs):
            return outside if path == target else real_resolve(path, *args, **kwargs)
        with patch.object(Path, 'resolve', resolve):
            with self.assertRaisesRegex(ProjectBusyError, '暂存'):
                write_json(target, {'must': 'not write'})
        self.assertFalse(target.exists())
        self.assertFalse(outside.exists())

    def test_reverse_alias_cannot_open_staged_project(self):
        for name in ('.vocalis-migration.json', '.vocalis-compact.json'):
            with self.subTest(marker=name):
                root, _ = self.stage(name)
                alias = self.root / ('external-alias-' + name)
                alias.mkdir()
                real_resolve = Path.resolve
                def resolve(path, *args, **kwargs):
                    if path == alias or alias in path.parents:
                        return root / path.relative_to(alias)
                    return real_resolve(path, *args, **kwargs)
                with patch.object(Path, 'resolve', resolve):
                    with self.assertRaisesRegex(ProjectPathError, '暂存'):
                        ProjectPaths(alias, copy.deepcopy(self.config))
                    with self.assertRaisesRegex(ProjectError, '暂存'):
                        self.store.load_project(alias)
                    with self.assertRaisesRegex(ProjectBusyError, '暂存'):
                        write_json(alias / 'new.json', {'must': 'not write'})
                self.assertFalse((root / 'new.json').exists())

    def test_reverse_alias_trial_validates_actual_stage_identity(self):
        root, marker = self.stage('.vocalis-compact.json')
        alias = self.root / 'external-alias'
        alias.mkdir()
        marker.write_text(json.dumps({'migration_id': 'b' * 32}), encoding='utf-8')
        real_resolve = Path.resolve
        def resolve(path, *args, **kwargs):
            return root if path == alias else real_resolve(path, *args, **kwargs)
        with patch.object(Path, 'resolve', resolve):
            with self.assertRaisesRegex(ProjectPathError, '身份不一致'):
                with trial_read_scope(alias):
                    self.fail('alias acquired trial without checking actual marker')

    def test_reverse_alias_trial_is_exact_and_read_only_when_identity_matches(self):
        root, _ = self.stage('.vocalis-compact.json')
        alias = self.root / 'external-alias'
        alias.mkdir()
        real_resolve = Path.resolve
        def resolve(path, *args, **kwargs):
            if path == alias or alias in path.parents:
                return root / path.relative_to(alias)
            return real_resolve(path, *args, **kwargs)
        with patch.object(Path, 'resolve', resolve):
            with trial_read_scope(alias):
                self.assertEqual(ProjectPaths(alias, copy.deepcopy(self.config)).root, root)
                with self.assertRaisesRegex(ProjectBusyError, '暂存|只读'):
                    write_json(alias / 'new.json', {'must': 'not write'})
            with self.assertRaisesRegex(ProjectPathError, 'files'):
                with trial_read_scope(alias / 'nested'):
                    self.fail('alias of nested stage project acquired trial')
        self.assertFalse((root / 'new.json').exists())

    def test_unchanged_resolved_address_does_not_repeat_marker_scan(self):
        from voicepack_backend import project_paths
        with patch.object(project_paths, '_migration_stage_markers',
                          wraps=project_paths._migration_stage_markers) as markers:
            ProjectPaths(self.source, copy.deepcopy(self.config))
        self.assertEqual(markers.call_count, 1)
        with patch.object(project_paths, '_migration_stage_markers',
                          wraps=project_paths._migration_stage_markers) as markers:
            with trial_read_scope(self.source):
                pass
        self.assertEqual(markers.call_count, 1)

    def test_absent_markers_leave_normal_projects_readable_and_writable(self):
        self.assertEqual(ProjectPaths(self.source).root, self.source)
        write_json(self.source / 'new.json', {'normal': True})
        self.assertTrue((self.source / 'new.json').is_file())
        with trial_read_scope(self.source):
            with self.assertRaisesRegex(ProjectBusyError, '只读'):
                write_json(self.source / 'new.json', {'normal': False})
