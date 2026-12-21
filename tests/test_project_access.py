import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

from voicepack_backend.project_access import (ProjectBusyError, access_state,
    migration_barrier, project_write_scope, project_writer)
from voicepack_backend.storage import write_json


class ProjectAccessTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        (self.root / "project.json").write_text('{}', encoding='utf-8')

    def test_shared_writers_and_nested_atomic_save(self):
        errors = []
        with project_write_scope(self.root):
            write_json(self.root / 'one.json', {'value': 1})
            def other():
                try:
                    with project_write_scope(self.root):
                        write_json(self.root / 'two.json', {'value': 2})
                except Exception as exc:
                    errors.append(exc)
            thread = threading.Thread(target=other)
            thread.start(); thread.join(5)
            self.assertFalse(thread.is_alive())
        self.assertEqual(errors, [])

    def test_migration_rejects_active_writer_and_does_not_steal(self):
        with project_write_scope(self.root):
            with self.assertRaises(ProjectBusyError):
                with migration_barrier(self.root, 'm1'):
                    self.fail('must not acquire')
        self.assertEqual(access_state(self.root)['state'], 'writable')

    def test_barrier_blocks_cross_process_before_any_resource_write(self):
        target = self.root / 'resource.bin'
        script = "from pathlib import Path; from voicepack_backend.project_access import project_write_scope; import sys\nwith project_write_scope(sys.argv[1]):\n Path(sys.argv[2]).write_bytes(b'bad')\n"
        with migration_barrier(self.root, 'm1'):
            child = subprocess.Popen([sys.executable, '-c', script, str(self.root), str(target)],
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     encoding='utf-8', env=dict(os.environ, PYTHONIOENCODING='utf-8'))
            stdout, stderr = child.communicate(timeout=10)
            self.assertNotEqual(child.returncode, 0)
            self.assertIn('ProjectBusyError', stderr)
            self.assertFalse(target.exists())
            with self.assertRaises(ProjectBusyError):
                write_json(self.root / 'late.json', {'late': True})
        write_json(self.root / 'late.json', {'late': False})

    def test_failed_migration_releases_but_published_source_is_read_only(self):
        with self.assertRaises(RuntimeError):
            with migration_barrier(self.root, 'm1'):
                raise RuntimeError('cancel')
        self.assertEqual(access_state(self.root)['state'], 'writable')
        with migration_barrier(self.root, 'm2') as state:
            state.update(state='relocated', destination='not-used-in-test')
        with self.assertRaises(ProjectBusyError):
            write_json(self.root / 'late.json', {})
        self.assertFalse((self.root / 'late.json').exists())

    def test_interrupted_barrier_requires_matching_explicit_resume(self):
        (self.root / '.vocalis-access.json').write_text(json.dumps({'state':'migrating','migration_id':'m1'}))
        with self.assertRaises(ProjectBusyError):
            with migration_barrier(self.root, 'm2', resume=True):
                pass
        with migration_barrier(self.root, 'm1', resume=True):
            self.assertEqual(access_state(self.root)['state'], 'migrating')
        self.assertEqual(access_state(self.root)['state'], 'writable')

    def test_decorator_protects_copy_before_index_write(self):
        @project_writer()
        def mutation(project_path):
            (Path(project_path) / 'audio.wav').write_bytes(b'not-a-real-audio')
            write_json(Path(project_path) / 'index.json', {})
        with migration_barrier(self.root, 'm1'):
            with self.assertRaises(ProjectBusyError):
                mutation(self.root)
        self.assertFalse((self.root / 'audio.wav').exists())


if __name__ == '__main__':
    unittest.main()
