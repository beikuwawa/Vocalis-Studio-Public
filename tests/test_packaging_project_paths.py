"""Read-only authority diagnostics directly used by packaging records."""
import tempfile
import unittest
from pathlib import Path

from voicepack_backend.project_paths import (ProjectPathError, ProjectPaths,
    project_identity, project_record)
from voicepack_backend.storage import write_json


class PackagingProjectPathTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='packaging-path-authority-')
        self.root = Path(self.temp.name)

    def tearDown(self): self.temp.cleanup()

    def test_invalid_descriptor_has_project_path_diagnostic_without_writing(self):
        descriptor = self.root / 'project.json'
        for content in ('[]', '{broken'):
            descriptor.write_text(content, encoding='utf-8')
            with self.assertRaises(ProjectPathError):
                project_record(self.root, 'packaging.json')
            self.assertEqual(descriptor.read_text(encoding='utf-8'), content)
        with self.assertRaises(ProjectPathError):
            ProjectPaths(self.root, [])

    def test_identity_checks_explicit_mapping_and_retains_legacy_conflicts(self):
        descriptor = {'schema_version': 2, 'layout_version': 2, 'project_id': 'owner',
            'resources': {'air_voicepack.json': 'mapped/air_voicepack.json'}}
        write_json(self.root / 'project.json', descriptor)
        mapped = self.root / 'mapped/air_voicepack.json'
        write_json(mapped, {'schema_version': 1, 'project_id': 'different-owner'})
        with self.assertRaises(ProjectPathError):
            project_identity(self.root, descriptor)
        self.assertEqual(project_record(self.root, 'air_voicepack.json'), mapped)
        write_json(mapped, {'schema_version': 1, 'project_id': 'owner'})
        self.assertEqual(project_identity(self.root, descriptor), 'owner')
        write_json(self.root / 'air_voicepack.json', {'project_id': 'stale-conflict'})
        with self.assertRaises(ProjectPathError):
            project_identity(self.root, descriptor)
