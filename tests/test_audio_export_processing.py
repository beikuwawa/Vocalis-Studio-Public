"""Export lifecycle fixtures, plus real isolated FFmpeg file processing."""
import array
import copy
import math
import json
import subprocess
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest import mock

from voicepack_backend import air_voicepack as air, audio_processing
from voicepack_backend.audio_export import (export_audio_items, export_record_is_current,
    get_export_record, item_export_key, read_export_records)
from voicepack_backend.audio_processing import (DEFAULT_PROCESSING, _filter, _measurement,
    pcm16_info, process_audio, settings_hash)
from voicepack_backend.project_paths import project_record
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_backend.tool_paths import get_tool_paths


def wav_fixture(path, rate=48000, channels=1, seconds=.4, silence=False, phase=0):
    path.parent.mkdir(parents=True, exist_ok=True)
    data = array.array("h")
    for frame in range(int(rate * seconds)):
        value = 0 if silence else round(8000 * math.sin(2 * math.pi * 440 * frame / rate + phase))
        data.extend([value] * channels)
    with wave.open(str(path), "wb") as audio:
        audio.setnchannels(channels)
        audio.setsampwidth(2)
        audio.setframerate(rate)
        audio.writeframes(data.tobytes())
    return path


class AudioConfiguredExportTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="export 中文 space ")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.project = self.root / "项目 工作区"
        self.speaker = self.project / "speakers/speaker1"
        self.ffmpeg = get_tool_paths().export_ffmpeg
        if not Path(self.ffmpeg).is_file():
            self.skipTest("隔离导出 FFmpeg 尚未部署")
        self.settings = dict(DEFAULT_PROCESSING, loudness_enabled=False)
        self.items = []
        for index, rate in enumerate((32000, 48000), 1):
            path = wav_fixture(self.speaker / ("audio/generated/task1/item%d.wav" % index), rate=rate)
            self.items.append({"item_id": "item%d" % index, "audio_path": str(path), "sha256": file_hash(path),
                "speaker_id": "speaker1", "task_id": "task1", "status": "succeeded", "filename": "%04d.wav" % index,
                "text": "明确标记的合成测试夹具", "language": "zh"})
        write_json(self.speaker / "tasks/task1/state.json", {"task_id": "task1", "status": "succeeded",
            "request": {"project_id": "p1", "project_path": str(self.project), "speaker_id": "speaker1"},
            "result_data": {"items": self.items}})
        self.destination = self.project / "exports/air/zh"

    def export(self, items=None, **kwargs):
        return export_audio_items(self.items if items is None else items, self.destination,
            project_path=self.project, project_id="p1", speaker_id="speaker1", task_id="task1",
            settings=self.settings, ffmpeg_path=self.ffmpeg, **kwargs)

    def test_per_source_rates_specs_records_and_no_accumulation(self):
        source_hashes = [file_hash(item["audio_path"]) for item in self.items]
        result = self.export()
        self.assertEqual(result["stats"]["exported"], 2)
        self.assertEqual([row["sample_rate"] for row in result["items"]], [32000, 48000])
        self.assertEqual([pcm16_info(row["audio_path"])["channels"] for row in result["items"]], [1, 1])
        expected = {row["audio_path"]: row["export_sha256"] for row in result["items"]}
        repeated = self.export(replace_existing=True, expected_targets=expected)
        self.assertEqual([r["export_sha256"] for r in repeated["items"]], [r["export_sha256"] for r in result["items"]])
        self.assertEqual(source_hashes, [file_hash(item["audio_path"]) for item in self.items])
        for row, item in zip(repeated["items"], self.items):
            self.assertTrue(Path(row["backup_path"]).is_file())
            record = get_export_record(self.project, item)
            self.assertTrue(export_record_is_current(record, item, self.settings, verify_file=True))
        self.assertEqual(len(read_export_records(self.project)["records"]), 2)

    def test_requested_rate_and_stereo_measured_from_final_layout(self):
        self.settings.update(sample_rate=22050, channels=2)
        result = self.export([self.items[0]])
        self.assertEqual(result["stats"]["exported"], 1)
        info = pcm16_info(result["items"][0]["audio_path"])
        self.assertEqual((info["sample_rate"], info["channels"], info["sample_width"]), (22050, 2, 2))

    def test_one_bad_row_does_not_erase_other_success(self):
        self.items[0]["sha256"] = "wrong"
        result = self.export()
        self.assertEqual(result["stats"], {"selected": 2, "exported": 1, "failed": 1, "unprocessed": 0})
        self.assertIn("已验证任务条目", result["failures"][0]["error"])
        self.assertFalse((self.destination / "0001.wav").exists())
        self.assertTrue((self.destination / "0002.wav").exists())

    def test_second_private_directory_failure_keeps_published_success(self):
        source_hashes = [file_hash(item["audio_path"]) for item in self.items]
        previous_target = wav_fixture(self.destination / "0002.wav", phase=.8)
        previous_sha = file_hash(previous_target)
        export_id = "private_directory_failure"
        original_mkdir = Path.mkdir
        def fail_second_item(path, *args, **kwargs):
            if path.name == "item_0002" and path.parent.name == export_id:
                raise OSError("第二项私有目录无法创建")
            return original_mkdir(path, *args, **kwargs)
        with mock.patch.object(Path, "mkdir", fail_second_item):
            result = self.export(export_id=export_id, replace_existing=True,
                expected_targets={str(self.destination / "0001.wav"): None,
                                  str(previous_target): previous_sha})
        self.assertEqual(result["stats"], {"selected": 2, "exported": 1, "failed": 1, "unprocessed": 0})
        self.assertEqual(result["items"][0]["item_id"], "item1")
        self.assertIn("私有目录无法创建", result["failures"][0]["error"])
        record = get_export_record(self.project, self.items[0])
        self.assertTrue(export_record_is_current(record, self.items[0], self.settings, verify_file=True))
        self.assertFalse(get_export_record(self.project, self.items[1]))
        self.assertEqual(previous_sha, file_hash(previous_target))
        self.assertEqual(source_hashes, [file_hash(item["audio_path"]) for item in self.items])

    def test_conflict_cancel_and_changed_target_never_replace(self):
        result = self.export([self.items[0]])
        target = Path(result["items"][0]["audio_path"])
        before = file_hash(target)
        blocked = self.export([self.items[0]])
        self.assertEqual(blocked["stats"]["exported"], 0)
        self.assertIn("确认", blocked["failures"][0]["error"])
        changed = self.export([self.items[0]], replace_existing=True, expected_targets={str(target): "not-the-old-sha"})
        self.assertIn("已改变", changed["failures"][0]["error"])
        self.assertEqual(before, file_hash(target))

    def test_cancel_between_rows_keeps_first_success_and_registry(self):
        flag = [False]
        def progress(done, total):
            flag[0] = True
        result = self.export(cancelled=lambda: flag[0], progress=progress)
        self.assertTrue(result["cancelled"])
        self.assertEqual(result["stats"]["exported"], 1)
        self.assertEqual(result["stats"]["unprocessed"], 1)
        self.assertTrue(get_export_record(self.project, self.items[0]))
        self.assertFalse(get_export_record(self.project, self.items[1]))

    def test_preview_cache_directory_independent_but_source_verified(self):
        first = self.export([self.items[0]], preview=True)
        self.settings["export_root"] = "somewhere else"
        second = self.export([self.items[0]], preview=True)
        self.assertEqual(first["items"][0]["cache_key"], second["items"][0]["cache_key"])
        self.assertTrue(second["items"][0]["cache_hit"])
        self.assertFalse(self.destination.exists())
        self.assertEqual(read_export_records(self.project)["records"], {})
        Path(second["items"][0]["audio_path"]).write_bytes(b"corrupt")
        repaired = self.export([self.items[0]], preview=True)
        self.assertFalse(repaired["items"][0]["cache_hit"])
        self.assertTrue(pcm16_info(repaired["items"][0]["audio_path"])["frames"])

    def test_source_guard_race_and_registry_failure_rollback(self):
        blocked = self.export([self.items[0]], publication_guard=lambda item: False)
        self.assertEqual(blocked["stats"]["exported"], 0)
        self.assertFalse((self.destination / "0001.wav").exists())
        first = self.export([self.items[0]])
        target = Path(first["items"][0]["audio_path"])
        old_sha = file_hash(target)
        with mock.patch("voicepack_backend.audio_export._register_export", side_effect=OSError("记录不可写")):
            result = self.export([self.items[0]], replace_existing=True, expected_targets={str(target): old_sha})
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertEqual(file_hash(target), old_sha)
        self.assertIn("不可写", result["failures"][0]["error"])

    def test_diagnostic_manifest_failure_keeps_registered_success(self):
        original_write = write_json
        def fail_only_manifests(path, value):
            if Path(path).name == "manifest.json" or Path(path).name.startswith("manifest_"):
                raise OSError("诊断清单被锁定")
            return original_write(path, value)
        with mock.patch("voicepack_backend.audio_export.write_json", side_effect=fail_only_manifests):
            result = self.export()
        self.assertEqual(result["stats"]["exported"], 2)
        self.assertEqual(result["stats"]["failed"], 0)
        self.assertTrue(result["warnings"])
        for item in self.items:
            record = get_export_record(self.project, item)
            self.assertTrue(export_record_is_current(record, item, self.settings, verify_file=True))

    def test_application_components_cannot_be_custom_export_root(self):
        from voicepack_backend.tool_paths import override_tool_paths
        app = self.root / "isolated application"
        app.mkdir()
        with override_tool_paths(app):
            for subdir in ("", "tool/gsv", ".venv", "voicepack_ui", "voicepack_backend", ".git", ".codex", ".agents", ".aws"):
                self.destination = app / subdir
                with self.assertRaisesRegex(ValueError, "应用根|不能导出"):
                    self.export([self.items[0]])
        self.assertEqual(list(app.iterdir()), [])

    def test_original_reference_and_auxiliary_cannot_be_replaced_by_custom_export(self):
        references = self.root / "external 原参考 空格"
        references.mkdir()
        state_path = self.speaker / "tasks/task1/state.json"
        state = read_json(state_path)
        main = wav_fixture(references / "0001.wav", phase=.8)
        auxiliary = wav_fixture(references / "0002.wav", phase=.9)
        frozen = wav_fixture(self.speaker / "tasks/task1/frozen_aux.wav", phase=.9)
        state["request"]["inputs"] = {"source_ref_audio_path": str(main),
            "source_aux_ref_audio_paths": [str(auxiliary)],
            "aux_ref_audio_hashes": [{"path": str(frozen), "source_path": str(auxiliary), "sha256": file_hash(auxiliary)}]}
        state["request"]["parameters"] = {"aux_ref_audio_paths": [str(frozen)]}
        write_json(state_path, state)
        original_hashes = {str(path): file_hash(path) for path in (main, auxiliary, frozen)}
        self.destination = references
        result = self.export(replace_existing=True, expected_targets={str(main): file_hash(main), str(auxiliary): file_hash(auxiliary)})
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertEqual(result["stats"]["failed"], 2)
        self.assertTrue(all("参考" in row["error"] for row in result["failures"]))
        self.assertEqual(original_hashes, {str(path): file_hash(path) for path in (main, auxiliary, frozen)})
        self.assertEqual(read_export_records(self.project)["records"], {})

    def test_two_real_processes_two_projects_same_target_only_one_publishes(self):
        """Real OS lock test; audio is explicitly synthetic test fixture data."""
        other_project = self.root / "other project"
        other_audio = wav_fixture(other_project / "speakers/speaker1/audio/generated/task1/other.wav", phase=1.2)
        second = dict(self.items[0], audio_path=str(other_audio), sha256=file_hash(other_audio))
        write_json(other_project / "speakers/speaker1/tasks/task1/state.json", {"task_id": "task1", "status": "succeeded",
            "request": {"project_id": "p1", "project_path": str(other_project), "speaker_id": "speaker1"},
            "result_data": {"items": [second]}})
        shared = self.root / "shared export"
        shared.mkdir()
        barrier = self.root / "barrier"
        barrier.mkdir()
        script = self.root / "race.py"
        script.write_text('''import sys,time,json
from pathlib import Path
from voicepack_backend.audio_export import export_audio_items
from voicepack_backend.storage import write_json
args=json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
token=args.pop("token");barrier=Path(args.pop("barrier"));first=[True]
def guard(item):
    if first[0]:
        first[0]=False;(barrier/token).touch()
        deadline=time.monotonic()+10
        while len(list(barrier.iterdir()))<2 and time.monotonic()<deadline: time.sleep(.01)
    return True
result=export_audio_items(**args,publication_guard=guard)
write_json(sys.argv[2],result)
''', encoding="utf-8")
        processes, outputs = [], []
        for index, (project, item) in enumerate(((self.project, self.items[0]), (other_project, second))):
            request = self.root / ("request%d.json" % index)
            output = self.root / ("output%d.json" % index)
            write_json(request, {"items": [item], "destination": str(shared), "project_path": str(project),
                "project_id": "p1", "speaker_id": "speaker1", "task_id": "task1", "settings": self.settings,
                "ffmpeg_path": str(self.ffmpeg), "expected_targets": {str(shared / "0001.wav"): None},
                "token": "worker%d" % index, "barrier": str(barrier)})
            environment = dict(__import__("os").environ, PYTHONPATH=str(Path(__file__).resolve().parents[1]))
            process = subprocess.Popen([sys.executable, str(script), str(request), str(output)], env=environment,
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            processes.append(process)
            outputs.append(output)
        try:
            for process in processes:
                stdout, stderr = process.communicate(timeout=25)
                self.assertEqual(process.returncode, 0, stderr.decode("utf-8", errors="replace"))
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                    process.wait()
        results = [read_json(path) for path in outputs]
        self.assertEqual(sum(result["stats"]["exported"] for result in results), 1)
        self.assertEqual(sum(result["stats"]["failed"] for result in results), 1)
        winner = next(result["items"][0] for result in results if result["items"])
        self.assertEqual(file_hash(shared / "0001.wav"), winner["export_sha256"])

    def test_air_edit_or_text_revision_rejects_stale_publication(self):
        item = dict(self.items[0], trigger_id="radar_lock", item_id="radar_lock", audio_id="audio1", text_revision=1)
        state = read_json(self.speaker / "tasks/task1/state.json")
        state["result_data"]["items"].append(item)
        write_json(self.speaker / "tasks/task1/state.json", state)
        draft = air.load_air_store(self.project)
        draft["project_id"] = "p1"
        draft["languages"]["zh"]["order"].append("radar_lock")
        draft["languages"]["zh"]["items"]["radar_lock"] = {"text_revision": 2, "current_audio": item}
        write_json(project_record(self.project, air.STORE_NAME), draft)
        result = self.export([item])
        self.assertEqual(result["stats"]["exported"], 0)
        self.assertIn("修订", result["failures"][0]["error"])

    def test_silence_unpublished_even_when_normalization_disabled(self):
        path = Path(self.items[0]["audio_path"])
        wav_fixture(path, silence=True)
        self.items[0]["sha256"] = file_hash(path)
        state = read_json(self.speaker / "tasks/task1/state.json")
        state["result_data"]["items"][0] = self.items[0]
        write_json(self.speaker / "tasks/task1/state.json", state)
        result = self.export([self.items[0]])
        self.assertIn("静音", result["failures"][0]["error"])
        self.assertFalse((self.destination / "0001.wav").exists())

    def test_changed_file_is_not_a_current_export(self):
        result = self.export([self.items[0]])
        record = result["items"][0]
        self.settings["target_lufs"] = -14
        self.assertFalse(export_record_is_current(record, self.items[0], self.settings))
        self.assertTrue(export_record_is_current(record, self.items[0], verify_file=True))
        Path(record["audio_path"]).unlink()
        self.assertFalse(export_record_is_current(record, self.items[0], verify_file=True))


class ProcessingContractTests(unittest.TestCase):
    def test_tolerance_is_not_lra_and_channels_hash_directory_independent(self):
        settings = dict(DEFAULT_PROCESSING)
        expression = _filter(settings)
        self.assertIn("LRA=50", expression)
        self.assertIn("dual_mono=false", expression)
        self.assertNotIn("LRA=0.5", expression)
        self.assertEqual(settings_hash(settings), settings_hash(dict(settings, export_root="new", revision=900)))
        self.assertNotEqual(settings_hash(settings), settings_hash(dict(settings, channels=2)))

    def test_nonfinite_measurement_never_accepted(self):
        with self.assertRaisesRegex(ValueError, "有限"):
            _measurement('{"input_i":"-inf","input_tp":"-inf","input_lra":"0","input_thresh":"-70"}')

    def test_true_peak_is_strict_and_tolerance_used_on_encoded_output(self):
        """Synthetic measurement stub tests the acceptance gate, not FFmpeg accuracy."""
        ffmpeg = get_tool_paths().export_ffmpeg
        if not ffmpeg.is_file():
            self.skipTest("隔离导出 FFmpeg 尚未部署")
        with tempfile.TemporaryDirectory() as directory:
            source = wav_fixture(Path(directory) / "source.wav")
            bad = '{"input_i":"-10","input_tp":"-0.99","input_lra":"0","input_thresh":"-30"}'
            original_run = audio_processing._run
            def run(binary, args, work, name, cancelled):
                actual = original_run(binary, args, work, name, cancelled)
                # Every new candidate must face the same strict failure. Real
                # encoding supplies complete, valid sources for repair stages.
                if "verify" in name:
                    return bad
                if "crosscheck" in name:
                    return "Summary:\n  Integrated loudness:\n    I: -10.00 LUFS\n  True peak:\n    Peak: -0.99 dBFS\n"
                return actual
            with mock.patch("voicepack_backend.audio_processing._run", side_effect=run):
                with self.assertRaisesRegex(ValueError, "未达到"):
                    process_audio(source, Path(directory) / "work", DEFAULT_PROCESSING, ffmpeg)

    def test_real_ffmpeg_two_pass_finite_final_decode(self):
        ffmpeg = get_tool_paths().export_ffmpeg
        if not ffmpeg.is_file():
            self.skipTest("隔离导出 FFmpeg 尚未部署")
        with tempfile.TemporaryDirectory() as directory:
            source = wav_fixture(Path(directory) / "source.wav", seconds=5)
            result = process_audio(source, Path(directory) / "work", DEFAULT_PROCESSING, ffmpeg)
            self.assertLessEqual(abs(result["measurement"]["integrated_lufs"] + 10), .5)
            self.assertLessEqual(result["measurement"]["true_peak_dbtp"], -1)
            self.assertEqual(result["sample_rate"], 48000)
            self.assertTrue((Path(directory) / "work/04_verify.log").is_file())


if __name__ == "__main__":
    unittest.main()
