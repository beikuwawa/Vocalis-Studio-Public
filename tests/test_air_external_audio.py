"""Air registered-audio path: real files/FFmpeg; no GSV model or fake tasks."""
import copy
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from voicepack_backend import air_voicepack as air, audio_tracks as tracks, land_audio
from voicepack_backend.audio_preparation import prepare_audio_items
from voicepack_backend.export_settings import ExportSettingsStore
from voicepack_backend.project_paths import project_record, speaker_path
from voicepack_backend.storage import file_hash, read_json, write_json
from voicepack_backend.tool_paths import get_tool_paths
from tests.test_audio_export_processing import wav_fixture
from tests.test_project_layout_resources import normalized_fixture


class AirExternalAudioTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="air tools 中文 ")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name)
        self.project = self.root / "独立 工具项目"
        descriptor = normalized_fixture(self.project)
        descriptor.update(workflow="tools", lyrics={"status": "tool_slots"})
        write_json(self.project / "project.json", descriptor)
        self.store = air.ensure_air_language(self.project, "zh", expected_project_id="p1")
        self.key = "vws_ahead"
        self.source = wav_fixture(self.root / "用户原音频 中文.wav", rate=16000, seconds=3.2)
        self.silent = wav_fixture(self.root / "用户明确静音.wav", rate=16000, seconds=.1, silence=True)
        self.original_sha = file_hash(self.source)
        self.settings, _ = ExportSettingsStore(self.project).load()
        self.ffmpeg = get_tool_paths().export_ffmpeg

    def register(self, source=None, kind="external", **kwargs):
        row = self.store["languages"]["zh"]["items"][self.key]
        self.store = air.register_air_external_source(self.project, self.key, source or self.source, "s1",
            language="zh", expected_text_revision=row["text_revision"],
            expected_audio_id=(row.get("current_audio") or {}).get("audio_id", ""),
            source_kind=kind, **kwargs)
        return self.store["external_summary"]["item"]

    def test_tools_three_languages_have_empty_text_and_idempotent_mapping(self):
        for language in ("zh", "jp", "en"):
            store = air.ensure_air_language(self.project, language, expected_project_id="p1")
            partition = store["languages"][language]
            self.assertEqual(len(partition["items"]), 65)
            self.assertTrue(all(row["text"] == row["raw_text"] == row["raw_chinese"] == "" for row in partition["items"].values()))
            self.assertEqual(partition["initialization"]["method"], "tool_slots")
        air.update_air_text(self.project, self.key, "用户保留文本", "zh")
        self.assertEqual(air.ensure_air_language(self.project, "zh")["languages"]["zh"]["items"][self.key]["text"], "用户保留文本")

    def test_registry_snapshot_owner_and_original_survive_reopen(self):
        item = self.register(metadata={"postprocess_settings": self.settings})
        self.assertFalse(speaker_path(self.project, "s1", "tasks").exists())
        self.assertNotEqual(Path(item["audio_path"]), self.source)
        self.assertEqual(file_hash(item["audio_path"]), self.original_sha)
        self.assertEqual(air.validate_air_source(self.project, item, item["audio_path"], "p1", "s1", item["source_id"])["metadata"]["postprocess_settings"], self.settings)
        for field, wrong in (("speaker_id", "other"), ("trigger_id", "vws_low"), ("language", "jp"), ("text_revision", 99), ("sha256", "0" * 64)):
            altered = dict(item, **{field: wrong})
            with self.subTest(field=field), self.assertRaises(ValueError):
                air.validate_air_source(self.project, altered, item["audio_path"], "p1", altered["speaker_id"], item["source_id"])
        self.source.rename(self.root / "外部源已移动.wav")
        reopened = air.air_audio_item(air.load_air_store(self.project)["languages"]["zh"]["items"][self.key])
        self.assertEqual(file_hash(reopened["audio_path"]), self.original_sha)

    def test_stale_revision_cancel_corrupt_and_implicit_silence_do_not_replace(self):
        item = self.register()
        before = project_record(self.project, air.STORE_NAME).read_bytes()
        with self.assertRaises(ValueError):
            air.register_air_external_source(self.project, self.key, self.source, "s1", language="zh",
                expected_text_revision=999, expected_audio_id=item["audio_id"])
        for source, kwargs in ((self.silent, {}), (self.source, {"cancelled": lambda: True})):
            with self.assertRaises((ValueError, InterruptedError)):
                self.register(source, **kwargs)
        broken = self.root / "损坏.wav"
        broken.write_bytes(b"not a wave")
        with self.assertRaises(Exception):
            self.register(broken)
        self.assertEqual(project_record(self.project, air.STORE_NAME).read_bytes(), before)
        self.assertEqual(file_hash(self.source), self.original_sha)

    def test_explicit_silence_adopts_without_any_sound_dsp(self):
        item = self.register(self.silent, "silence")
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("manual DSP")):
            track = land_audio.adopt_locked_land_source(self.project, item, self.settings, self.ffmpeg)
            self.assertTrue(track["intentional_silence"])
            self.assertEqual(track["source_item"]["scope"], "air")
            output = tracks.publish_track_items([item], self.project / "exports/air/zh", project_path=self.project,
                project_id="p1", speaker_id="s1", task_id=item["task_id"], settings=self.settings,
                ffmpeg_path=self.ffmpeg, track_records=[track])
            self.assertEqual(output["stats"]["exported"], 1, output["failures"])

    def test_real_ffmpeg_prepare_once_then_crop_export_without_dsp(self):
        self.store = air.update_air_text(self.project, self.key, "仅为正弦夹具的文本标签", "zh")
        item = self.register()
        from voicepack_backend import audio_processing
        with patch("voicepack_backend.audio_processing.process_audio", wraps=audio_processing.process_audio) as automatic:
            prepared = prepare_audio_items([item], project_path=self.project, project_id="p1", speaker_id="s1",
                task_id=item["task_id"], settings=self.settings, ffmpeg_path=self.ffmpeg)
        self.assertEqual(prepared["stats"]["ready"], 1, prepared["failures"])
        self.assertEqual(automatic.call_count, 1)
        with patch("voicepack_backend.audio_processing.process_audio", side_effect=AssertionError("repeat DSP")), \
                patch("voicepack_backend.manual_audio_processing.process_manual_audio", side_effect=AssertionError("repeat manual DSP")):
            track = tracks.get_track(self.project, item, verify_file=True)
            edited = tracks.commit_track_edit(self.project, item, track, "keep", (1000, 6000))
            output = tracks.publish_track_items([item], self.project / "exports/air/zh", project_path=self.project,
                project_id="p1", speaker_id="s1", task_id=item["task_id"], settings=self.settings,
                ffmpeg_path=self.ffmpeg, track_records=[edited])
        self.assertEqual(output["stats"]["exported"], 1, output["failures"])
        self.assertEqual(file_hash(self.source), self.original_sha)
        self.assertEqual(Path(output["items"][0]["audio_path"]).name, "vws_ahead.wav")
        self.assertFalse(speaker_path(self.project, "s1", "tasks").exists())


if __name__ == "__main__":
    unittest.main()
