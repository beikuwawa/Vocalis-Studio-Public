"""Small real module/file observations; no GSV models or GPU execution."""
import importlib.util
import io
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from voicepack_backend import resident_environment, resident_worker
from voicepack_backend.runtime_diagnostics import recording
from voicepack_backend.storage import file_hash, write_json


class ResidentIncrementalEnvironmentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="resident incremental ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.resource = self.root / "resource.txt"
        self.resource.write_text("resource fixture", encoding="utf-8")
        self.environment = resident_environment.ResidentEnvironment(self.root, self.root, self.root, self.root)
        resources = patch.object(self.environment, "_resource_files",
                                 side_effect=lambda: set(self.root.glob("resource*.txt")))
        resources.start()
        self.addCleanup(resources.stop)
        self.module = self.root / "initial.py"
        self.module.write_text("VALUE = 1\n", encoding="utf-8")
        self.load_module(self.module)
        config = self.root / "session.json"
        write_json(config, {"session_id": "fixture", "session_generation": 1, "session_dir": str(self.root)})
        self.host = resident_worker.SessionHost(config)
        self.addCleanup(self.host.log_handle.close)
        self.addCleanup(self.host.events_handle.close)
        self.host.protocol_stream = io.StringIO()
        self.host.engine = SimpleNamespace(timings={}, identity={})
        self.host.environment_identity = self.environment
        self.environment.capture()
        self.environment.capture_new_loaded()

    def load_module(self, path):
        name = "vocalis_environment_fixture_" + uuid.uuid4().hex
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        sys.modules[name] = module
        self.addCleanup(sys.modules.pop, name, None)
        spec.loader.exec_module(module)
        return module

    def test_stable_exit_does_not_scan_verify_hash_normalize_or_write(self):
        with patch.object(self.environment, "verify", side_effect=AssertionError("second verification")), \
                patch.object(self.environment, "_resource_files", side_effect=AssertionError("second resource scan")), \
                patch.object(self.environment, "_stat", side_effect=AssertionError("second file gate")), \
                patch.object(self.environment._path_resolver, "resolve", side_effect=AssertionError("repeat normalization")), \
                patch.object(resident_environment, "file_hash", side_effect=AssertionError("repeat hash")), \
                patch.object(resident_worker, "write_json", wraps=resident_worker.write_json) as writes:
            self.host._capture_environment({})
            self.host._capture_environment({})
        self.assertEqual(writes.call_count, 0)

    def test_new_real_import_is_captured_once_and_written_once(self):
        added = self.root / "new_module.py"
        added.write_text("VALUE = 42\n", encoding="utf-8")
        imported = self.load_module(added)
        self.assertEqual(imported.VALUE, 42)
        with patch.object(resident_environment, "file_hash", wraps=resident_environment.file_hash) as hashes, \
                patch.object(self.environment._path_resolver, "resolve",
                             wraps=self.environment._path_resolver.resolve) as resolves, \
                patch.object(self.environment, "_resource_files", side_effect=AssertionError("exit resource scan")), \
                patch.object(resident_worker, "write_json", wraps=resident_worker.write_json) as writes:
            self.host._capture_environment({})
            self.host._capture_environment({})
        self.assertEqual([Path(call.args[0]) for call in hashes.call_args_list], [added])
        self.assertEqual([Path(call.args[0]) for call in resolves.call_args_list], [added])
        self.assertEqual(writes.call_count, 1)
        self.assertEqual(self.environment.files[str(added)]["sha256"], file_hash(added))

    def test_existing_module_changes_are_rejected_at_next_entry(self):
        self.module.write_text("VALUE = 99999\n", encoding="utf-8")
        self.assertIsNone(self.environment.capture_new_loaded())
        with self.assertRaises(resident_environment.ResidentEnvironmentChanged):
            self.environment.verify()

    def test_large_file_capture_keeps_exact_digest_and_diagnostics(self):
        large = self.root / "large_binary.dll"
        large.write_bytes(b"a" * (8 * 1024 * 1024))
        with recording() as measurement:
            self.environment._capture_files({large}, set())
            rows = measurement.report()["hash_reads"]
        entry = self.environment.files[str(large)]
        self.assertEqual(entry["sha256"], file_hash(large))
        self.assertEqual(rows["resident.environment.capture_files"]["bytes_read"], large.stat().st_size)
        self.assertEqual(rows["resident.environment.capture_files"]["hash_calls"], 1)

    def test_large_file_changed_while_hashing_is_rejected(self):
        large = self.root / "large_binary.dll"
        large.write_bytes(b"a" * (8 * 1024 * 1024))

        def mutate(path):
            result = file_hash(path)
            with path.open("ab") as handle:
                handle.write(b"x")
            return result

        with patch.object(resident_environment, "file_hash", side_effect=mutate):
            with self.assertRaises(resident_environment.ResidentEnvironmentChanged):
                self.environment._capture_files({large}, set())
        self.assertNotIn(str(large), self.environment.files)

    def test_new_resource_is_rejected_at_next_entry(self):
        (self.root / "resource_added.txt").write_text("new dictionary", encoding="utf-8")
        self.assertIsNone(self.environment.capture_new_loaded())
        with self.assertRaisesRegex(resident_environment.ResidentEnvironmentChanged, "资源集合"):
            self.environment.verify()


if __name__ == "__main__":
    unittest.main()
