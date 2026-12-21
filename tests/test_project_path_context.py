"""Per-task relocation snapshots retain integrity while avoiding per-field JSON I/O."""
import copy
import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import project_relocation as relocation


class ProjectPathContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name) / '项目 空格'
        self.root.mkdir()
        self.old = Path(self.temp.name) / '原位置'
        self.config = {'project_id': 'project-one', 'layout_version': 2,
                       'recorded_root': str(self.old)}
        self.write_config()

    def write_config(self):
        (self.root / 'project.json').write_text(json.dumps(self.config), encoding='utf-8')

    def record(self, count=1):
        names = [str(self.old / 'audio' / ('sample-%d.wav' % index)) for index in range(count)]
        return {'request': {'project_path': str(self.old), 'expected_outputs': names,
                            'inputs': {'ref_audio_path': names[0]}},
                'task_dir': str(self.old / 'tasks' / 'one'), 'outputs': names,
                'result_data': {'outputs': names, 'items': [{'path': names[0]}]}}

    def proof(self, **changes):
        proof = {'schema_version': 1, 'project_id': self.config['project_id'],
                 'source_root': str(self.old), 'destination_root': str(self.root),
                 'files': {'audio/sample-0.wav': {'destination': 'new/audio.wav',
                           'sha256': hashlib.sha256(b'actual audio').hexdigest()}}}
        proof.update(changes)
        data = json.dumps(proof).encode()
        (self.root / 'proof.json').write_bytes(data)
        self.config.update(recorded_root=str(self.root), relocation_proof='proof.json',
                           relocation_proof_sha256=hashlib.sha256(data).hexdigest())
        self.write_config()
        return proof

    def test_many_output_fields_read_one_consistent_descriptor(self):
        record = self.record(224)
        original = copy.deepcopy(record)
        reads = []
        original_read = Path.read_bytes
        def read(path):
            if path == self.root / 'project.json':
                reads.append(str(path))
            return original_read(path)
        with patch.object(Path, 'read_bytes', read):
            result = relocation.task_record_view(self.root, record)
        self.assertEqual(len(reads), 2, 'snapshot plus final consistency read, independent of output count')
        self.assertEqual(result['outputs'][223], str(self.root / 'audio/sample-223.wav'))
        self.assertEqual(result['result_data']['items'][0]['path'], str(self.root / 'audio/sample-0.wav'))
        self.assertEqual(record, original)

    def test_zero_outputs_never_writes_or_discards_consistency_guard(self):
        record = {'request': {'project_path': str(self.old), 'inputs': {}, 'expected_outputs': []},
                  'task_dir': str(self.old / 'tasks/empty'), 'outputs': [], 'result_data': {}}
        original = copy.deepcopy(record)
        descriptor = (self.root / 'project.json').read_bytes()
        with patch.object(relocation._ProjectPathContext, 'verify_unchanged',
                          autospec=True, side_effect=relocation._ProjectPathContext.verify_unchanged) as verify:
            result = relocation.task_record_view(self.root, record)
        self.assertEqual(verify.call_count, 1)
        self.assertEqual(result['outputs'], [])
        self.assertEqual(record, original)
        self.assertEqual((self.root / 'project.json').read_bytes(), descriptor)

    def test_descriptor_change_mid_record_rejected(self):
        original = relocation.resolve_project_path
        calls = []
        def resolve(*args, **kwargs):
            result = original(*args, **kwargs)
            if not calls:
                calls.append(True)
                self.config['recorded_root'] = str(self.root / 'other')
                self.write_config()
            return result
        with patch.object(relocation, 'resolve_project_path', resolve):
            with self.assertRaisesRegex(relocation.ProjectRelocationError, '描述.*变化'):
                relocation.task_record_view(self.root, self.record())

    def test_proof_hash_and_project_ownership_remain_required(self):
        self.proof()
        (self.root / 'proof.json').write_bytes(b'changed')
        with self.assertRaisesRegex(relocation.ProjectRelocationError, '证明已改变'):
            relocation.task_record_view(self.root, self.record())
        self.proof(project_id='another-project')
        with self.assertRaisesRegex(relocation.ProjectRelocationError, '归属错误'):
            relocation.task_record_view(self.root, self.record())

    def test_expected_sha_still_checks_actual_bytes(self):
        self.proof()
        target = self.root / 'new/audio.wav'
        target.parent.mkdir()
        target.write_bytes(b'actual audio')
        digest = hashlib.sha256(b'actual audio').hexdigest()
        original = self.old / 'audio/sample-0.wav'
        self.assertEqual(relocation.resolve_project_path(self.root, original, expected_sha256=digest), target)
        target.write_bytes(b'corrupt')
        with self.assertRaisesRegex(relocation.ProjectRelocationError, '内容已改变'):
            relocation.resolve_project_path(self.root, original, expected_sha256=digest)

    def test_external_values_not_rewritten_and_new_call_reads_new_descriptor(self):
        record = self.record()
        external = Path(self.temp.name) / '外部模型.pth'
        record['request']['inputs']['gpt_export'] = str(external)
        self.assertEqual(relocation.task_record_view(self.root, record)['request']['inputs']['gpt_export'], str(external))
        self.config['recorded_root'] = str(self.root / 'not-original')
        self.write_config()
        with self.assertRaisesRegex(relocation.ProjectRelocationError, '不属于所选项目'):
            relocation.task_record_view(self.root, record)

    def test_proof_mutation_during_snapshot_rejected(self):
        self.proof()
        context = relocation._ProjectPathContext(self.root)
        (self.root / 'proof.json').write_bytes(b'changed after start')
        with self.assertRaisesRegex(relocation.ProjectRelocationError, '证明.*变化'):
            context.verify_unchanged()

    def test_foreign_context_and_relative_traversal_rejected(self):
        context = relocation._ProjectPathContext(self.root)
        with self.assertRaisesRegex(relocation.ProjectRelocationError, '上下文'):
            relocation.resolve_project_path(self.old, 'file', _context=context)
        with self.assertRaisesRegex(relocation.ProjectRelocationError, '越界'):
            relocation.resolve_project_path(self.root, '../outside', _context=context)


if __name__ == '__main__':
    unittest.main()
