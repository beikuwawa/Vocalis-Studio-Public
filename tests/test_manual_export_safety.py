"""Late publication guards; real FFmpeg plus explicit mutation/I/O stubs."""
import json
from pathlib import Path
import unittest
from unittest import mock

from tests import test_manual_export as fixtures
from voicepack_backend import audio_export, manual_audio_processing
from voicepack_backend.audio_export import get_export_record, read_manual_failures
from voicepack_backend.storage import file_hash, read_json, write_json


class ManualExportSafetyTests(unittest.TestCase):
    def setUp(self):
        # Reuse the ownership/crop fixture without collecting its tests again.
        self.fixture = fixtures.ManualExportTests(methodName="runTest")
        self.addCleanup(self.fixture.doCleanups)
        self.fixture.setUp()

    def confirmed(self):
        case = self.fixture
        preview, failure = case.preview(gain=0.)
        arguments = case.confirmed_arguments(preview, failure=failure)
        target, digest = case.prior_target()
        arguments.update(replace_existing=True, expected_targets={str(target): digest})
        return preview, failure, arguments, target, digest

    def write_settings(self, **changes):
        case = self.fixture
        write_json(case.project / "export_settings.json", {"schema_version": 1, "revision": 1,
            "settings": dict(case.settings, **changes)})

    def assert_rejected(self, result, target, previous_sha, error_fragment):
        case = self.fixture
        self.assertEqual(result["stats"]["exported"], 0, result)
        self.assertEqual(result["stats"]["failed"], 1)
        self.assertIn(error_fragment, result["failures"][0]["error"])
        self.assertEqual(file_hash(target), previous_sha)
        self.assertIsNone(get_export_record(case.project, case.items[0]))
        self.assertTrue(read_manual_failures(case.project))
        case.assert_generation_unchanged()

    def test_component_change_after_first_confirmation_cannot_publish_identical_audio(self):
        """Only the late component hash is stubbed; all audio scans stay real."""
        case = self.fixture
        preview, _, arguments, target, previous_sha = self.confirmed()
        scope = arguments["manual_confirmation"][case.items[0]["item_id"]]["scope"]
        self.assertEqual(scope["component_sha256"], file_hash(case.ffmpeg))
        changed = [False]
        actual_hash = audio_export.file_hash
        actual_processor = manual_audio_processing.process_manual_audio
        generated = []

        def processor(*args, **kwargs):
            result = actual_processor(*args, **kwargs)
            generated.append(result["sha256"])
            return result

        def hash_after_component_change(path):
            if changed[0] and Path(path).resolve() == case.ffmpeg.resolve():
                return "0" * 64
            return actual_hash(path)

        def guard(_item):
            changed[0] = True
            return True

        with mock.patch.object(manual_audio_processing, "process_manual_audio", side_effect=processor), \
                mock.patch.object(audio_export, "file_hash", side_effect=hash_after_component_change):
            result = case.export(**arguments, publication_guard=guard)
        self.assertTrue(changed[0])
        self.assertEqual(generated, [preview["export_sha256"]], "输出相同也不能复用已变更组件的确认")
        self.assert_rejected(result, target, previous_sha, "组件")

    def test_settings_change_after_first_confirmation_is_checked_before_publication(self):
        case = self.fixture
        _, _, arguments, target, previous_sha = self.confirmed()
        self.write_settings()
        calls = [0]

        def guard(_item):
            calls[0] += 1
            self.write_settings(channels=2)
            return True

        result = case.export(**arguments, publication_guard=guard)
        self.assertGreater(calls[0], 0, "变化应发生在第一次手动确认之后")
        self.assert_rejected(result, target, previous_sha, "设置")

    def test_settings_change_while_backup_is_copied_cannot_replace_previous_file(self):
        """The final confirmation must run after preservation of the old file."""
        case = self.fixture
        _, _, arguments, target, previous_sha = self.confirmed()
        self.write_settings()
        actual_copy = audio_export.shutil.copyfile
        changed = [False]

        def copy_then_change_settings(source, destination, *args, **kwargs):
            result = actual_copy(source, destination, *args, **kwargs)
            if ".backups" in Path(destination).parts:
                changed[0] = True
                self.write_settings(target_lufs=-12.)
            return result

        with mock.patch.object(audio_export.shutil, "copyfile", side_effect=copy_then_change_settings):
            result = case.export(**arguments)
        self.assertTrue(changed[0], "先真实保留旧文件，再改变设置")
        self.assert_rejected(result, target, previous_sha, "设置")

    def test_persisted_unmeasurable_failure_has_verified_duration_and_finite_json(self):
        failure = self.fixture.automatic_failure()
        self.assertEqual(failure["category"], "valid_unmeasurable_loudness")
        self.assertAlmostEqual(failure["source_duration"], .3, places=9)
        for key in ("source_specification", "prepared_specification"):
            self.assertEqual(failure["details"][key]["frames"], 14400)
            self.assertAlmostEqual(failure["details"][key]["duration"], .3, places=9)
        json.dumps(failure, allow_nan=False)

    def test_manual_diagnostic_io_failure_remains_oserror_and_nonremediable(self):
        case = self.fixture
        original_write = manual_audio_processing.write_json
        failed = [False]
        work = case.project / "isolated manual storage failure"

        def fail_success_once(path, value):
            if Path(path).name == "measurement.json" and value.get("accepted") and not failed[0]:
                failed[0] = True
                raise OSError("模拟手动最终诊断暂不可写")
            return original_write(path, value)

        with mock.patch.object(manual_audio_processing, "write_json", side_effect=fail_success_once):
            with self.assertRaisesRegex(OSError, "暂不可写"):
                manual_audio_processing.process_manual_audio(case.items[0]["audio_path"], work,
                    case.settings, case.ffmpeg, manual_parameters={"gain_db": 0.})
        self.assertTrue(failed[0])
        diagnostic = read_json(work / "measurement.json")
        self.assertFalse(diagnostic["accepted"])
        self.assertFalse(diagnostic["remediable"])
        self.assertEqual(diagnostic["failure_category"], "processing_error")
        case.assert_generation_unchanged()


if __name__ == "__main__":
    unittest.main()
