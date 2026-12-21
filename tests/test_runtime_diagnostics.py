"""Instrumentation invariants, not a GPU performance test."""
import hashlib
import inspect
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from voicepack_backend.runtime_diagnostics import recording, timed, span, count, current
from voicepack_backend.storage import file_hash


class RuntimeDiagnosticsTests(unittest.TestCase):
    def test_disabled_preserves_signature_result_and_exception(self):
        @timed("sample")
        def sample(value, *, fail=False):
            if fail:
                raise ValueError("same failure")
            return value
        self.assertEqual(str(inspect.signature(sample)), "(value, *, fail=False)")
        self.assertEqual(sample(42), 42)
        with self.assertRaisesRegex(ValueError, "same failure"):
            sample(42, fail=True)
        self.assertIsNone(current())

    def test_nested_inclusive_and_exclusive_have_no_double_count(self):
        with recording({"request_id": "example"}) as measure:
            with span("parent"):
                with span("child"):
                    count("enumerated", 7)
                with span("child2"):
                    count("enumerated", 4)
        data = measure.report()
        parent, child, child2 = data["spans"]
        self.assertEqual(parent["parent"], None)
        self.assertEqual(child["parent"], parent["id"])
        self.assertAlmostEqual(parent["inclusive_seconds"], parent["exclusive_seconds"] + child["inclusive_seconds"] + child2["inclusive_seconds"])
        self.assertEqual(data["counters"], {"enumerated": 11})

    def test_sha_counts_actual_application_reads_with_same_digest(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "data.bin"
            data = b"a" * (1024 * 1024 + 17)
            path.write_bytes(data)
            expected = hashlib.sha256(data).hexdigest()
            self.assertEqual(file_hash(path), expected)
            with recording() as measure:
                with span("first"):
                    self.assertEqual(file_hash(path), expected)
                with span("second"):
                    self.assertEqual(file_hash(path), expected)
            rows = measure.report()["hash_reads"]
            for name in ("first", "second"):
                self.assertEqual(rows[name]["bytes_read"], len(data))
                self.assertEqual(rows[name]["read_calls"], 3)  # two chunks plus EOF
                self.assertEqual(rows[name]["hash_calls"], 1)
                self.assertEqual(rows[name]["failures"], 0)

    def test_failure_propagates_and_observation_scope_resets(self):
        with recording() as outer:
            with self.assertRaises(FileNotFoundError):
                with span("missing"):
                    file_hash(Path("nonexistent-runtime-diagnostics-file"))
            with recording() as inner:
                count("inside", 1)
            self.assertIs(current(), outer)
        self.assertIsNone(current())
        row = outer.report()["hash_reads"]["missing"]
        self.assertEqual(row["failures"], 1)
        self.assertEqual(row["bytes_read"], 0)
        self.assertEqual(outer.report()["spans"][0]["outcome"], "FileNotFoundError")
        self.assertEqual(inner.report()["counters"], {"inside": 1})

    def test_instrumentation_does_not_skip_same_file_second_read(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "module.txt"
            path.write_bytes(b"first")
            with recording() as measure:
                first = file_hash(path)
                path.write_bytes(b"other")
                second = file_hash(path)
            self.assertNotEqual(first, second)
            self.assertEqual(measure.report()["hash_reads"]["unscoped"]["hash_calls"], 2)


class HostDiagnosticsBoundaryTests(unittest.TestCase):
    """Mocked protocol/IO failures; no GSV or actual model process is started."""

    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="诊断边界 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.session = self.root / "session"
        self.session.mkdir()
        self.command = {"request_id": "request-one", "command": "execute",
                        "request_path": str(self.root / "not-validated" / "request.json")}

    def host(self, operation):
        from types import SimpleNamespace
        from unittest.mock import Mock
        return SimpleNamespace(session_id="session-one", generation=1, directory=self.session,
                               _operation=operation, native_log=Mock())

    def test_rejected_request_uses_only_private_session_diagnostics(self):
        from unittest.mock import Mock
        from voicepack_backend import resident_worker
        host = self.host(Mock(side_effect=ValueError("original request failure")))
        with patch.object(resident_worker, "enabled", return_value=True), \
                patch.object(resident_worker, "write_json") as write:
            with self.assertRaisesRegex(ValueError, "original request failure"):
                resident_worker.SessionHost.operation(host, self.command)
        write.assert_called_once()
        destination = Path(write.call_args.args[0])
        self.assertTrue(destination.is_relative_to(self.session / "diagnostics"))
        self.assertNotEqual(destination.parent, Path(self.command["request_path"]).parent)
        self.assertFalse(Path(self.command["request_path"]).parent.exists())

    def test_failed_new_request_cannot_reuse_previous_validated_task_directory(self):
        from unittest.mock import Mock
        from voicepack_backend import resident_worker
        host = self.host(Mock(side_effect=ValueError("new rejected request")))
        previous = self.root / "previous-task"
        host._diagnostic_task_dir = previous
        with patch.object(resident_worker, "enabled", return_value=True), \
                patch.object(resident_worker, "write_json") as write:
            with self.assertRaisesRegex(ValueError, "new rejected request"):
                resident_worker.SessionHost.operation(host, self.command)
        write.assert_called_once()
        destination = Path(write.call_args.args[0])
        self.assertTrue(destination.is_relative_to(self.session / "diagnostics"))
        self.assertFalse(destination.is_relative_to(previous))

    def test_diagnostics_and_secondary_logging_failure_preserve_success(self):
        from unittest.mock import Mock
        from voicepack_backend import resident_worker
        host = self.host(Mock(return_value=True))
        host.native_log.side_effect = RuntimeError("secondary diagnostic log failed")
        with patch.object(resident_worker, "enabled", return_value=True), \
                patch.object(resident_worker, "write_json", side_effect=PermissionError("diagnostic denied")):
            self.assertIs(resident_worker.SessionHost.operation(host, self.command), True)
        host._operation.assert_called_once_with(self.command)
        host.native_log.assert_called_once()

    def test_diagnostics_and_secondary_logging_failure_preserve_original_error(self):
        from unittest.mock import Mock
        from voicepack_backend import resident_worker
        host = self.host(Mock(side_effect=ValueError("original request failure")))
        host.native_log.side_effect = RuntimeError("secondary diagnostic log failed")
        with patch.object(resident_worker, "enabled", return_value=True), \
                patch.object(resident_worker, "write_json", side_effect=PermissionError("diagnostic denied")):
            with self.assertRaisesRegex(ValueError, "original request failure"):
                resident_worker.SessionHost.operation(host, self.command)
        host._operation.assert_called_once_with(self.command)

    def test_successfully_validated_context_controls_task_diagnostic_destination(self):
        from unittest.mock import Mock
        from voicepack_backend import resident_worker
        host = self.host(Mock())
        validated = self.root / "validated-task"

        def operation(command):
            host._diagnostic_task_dir = validated
            return True

        host._operation.side_effect = operation
        with patch.object(resident_worker, "enabled", return_value=True), \
                patch.object(resident_worker, "write_json") as write:
            self.assertIs(resident_worker.SessionHost.operation(host, self.command), True)
        write.assert_called_once()
        self.assertEqual(Path(write.call_args.args[0]), validated / "runtime_diagnostics.json")


if __name__ == "__main__":
    unittest.main()
