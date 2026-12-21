"""Sample exact edits, named exports and owner validation (fixture WAVs)."""
import array
import tempfile
import unittest
import wave
from pathlib import Path

from voicepack_backend.audio_edits import (current_frames, keep_selection, new_edit_state,
    read_pcm_wave, remove_selection, restore_original, timeline_segments, undo_edit, waveform_peaks, write_edit_wave)
from voicepack_backend.audio_export import export_audio_items
from voicepack_backend.storage import file_hash, read_json, write_json


class AirAudioTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="air 音频 space ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "project"
        self.speaker = self.project / "speakers/speaker1"
        self.audio = self.speaker / "audio/generated/task1/original.wav"
        self.audio.parent.mkdir(parents=True)
        with wave.open(str(self.audio), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(48000)
            wav.writeframes(array.array("h", list(range(100, 120))).tobytes())
        self.state = new_edit_state(self.audio)
        self.owner = {"project_id": "project1", "project_path": str(self.project), "speaker_id": "speaker1",
                      "task_id": "task1", "item_id": "trigger1"}
        self.item = {"item_id": "trigger1", "trigger_id": "trigger1", "status": "succeeded", "audio_path": str(self.audio),
                     "sha256": file_hash(self.audio), "speaker_id": "speaker1", "task_id": "task1", "filename": "radar_lock.wav", "text": "文本"}
        write_json(self.speaker / "tasks/task1/state.json", {"task_id": "task1", "request": self.owner,
                   "result_data": {"items": [self.item]}, "status": "succeeded"})

    def export(self, items=None, name="导出 中文"):
        return export_audio_items(items or [self.item], self.root / name, project_path=self.project,
            speaker_id="speaker1", task_id="task1", project_id="project1", sample_rate=48000)

    def test_multisegment_current_timeline_mapping_and_sample_exact(self):
        removed = remove_selection(self.state, 5, 10)
        self.assertEqual(removed["segments"], [[0, 5], [10, 20]])
        self.assertEqual(timeline_segments(removed, 3, 8), [[3, 5], [10, 13]])
        kept = keep_selection(removed, 3, 8)
        result = write_edit_wave(self.audio, kept, self.speaker / "audio/generated/edited/keep.wav", self.owner)
        pcm = read_pcm_wave(result["path"])
        samples = array.array("h")
        samples.frombytes(pcm["pcm"])
        self.assertEqual(list(samples), [103, 104, 110, 111, 112])
        self.assertEqual(current_frames(kept), 5)
        self.assertEqual(file_hash(self.audio), self.state["original_sha256"])

    def test_undo_and_restore_are_non_destructive_and_exact(self):
        edit = remove_selection(self.state, 5, 10)
        edit = keep_selection(edit, 3, 8)
        edit = undo_edit(undo_edit(edit))
        result = write_edit_wave(self.audio, edit, self.speaker / "audio/generated/edited/undo.wav", self.owner)
        self.assertEqual(file_hash(result["path"]), file_hash(self.audio))
        self.assertEqual(restore_original(remove_selection(self.state, 0, 4))["segments"], [[0, 20]])

    def test_invalid_and_all_delete_selection_blocked(self):
        for low, high in ((0, 0), (-1, 3), (0, 21), (1.5, 3)):
            with self.assertRaises(ValueError):
                keep_selection(self.state, low, high)
        with self.assertRaisesRegex(ValueError, "全部"):
            remove_selection(self.state, 0, 20)

    def test_original_change_and_output_overwrite_rejected(self):
        destination = self.speaker / "audio/generated/edited/file.wav"
        write_edit_wave(self.audio, self.state, destination, self.owner)
        with self.assertRaises(ValueError):
            write_edit_wave(self.audio, self.state, destination, self.owner)
        with self.assertRaises(ValueError):
            write_edit_wave(self.audio, self.state, self.audio, self.owner)
        self.audio.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA"):
            write_edit_wave(self.audio, self.state, destination, self.owner)

    def test_peaks_cover_whole_audio_and_reuse_cache(self):
        peaks = waveform_peaks(self.audio, 4)
        self.assertEqual(len(peaks), 4)
        self.assertAlmostEqual(peaks[0][0], 100 / 32768)
        self.assertAlmostEqual(peaks[-1][1], 119 / 32768)
        self.assertEqual(peaks, waveform_peaks(self.audio, 4))

    def test_named_export_manifest_default_pcm_and_no_overwrite(self):
        manifest = self.export()
        result = self.root / "导出 中文/radar_lock.wav"
        self.assertTrue(result.is_file())
        self.assertEqual(manifest["items"][0]["trigger_id"], "trigger1")
        self.assertEqual(manifest["items"][0]["source_sha256"], self.item["sha256"])
        self.assertEqual(read_pcm_wave(result)["rate"], 48000)
        with self.assertRaisesRegex(ValueError, "已存在"):
            self.export()

    def test_mixed_speakers_and_tasks_export_under_original_owners(self):
        other = self.project / "speakers/speaker2/audio/generated/task2/other.wav"
        other.parent.mkdir(parents=True)
        other.write_bytes(self.audio.read_bytes())
        second = dict(self.item, item_id="trigger2", speaker_id="speaker2", task_id="task2", audio_path=str(other), filename="missile_launch.wav")
        owner = dict(self.owner, speaker_id="speaker2", task_id="task2")
        write_json(self.project / "speakers/speaker2/tasks/task2/state.json", {"task_id": "task2", "request": owner, "result_data": {"items": [second]}})
        manifest = self.export([self.item, second])
        self.assertEqual([row["speaker_id"] for row in manifest["items"]], ["speaker1", "speaker2"])
        self.assertTrue((self.root / "导出 中文/missile_launch.wav").is_file())

    def test_foreign_task_hash_changed_and_casefold_duplicates_rejected(self):
        bad = dict(self.item, task_id="wrong")
        with self.assertRaisesRegex(ValueError, "记录缺失"):
            self.export([bad])
        duplicate = dict(self.item, filename="RADAR_LOCK.wav")
        with self.assertRaisesRegex(ValueError, "重复"):
            self.export([self.item, duplicate])
        self.audio.write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "SHA"):
            self.export()

    def test_edited_export_checks_manifest_and_original_task(self):
        state = keep_selection(self.state, 3, 15)
        edit = write_edit_wave(self.audio, state, self.speaker / "audio/generated/edited/keep.wav", self.owner)
        item = dict(self.item, audio_path=edit["path"], sha256=edit["sha256"], edit_manifest=edit["manifest_path"])
        self.assertEqual(self.export([item])["items"][0]["sha256"], edit["sha256"])
        metadata = read_json(edit["manifest_path"])
        metadata["owner"]["speaker_id"] = "other"
        write_json(edit["manifest_path"], metadata)
        with self.assertRaisesRegex(ValueError, "归属"):
            self.export([item], name="new")

    def test_cancelled_checkpoint_exports_only_individually_validated_success(self):
        path = self.speaker / "tasks/task1/state.json"
        state = read_json(path)
        state["status"] = "cancelled"
        write_json(path, state)
        with self.assertRaisesRegex(ValueError, "独立验证"):
            self.export()
        state["result_data"]["items"][0]["validated"] = True
        write_json(path, state)
        self.assertEqual(self.export()["stats"]["exported"], 1)

    def test_old_export_numbering_is_unchanged(self):
        old = {key: value for key, value in self.item.items() if key not in ("speaker_id", "task_id", "filename", "trigger_id")}
        manifest = export_audio_items([old], self.root / "legacy", project_path=self.project,
                                     speaker_id="speaker1", task_id="task1")
        self.assertEqual(manifest["items"][0]["filename"], "0001.wav")

    def test_mixed_cancelled_paused_owners_never_overwrite_export_or_sources(self):
        # Modern inference inventories require real-length, non-silent WAVs;
        # the 20-frame fixture used by the sample-exact crop tests is too short.
        with wave.open(str(self.audio), "wb") as wav:
            wav.setnchannels(1)
            wav.setsampwidth(2)
            wav.setframerate(48000)
            wav.writeframes(array.array("h", [2000] * 48000).tobytes())
        self.item["sha256"] = file_hash(self.audio)
        other = self.project / "speakers/speaker2/audio/generated/task2/other.wav"
        other.parent.mkdir(parents=True)
        other.write_bytes(self.audio.read_bytes())
        second = dict(self.item, item_id="trigger2", speaker_id="speaker2", task_id="task2",
                      audio_path=str(other), filename="missile_launch.wav", validated=True)
        first = dict(self.item, validated=True)
        for item, status in ((first, "cancelled"), (second, "paused")):
            item.update(index=1, text="明确标注的音频导出测试夹具")
            owner = dict(self.owner, speaker_id=item["speaker_id"], task_id=item["task_id"],
                kind="inference", gsv_version="v4", parameters={"items": [
                    {"item_id": item["item_id"], "index": item["index"], "text": item["text"]}]})
            write_json(self.project / "speakers" / item["speaker_id"] / "tasks" / item["task_id"] / "state.json",
                       {"task_id": item["task_id"], "request": owner, "status": status,
                         "result_data": {"checkpoint_protocol": 1, "verified_synthesis": False,
                             "project_id": owner["project_id"], "speaker_id": owner["speaker_id"],
                             "task_id": owner["task_id"], "gsv_version": owner["gsv_version"], "items": [item]}})
        source_hashes = [file_hash(self.audio), file_hash(other)]
        exported = self.export([first, second], name="跨来源 中文 空格")
        target = self.root / "跨来源 中文 空格"
        target_hashes = {row["filename"]: file_hash(target / row["filename"]) for row in exported["items"]}
        with self.assertRaisesRegex(ValueError, "已存在"):
            self.export([second, first], name="跨来源 中文 空格")
        self.assertEqual(target_hashes, {name: file_hash(target / name) for name in target_hashes})
        self.assertEqual(source_hashes, [file_hash(self.audio), file_hash(other)])
        raced = self.root / "导出竞争"
        def create_during_export(number, total):
            if number == 1:
                raced.mkdir()
                (raced / "radar_lock.wav").write_bytes(b"existing user file")
        with self.assertRaisesRegex(ValueError, "已创建"):
            export_audio_items([first, second], raced, project_path=self.project, project_id="project1",
                               speaker_id="speaker1", task_id="task1", sample_rate=48000, progress=create_during_export)
        self.assertEqual((raced / "radar_lock.wav").read_bytes(), b"existing user file")
        self.assertFalse((raced / "missile_launch.wav").exists())
        self.assertEqual(source_hashes, [file_hash(self.audio), file_hash(other)])
        self.assertEqual(list(self.root.glob(".audio-export-*")), [])


if __name__ == "__main__":
    unittest.main()
