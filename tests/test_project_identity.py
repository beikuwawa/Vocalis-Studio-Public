import copy
import json
import tempfile
import unittest
from pathlib import Path

from voicepack_backend.project_paths import ProjectPaths, ProjectPathError, project_identity
from voicepack_backend.storage import write_json
from voicepack_ui.project_store import ProjectStore, ProjectDraft, ProjectError
from voicepack_ui.training_drafts import TrainingDraftStore


class ProjectIdentityTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.store = ProjectStore(self.root / 'recents.json')

    def create(self, category='air'):
        return self.store.create_project(ProjectDraft(category=category, name='项目 中文',
            parent_dir=self.root, language='jp', speakers=['甲'], lyrics_mode='later'), storage_profile=None)

    def test_new_identity_single_authority(self):
        path = self.create()
        config = self.store.load_project(path)
        first = TrainingDraftStore(path, config).load()
        second = TrainingDraftStore(path, config).load()
        self.assertEqual(config['project_id'], first['project_id'])
        self.assertEqual(first['project_id'], second['project_id'])
        self.assertEqual(json.loads((path/'project.json').read_text(encoding='utf8'))['schema_version'], 2)

    def test_legacy_read_only_id_and_conflict(self):
        path = self.create()
        config = self.store.load_project(path)
        config['schema_version'] = 1
        config.pop('project_id')
        write_json(path/'project.json', config)
        write_json(path/'training_workspace.json', {'project_id': 'legacy123', 'speakers': {}})
        before = (path/'project.json').read_bytes()
        self.assertEqual(self.store.load_project(path)['project_id'], 'legacy123')
        self.assertEqual(before, (path/'project.json').read_bytes())
        write_json(path/'air_voicepack.json', {'project_id':'other'})
        with self.assertRaisesRegex(ProjectError, 'ID 冲突'):
            self.store.load_project(path)
        self.assertEqual(before, (path/'project.json').read_bytes())

    def test_rename_and_same_id_locations(self):
        import shutil
        path = self.create()
        identity = self.store.load_project(path)['project_id']
        self.store.record_opened(path)
        renamed = self.root/'改名 空格'
        path.rename(renamed)
        self.assertTrue(self.store.list_recent_details(include_unavailable=True)[0].error)
        self.store.relocated(path, renamed, identity)
        copy_path = self.root/'独立位置 副本'
        shutil.copytree(renamed, copy_path)
        self.store.record_opened(copy_path)
        self.assertEqual(set(self.store.locations_for_id(identity)), {renamed,copy_path})
        with self.assertRaises(ProjectError):
            self.store.relocated(renamed, copy_path, 'incorrect')

    def test_relative_external_and_escape(self):
        path = self.create()
        paths = ProjectPaths(path)
        internal = paths.reference(path/'音频/x.wav')
        external = paths.reference(self.root/'外部.wav')
        self.assertEqual(paths.resolve(internal), path/'音频/x.wav')
        self.assertEqual(paths.resolve(external), self.root/'外部.wav')
        with self.assertRaises(ProjectPathError):
            paths.resolve({'kind':'internal','path':'../x.wav'})

    def test_land_has_no_language_lyrics_containers(self):
        path = self.create('land')
        config = self.store.load_project(path)
        self.assertEqual(config['language'], 'jp')
        self.assertNotIn('lyrics_languages', config)
        self.assertFalse((path/'lyrics/jp').exists())

    def test_unsupported_or_missing_identity(self):
        path = self.create()
        config = self.store.load_project(path)
        config.pop('project_id')
        write_json(path/'project.json', config)
        with self.assertRaisesRegex(ProjectError,'缺少项目 ID'):
            self.store.load_project(path)

    def test_external_provenance_is_not_another_owner(self):
        path = self.create()
        identity = self.store.load_project(path)['project_id']
        write_json(path/'audio_tracks.json', {'records': {'x': {'project_id':identity,
            'external_model_provenance': {'project_id':'source_project'}}}})
        self.assertEqual(self.store.load_project(path)['project_id'],identity)
        write_json(path/'audio_tracks.json', {'records': {'x': {'project_id':'wrong_owner'}}})
        with self.assertRaisesRegex(ProjectError,'ID 冲突'):
            self.store.load_project(path)
