import tempfile
import unittest
from pathlib import Path

from voicepack_backend.readable_model_exports import name_verified_exports
from voicepack_backend.project_paths import inference_output_directory, project_descriptor_path, owned_generated_path
from voicepack_backend.storage import write_json


class CompactModelExportsTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        self.sid, self.tid = 'speaker1', 'task1'
        self.config = {'schema_version': 2, 'layout_version': 2, 'storage_profile': 'compact-v1',
            'project_id': 'project1', 'category': 'land', 'name': '项目', 'language': 'zh',
            'speakers': [{'id': self.sid, 'name': '银狼', 'resource_dir': '银狼'}]}
        write_json(self.root / 'info/project.json', self.config)
        self.request = {'project_path': str(self.root), 'project_id': 'project1',
            'speaker_id': self.sid, 'task_id': self.tid, 'kind': 'sovits_train', 'gsv_version': 'v4'}

    def test_verified_final_and_previous_epoch_are_renamed_without_copying(self):
        a, b = self.root/'vp_e5.pth', self.root/'vp_e10.pth'
        a.write_bytes(b'epoch5'); b.write_bytes(b'epoch10')
        receipt = {'validated': True, 'final_export': str(b), 'final_exports': [str(b)],
            'export_epochs': {str(a): 5, str(b): 10}, 'final_checkpoint': 'unchanged'}
        files, updated = name_verified_exports(self.request, [str(a), str(b)], receipt)
        self.assertEqual([Path(p).name for p in files], ['银狼_e5.pth', '银狼_e10.pth'])
        self.assertEqual([Path(p).read_bytes() for p in files], [b'epoch5', b'epoch10'])
        self.assertFalse(a.exists()); self.assertFalse(b.exists())
        self.assertEqual(updated['final_export'], files[1])
        self.assertEqual(updated['export_epochs'][files[1]], 10)
        self.assertEqual(receipt['final_export'], str(b))

    def test_collision_keeps_both_validated_original_and_old_export(self):
        source = self.root/'vp_e10.pth'; source.write_bytes(b'new')
        old = self.root/'银狼_e10.pth'; old.write_bytes(b'old')
        with self.assertRaisesRegex(ValueError, '冲突'):
            name_verified_exports(self.request, [str(source)], {'final_export': str(source),
                                                               'export_epochs': {str(source): 10}})
        self.assertEqual(source.read_bytes(), b'new'); self.assertEqual(old.read_bytes(), b'old')

    def test_receipt_epoch_is_required_and_old_unversioned_file_is_not_changed(self):
        old = self.root/'银狼.ckpt'; old.write_bytes(b'old')
        source = self.root/'opaque.ckpt'; source.write_bytes(b'new')
        receipt = {'final_export': str(source)}
        with self.assertRaisesRegex(ValueError, '轮次'):
            name_verified_exports(self.request, [str(source)], receipt)
        receipt['export_epochs'] = {str(source): 20}
        files, updated = name_verified_exports(self.request, [str(source)], receipt)
        self.assertEqual(Path(files[0]).name, '银狼_e20.ckpt')
        self.assertEqual(updated['final_exports'], files)
        self.assertEqual(old.read_bytes(), b'old')

    def test_legacy_names_and_route_remain_unchanged(self):
        self.config.pop('storage_profile')
        project_descriptor_path(self.root).rename(self.root/'project.json')
        write_json(self.root/'project.json', self.config)
        receipt = {'final_export': 'vp.pth'}
        self.assertEqual(name_verified_exports(self.request, ['vp.pth'], receipt), (['vp.pth'], receipt))
        self.assertEqual(inference_output_directory(self.request).name, self.tid)

    def test_flat_raw_ownership_uses_speaker_and_task_prefix(self):
        raw = inference_output_directory(self.request)
        self.assertNotEqual(raw.name, self.tid)
        valid = raw / (self.sid + '__' + self.tid + '__item_0001.wav')
        self.assertEqual(owned_generated_path(self.root, self.sid, valid, self.tid), valid.resolve())
        for wrong in ['other__task1__item_0001.wav', 'speaker1__other__item_0001.wav']:
            with self.assertRaises(ValueError):
                owned_generated_path(self.root, self.sid, raw / wrong, self.tid)


if __name__ == '__main__':
    unittest.main()
